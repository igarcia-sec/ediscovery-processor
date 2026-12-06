"""Stage 3 - De-duplication.

Give every email two SHA-256 hashes and mark duplicates:

    FileHash   hash of the exact bytes on disk. Proves the file was not
               altered (integrity / chain of custody). Every Enron file has
               its own X-Folder / X-FileName headers, so two copies of the same
               email almost never have the same FileHash.

    DedupHash  hash of the email's content fields only: From, To, CC, BCC,
               sent date, subject and body. Two copies of the same email in
               different folders or mailboxes get the same DedupHash.

The first email (in processing order) with a given DedupHash is the
"Primary"; later ones are marked "Duplicate" and point back to it.

Scope:
    global     (default) one copy kept across ALL custodians
    custodian  one copy kept per custodian

Writes:
    <output-dir>/dedup.csv        metadata columns + hash/duplicate columns
    <output-dir>/exceptions.csv   files that could not be processed

Run it:
    py -m ediscovery.dedupe --source samples/maildir
"""

import argparse
import hashlib
from collections import Counter, defaultdict
from email.message import EmailMessage
from pathlib import Path

from ediscovery.ingest import IngestedEmail, ProcessingException, ingest, to_extended_path
from ediscovery.metadata import (
    EXCEPTION_FIELDS,
    METADATA_FIELDS,
    address_list,
    build_rows,
    clean_text,
    date_sent_utc,
    exception_rows,
    write_csv,
)

DEDUP_FIELDS = ["FileHash", "DedupHash", "DuplicateStatus", "DuplicateOf", "AllCustodians"]
OUTPUT_FIELDS = METADATA_FIELDS + DEDUP_FIELDS

# Placed between fields before hashing, so ("ab", "c") and ("a", "bc")
# can never produce the same input. \x1f is the ASCII "unit separator".
FIELD_SEPARATOR = "\x1f"


def file_hash(path: Path) -> str:
    """SHA-256 of the file's exact bytes, as 64 hex characters."""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def body_text(message: EmailMessage) -> str | None:
    """Return the email body as text, or None if it cannot be decoded.

    get_body() picks the best body part: plain text first, then HTML.
    """
    try:
        body = message.get_body(preferencelist=("plain", "html"))
        return "" if body is None else body.get_content()
    except Exception:
        return None


def dedup_hash(message: EmailMessage) -> str | None:
    """SHA-256 of the email's normalized content fields.

    Normalizing means small, meaningless differences don't stop a match:
    addresses are lowercased and runs of spaces/line breaks become one space.
    Returns None if the body can't be read (the caller then falls back to
    the file hash, which can never create a false duplicate).
    """
    body = body_text(message)
    if body is None:
        return None

    fields = [
        address_list(message, "From").lower(),
        address_list(message, "To").lower(),
        address_list(message, "Cc").lower(),
        address_list(message, "Bcc").lower(),
        date_sent_utc(message) or clean_text(message.get("Date")),
        clean_text(message.get("Subject")),
        clean_text(body),
    ]
    data = FIELD_SEPARATOR.join(fields).encode("utf-8", errors="surrogatepass")
    return hashlib.sha256(data).hexdigest()


def add_hashes(
    records: list[tuple[IngestedEmail, dict[str, str]]],
) -> tuple[list[tuple[IngestedEmail, dict[str, str]]], list[ProcessingException]]:
    """Add FileHash and DedupHash to each row. Unreadable files become exceptions."""
    hashed: list[tuple[IngestedEmail, dict[str, str]]] = []
    exceptions: list[ProcessingException] = []

    for email, row in records:
        try:
            row["FileHash"] = file_hash(email.path)
        except Exception as exc:
            exceptions.append(ProcessingException(email.custodian, email.path, f"hash: {exc!r}"))
            continue
        row["DedupHash"] = dedup_hash(email.message) or row["FileHash"]
        hashed.append((email, row))

    return hashed, exceptions


