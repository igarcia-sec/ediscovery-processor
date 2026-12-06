"""Stage 6 - Production.

Take the documents that survive culling (Stage 5), optionally only those that
hit a search term (Stage 4), give each one a Bates number, and build a
production volume with a load file:

    <output-dir>/production/<PREFIX>_<VOLUME>/
        NATIVES/ABC000001.eml     exact copy of the original email (hash-verified)
        TEXT/ABC000001.txt        extracted text: header fields + body
        DATA/ABC_VOL001.dat       Concordance load file (the industry-standard format)
        DATA/ABC_VOL001.csv       the same data as CSV, easy to open in Excel

Bates numbers are prefix + zero-padded number, e.g. ABC000001. Emails are
produced as native files (one file, no page images), so each document gets
one number: BEGBATES and ENDBATES are the same.

Production order: custodian, then date sent, then control number.

Run it:
    py -m ediscovery.produce --source samples/maildir --prefix ABC
"""

import argparse
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from ediscovery.cull import CullSettings, iso_date, run_cull
from ediscovery.dedupe import body_text, file_hash
from ediscovery.ingest import IngestedEmail
from ediscovery.metadata import (
    EXCEPTION_FIELDS,
    address_list,
    clean_text,
    csv_safe,
    date_sent_utc,
    exception_rows,
    write_csv,
)
from ediscovery.search import load_terms, search_documents

LOAD_FILE_FIELDS = [
    "BEGBATES",
    "ENDBATES",
    "CONTROLNUMBER",
    "CUSTODIAN",
    "ALLCUSTODIANS",
    "FROM",
    "TO",
    "CC",
    "DATESENT",       # UTC, YYYY-MM-DD HH:MM:SS
    "SUBJECT",
    "SHA256",         # hash of the native file
    "ORIGINALPATH",   # where the email came from in the collection
    "NATIVELINK",     # path to the native, relative to the volume folder
    "TEXTLINK",       # path to the text file, relative to the volume folder
]

# Concordance .dat delimiters. These characters almost never appear in real
# text, which is why the format uses them instead of commas and quotes.
DAT_SEPARATOR = "\x14"   # ASCII 20, shown as ¶ in many viewers: between fields
DAT_QUOTE = "þ"     # þ (thorn): around every value
DAT_NEWLINE = "®"   # ® : stands in for a line break inside a value

PREFIX_RULE = re.compile(r"[A-Za-z0-9_-]{1,20}")


@dataclass
class ProducedDocument:
    bates: str
    email: IngestedEmail
    row: dict[str, str]


def bates_number(prefix: str, number: int, digits: int) -> str:
    """ABC + 1 + 6 digits -> 'ABC000001'."""
    return f"{prefix}{number:0{digits}d}"


def production_order(item: tuple[IngestedEmail, dict[str, str]]) -> tuple[str, str, str]:
    """Sort key: custodian, then date sent, then control number."""
    _, row = item
    return (row["Custodian"], row["DateSentUTC"], row["ControlNumber"])


def extracted_text(email: IngestedEmail) -> str:
    """Text version of an email: the main header fields, a blank line, the body."""
    message = email.message
    body = body_text(message)
    lines = [
        f"From: {address_list(message, 'From')}",
        f"To: {address_list(message, 'To')}",
        f"CC: {address_list(message, 'Cc')}",
        f"Date: {clean_text(message.get('Date'))}",
        f"Subject: {clean_text(message.get('Subject'))}",
        "",
        body if body is not None else "[body could not be extracted]",
    ]
    return "\n".join(lines)


def load_file_record(doc: ProducedDocument) -> dict[str, str]:
    """One load-file row. Values come straight from the email, not the
    CSV-safe metadata rows, so the production metadata is unaltered."""
    message = doc.email.message
    return {
        "BEGBATES": doc.bates,
        "ENDBATES": doc.bates,
        "CONTROLNUMBER": doc.row["ControlNumber"],
        "CUSTODIAN": doc.email.custodian,
        "ALLCUSTODIANS": doc.row["AllCustodians"],
        "FROM": address_list(message, "From"),
        "TO": address_list(message, "To"),
        "CC": address_list(message, "Cc"),
        "DATESENT": date_sent_utc(message),
        "SUBJECT": clean_text(message.get("Subject")),
        "SHA256": doc.row["FileHash"],
        "ORIGINALPATH": doc.row["FilePath"],
        "NATIVELINK": f"NATIVES\\{doc.bates}.eml",
        "TEXTLINK": f"TEXT\\{doc.bates}.txt",
    }


def dat_value(value: str) -> str:
    """Wrap one value in þ...þ, replacing anything that would break the format."""
    value = value.replace(DAT_QUOTE, "").replace("\r\n", DAT_NEWLINE).replace("\n", DAT_NEWLINE)
    return DAT_QUOTE + value + DAT_QUOTE


def write_dat(path: Path, records: list[dict[str, str]]) -> None:
    """Write a Concordance .dat load file: header line, then one line per document."""
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        f.write(DAT_SEPARATOR.join(dat_value(name) for name in LOAD_FILE_FIELDS) + "\r\n")
        for record in records:
            f.write(DAT_SEPARATOR.join(dat_value(record[name]) for name in LOAD_FILE_FIELDS) + "\r\n")


