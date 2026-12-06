"""Stage 2 - Metadata extraction.

Turn every ingested email into one row of a CSV spreadsheet:
who sent it, to whom, when, the subject, and where the file came from.

Writes two files:
    <output-dir>/metadata.csv     one row per email
    <output-dir>/exceptions.csv   every file that could not be processed

Run it:
    py -m ediscovery.metadata --source samples/maildir
"""

import argparse
import csv
from datetime import timezone
from email.message import EmailMessage
from pathlib import Path

from ediscovery.ingest import (
    IngestedEmail,
    ProcessingException,
    display_path,
    ingest,
    to_extended_path,
)

METADATA_FIELDS = [
    "ControlNumber",  # unique ID we assign to each document, e.g. DOC000001
    "Custodian",
    "From",
    "To",
    "CC",
    "DateSentUTC",    # normalized: converted to UTC, sortable "YYYY-MM-DD HH:MM:SS"
    "DateOriginal",   # the date as written in the email, with its own time zone
    "Subject",
    "FilePath",       # path relative to the source folder, e.g. allen-p/inbox/1.
]

EXCEPTION_FIELDS = ["Custodian", "FilePath", "Error"]

# Characters that make Excel treat a cell as a formula (CSV injection).
FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def clean_text(value: object) -> str:
    """Turn a header value into one tidy line: no line breaks, single spaces."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def address_list(message: EmailMessage, header_name: str) -> str:
    """Return all addresses in a header (From, To, CC) joined with "; ".

    policy.default parses address headers for us, so .addresses is a list
    of Address objects. If the header is malformed and nothing parses,
    fall back to the raw text so no information is lost.
    """
    header = message.get(header_name)
    if header is None:
        return ""
    addresses = getattr(header, "addresses", ())
    if addresses:
        return "; ".join(str(address) for address in addresses)
    return clean_text(header)


def date_sent_utc(message: EmailMessage) -> str:
    """Return the Date header converted to UTC, or "" if missing/invalid."""
    header = message.get("Date")
    sent = getattr(header, "datetime", None)  # None when the date can't be parsed
    if sent is None:
        return ""
    if sent.tzinfo is None:
        # "-0000" in an email means "time zone unknown"; treat it as UTC.
        sent = sent.replace(tzinfo=timezone.utc)
    return sent.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def relative_path(path: Path, root: Path) -> str:
    """Return path relative to the source folder, with forward slashes.

    Done with plain text, not os.path.relpath, because relpath would
    "clean up" the path and strip the trailing dot from Enron file names.
    """
    text, base = str(path), str(root)
    if text.startswith(base):
        text = text[len(base):].lstrip("\\/")
    else:
        text = display_path(path)
    return text.replace("\\", "/")


def csv_safe(value: str) -> str:
    """Stop spreadsheet apps from running a cell as a formula.

    A subject like '=HYPERLINK(...)' would otherwise execute when a reviewer
    opens the CSV in Excel. Prefixing a single quote makes it plain text.
    """
    if value.startswith(FORMULA_TRIGGERS):
        return "'" + value
    return value


def extract_metadata(email: IngestedEmail, control_number: str, root: Path) -> dict[str, str]:
    """Build one CSV row (a dict of column name -> value) for one email."""
    message = email.message
    row = {
        "ControlNumber": control_number,
        "Custodian": email.custodian,
        "From": address_list(message, "From"),
        "To": address_list(message, "To"),
        "CC": address_list(message, "Cc"),
        "DateSentUTC": date_sent_utc(message),
        "DateOriginal": clean_text(message.get("Date")),
        "Subject": clean_text(message.get("Subject")),
        "FilePath": relative_path(email.path, root),
    }
    return {column: csv_safe(value) for column, value in row.items()}


def build_rows(
    emails: list[IngestedEmail], root: Path
) -> tuple[list[tuple[IngestedEmail, dict[str, str]]], list[ProcessingException]]:
    """Extract metadata for every email. Failures become processing exceptions.

    Returns (email, row) pairs so later stages can still reach the parsed
    email (body, raw file) that belongs to each CSV row.
    """
    records: list[tuple[IngestedEmail, dict[str, str]]] = []
    exceptions: list[ProcessingException] = []

    for number, email in enumerate(emails, start=1):
        control_number = f"DOC{number:06d}"
        try:
            records.append((email, extract_metadata(email, control_number, root)))
        except Exception as exc:  # e.g. a header so broken the parser chokes on it
            exceptions.append(
                ProcessingException(email.custodian, email.path, f"metadata: {exc!r}")
            )

    return records, exceptions


def exception_rows(exceptions: list[ProcessingException], root: Path) -> list[dict[str, str]]:
    """Turn processing exceptions into rows for exceptions.csv."""
    return [
        {
            "Custodian": exc.custodian,
            "FilePath": relative_path(exc.path, root),
            "Error": csv_safe(exc.error),
        }
        for exc in exceptions
    ]


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    """Write rows to a CSV file that opens cleanly in Excel.

    utf-8-sig adds a small marker at the start so Excel reads accented
    characters correctly. newline="" lets the csv module control line endings.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        f = path.open("w", encoding="utf-8-sig", newline="")
    except PermissionError:
        # On Windows, Excel locks any file it has open.
        raise SystemExit(
            f"Cannot write {path}: it is open in another program (Excel?). "
            "Close it and run again."
        )
    with f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 2: extract email metadata to CSV.")
    parser.add_argument(
        "--source",
        type=Path,
        default=Path("data/maildir"),
        help="folder containing one subfolder per custodian (default: data/maildir)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="where to write metadata.csv and exceptions.csv (default: output)",
    )
    args = parser.parse_args()

    if not args.source.is_dir():
        parser.error(f"source folder not found: {args.source}")

    root = to_extended_path(args.source)
    emails, exceptions = ingest(args.source)
    records, metadata_exceptions = build_rows(emails, root)
    exceptions.extend(metadata_exceptions)
    rows = [row for _, row in records]

    metadata_csv = args.output_dir / "metadata.csv"
    exceptions_csv = args.output_dir / "exceptions.csv"
    write_csv(metadata_csv, METADATA_FIELDS, rows)
    write_csv(exceptions_csv, EXCEPTION_FIELDS, exception_rows(exceptions, root))

    missing_dates = sum(1 for row in rows if not row["DateSentUTC"])
    print("=== Metadata extraction ===")
    print(f"Rows written:          {len(rows)}  -> {metadata_csv}")
    print(f"Processing exceptions: {len(exceptions)}  -> {exceptions_csv}")
    print(f"Emails with no usable date: {missing_dates}")


if __name__ == "__main__":
    main()