def mark_duplicates(records: list[tuple[IngestedEmail, dict[str, str]]], scope: str) -> None:
    """Fill DuplicateStatus, DuplicateOf and AllCustodians on every row.

    Works in one pass: a dictionary remembers the first row seen for each
    hash. Any later row with the same hash is a duplicate of that first row.
    """
    primary_for: dict[object, dict[str, str]] = {}
    group_rows: dict[object, list[dict[str, str]]] = defaultdict(list)
    group_custodians: dict[object, set[str]] = defaultdict(set)

    for email, row in records:
        if scope == "global":
            key = row["DedupHash"]
        else:
            key = (email.custodian, row["DedupHash"])

        group_rows[key].append(row)
        group_custodians[key].add(email.custodian)

        primary = primary_for.get(key)
        if primary is None:
            primary_for[key] = row
            row["DuplicateStatus"] = "Primary"
            row["DuplicateOf"] = ""
        else:
            row["DuplicateStatus"] = "Duplicate"
            row["DuplicateOf"] = primary["ControlNumber"]

    # Every row in a group lists every custodian who had a copy.
    for key, rows in group_rows.items():
        custodians = "; ".join(sorted(group_custodians[key]))
        for row in rows:
            row["AllCustodians"] = custodians


def run_dedupe(
    source: Path, scope: str = "global"
) -> tuple[Path, list[tuple[IngestedEmail, dict[str, str]]], list[ProcessingException]]:
    """Run Stages 1-3 in order: ingest, extract metadata, hash, mark duplicates.

    Returns the source root (as an extended path), the (email, row) records,
    and every processing exception collected along the way.
    """
    root = to_extended_path(source)
    emails, exceptions = ingest(source)
    records, metadata_exceptions = build_rows(emails, root)
    records, hash_exceptions = add_hashes(records)
    exceptions += metadata_exceptions + hash_exceptions
    mark_duplicates(records, scope)
    return root, records, exceptions


def print_summary(records: list[tuple[IngestedEmail, dict[str, str]]], scope: str) -> None:
    total = len(records)
    duplicates = sum(1 for _, row in records if row["DuplicateStatus"] == "Duplicate")
    unique = total - duplicates
    percent = (duplicates / total * 100) if total else 0.0

    per_custodian_total = Counter(email.custodian for email, _ in records)
    per_custodian_dupes = Counter(
        email.custodian for email, row in records if row["DuplicateStatus"] == "Duplicate"
    )

    print(f"=== De-duplication (scope: {scope}) ===")
    print(f"Emails processed: {total}")
    print(f"Unique (Primary): {unique}")
    print(f"Duplicates:       {duplicates}  ({percent:.1f}% reduction)")
    print()
    print(f"  {'Custodian':<15} {'Total':>7} {'Unique':>7} {'Dupes':>7}")
    for custodian in sorted(per_custodian_total):
        t = per_custodian_total[custodian]
        d = per_custodian_dupes[custodian]
        print(f"  {custodian:<15} {t:>7} {t - d:>7} {d:>7}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 3: de-duplicate emails by SHA-256 hash.")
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
        help="where to write dedup.csv and exceptions.csv (default: output)",
    )
    parser.add_argument(
        "--scope",
        choices=["global", "custodian"],
        default="global",
        help="global: one copy across all custodians; custodian: one copy per custodian",
    )
    args = parser.parse_args()

    if not args.source.is_dir():
        parser.error(f"source folder not found: {args.source}")

    root, records, exceptions = run_dedupe(args.source, args.scope)

    dedup_csv = args.output_dir / "dedup.csv"
    exceptions_csv = args.output_dir / "exceptions.csv"
    write_csv(dedup_csv, OUTPUT_FIELDS, [row for _, row in records])
    write_csv(exceptions_csv, EXCEPTION_FIELDS, exception_rows(exceptions, root))

    print_summary(records, args.scope)
    print()
    print(f"Processing exceptions: {len(exceptions)}  -> {exceptions_csv}")
    print(f"Report written to: {dedup_csv}")


if __name__ == "__main__":
    main()