def build_volume(volume_dir: Path, volume_name: str, documents: list[ProducedDocument]) -> list[str]:
    """Create NATIVES, TEXT and DATA. Returns a list of hash-check failures."""
    natives = volume_dir / "NATIVES"
    texts = volume_dir / "TEXT"
    data = volume_dir / "DATA"
    for folder in (natives, texts, data):
        folder.mkdir(parents=True)

    failures: list[str] = []
    records: list[dict[str, str]] = []
    for doc in documents:
        native_path = natives / f"{doc.bates}.eml"
        shutil.copyfile(doc.email.path, native_path)
        # Prove the copy is identical to what was collected.
        if file_hash(native_path) != doc.row["FileHash"]:
            failures.append(f"{doc.bates}: native copy hash does not match the original")

        (texts / f"{doc.bates}.txt").write_text(extracted_text(doc.email), encoding="utf-8")
        records.append(load_file_record(doc))

    write_dat(data / f"{volume_name}.dat", records)
    csv_records = [{k: csv_safe(v) for k, v in r.items()} for r in records]
    write_csv(data / f"{volume_name}.csv", LOAD_FILE_FIELDS, csv_records)
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 6: Bates-number and produce documents.")
    parser.add_argument("--source", type=Path, default=Path("data/maildir"),
                        help="folder containing one subfolder per custodian (default: data/maildir)")
    parser.add_argument("--output-dir", type=Path, default=Path("output"),
                        help="the volume goes in <output-dir>/production (default: output)")
    parser.add_argument("--prefix", required=True,
                        help="Bates prefix, letters/digits/_/- only, e.g. ABC")
    parser.add_argument("--start-number", type=int, default=1,
                        help="first Bates number (default: 1)")
    parser.add_argument("--digits", type=int, default=6,
                        help="digits in the Bates number (default: 6 -> ABC000001)")
    parser.add_argument("--volume", default="VOL001",
                        help="volume name (default: VOL001)")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace the volume folder if it already exists")
    # Stage 5 culling options
    parser.add_argument("--custodians", nargs="+", metavar="NAME", help="produce only these custodians")
    parser.add_argument("--start", type=iso_date, help="first date to produce, YYYY-MM-DD (UTC)")
    parser.add_argument("--end", type=iso_date, help="last date to produce, YYYY-MM-DD (UTC)")
    parser.add_argument("--include-duplicates", action="store_true", help="produce duplicates too")
    parser.add_argument("--keep-undated", action="store_true",
                        help="produce documents with no valid or a suspect date")
    # Stage 4 search option
    parser.add_argument("--terms", type=Path,
                        help="produce only documents that hit at least one of these terms")
    args = parser.parse_args()

    if not args.source.is_dir():
        parser.error(f"source folder not found: {args.source}")
    if not PREFIX_RULE.fullmatch(args.prefix):
        parser.error("--prefix must be 1-20 letters, digits, _ or -")
    if args.start_number < 0 or not 1 <= args.digits <= 12:
        parser.error("--start-number must be >= 0 and --digits between 1 and 12")
    if not PREFIX_RULE.fullmatch(args.volume):
        parser.error("--volume must be 1-20 letters, digits, _ or -")
    if args.start and args.end and args.start > args.end:
        parser.error(f"--start ({args.start}) is after --end ({args.end})")
    terms = None
    if args.terms is not None:
        if not args.terms.is_file():
            parser.error(f"terms file not found: {args.terms}")
        try:
            terms = load_terms(args.terms)
        except ValueError as exc:
            parser.error(str(exc))

    volume_name = f"{args.prefix}_{args.volume}"
    volume_dir = args.output_dir / "production" / volume_name
    if volume_dir.exists() and not args.overwrite:
        parser.error(f"{volume_dir} already exists. A production should not be overwritten "
                     "by accident: use a new --volume, or --overwrite to replace it.")

    settings = CullSettings(args.custodians, args.start, args.end,
                            args.include_duplicates, args.keep_undated)
    try:
        root, records, exceptions = run_cull(args.source, settings)
    except ValueError as exc:
        parser.error(str(exc))

    selected = [(e, r) for e, r in records if r["CullStatus"] == "Included"]
    after_cull = len(selected)
    if terms is not None:
        hits, search_exceptions = search_documents(selected, terms)
        exceptions += search_exceptions
        selected = [(e, r) for e, r in selected if hits[r["ControlNumber"]]]

    if not selected:
        parser.error("no documents left to produce with these settings")
    last_number = args.start_number + len(selected) - 1
    if len(str(last_number)) > args.digits:
        parser.error(f"{len(selected)} documents need more than {args.digits} digits; raise --digits")

    selected.sort(key=production_order)
    documents = [
        ProducedDocument(bates_number(args.prefix, args.start_number + i, args.digits), email, row)
        for i, (email, row) in enumerate(selected)
    ]

    if volume_dir.exists():
        shutil.rmtree(volume_dir)
    failures = build_volume(volume_dir, volume_name, documents)

    exceptions_csv = args.output_dir / "exceptions.csv"
    write_csv(exceptions_csv, EXCEPTION_FIELDS, exception_rows(exceptions, root))

    print("=== Production ===")
    print(f"Documents processed:        {len(records)}")
    print(f"Included after culling:     {after_cull}")
    if terms is not None:
        print(f"With a search term hit:     {len(selected)}")
    print(f"Documents produced:         {len(documents)}")
    print(f"Bates range:                {documents[0].bates} - {documents[-1].bates}")
    print(f"Natives hash-verified:      {len(documents) - len(failures)} of {len(documents)}")
    print(f"Processing exceptions:      {len(exceptions)}  -> {exceptions_csv}")
    print(f"Volume:                     {volume_dir}")
    for failure in failures:
        print(f"  HASH MISMATCH: {failure}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
