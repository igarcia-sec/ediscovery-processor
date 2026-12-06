"""Stage 1 - Ingestion.

Walk a maildir-style collection, parse every email file, and count them.

Expected layout (same as the Enron dataset):

    <source>/
        <custodian>/          e.g. allen-p
            <folder>/         e.g. inbox, sent, all_documents
                <email file>  one raw email per file

Run it:
    py -m ediscovery.ingest --source samples/maildir
"""

import argparse
from collections import Counter
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Iterator


@dataclass
class IngestedEmail:
    """One successfully parsed email plus where it came from."""

    custodian: str          # whose mailbox it came from (top-level folder name)
    path: Path              # full path to the original file on disk
    message: EmailMessage   # the parsed email (headers + body)


@dataclass
class ProcessingException:
    """A file that could not be read or parsed."""

    custodian: str
    path: Path
    error: str


# One parser, reused for every file. policy.default gives us the modern
# EmailMessage API (easy header access, decoded values).
PARSER = BytesParser(policy=policy.default)


def find_email_files(source: Path) -> Iterator[tuple[str, Path]]:
    """Yield (custodian, file path) for every file under the source folder.

    The custodian is the name of the first-level folder under source.
    Files are returned in sorted order so every run processes them the same way.
    """
    custodian_dirs = sorted(p for p in source.iterdir() if p.is_dir())
    for custodian_dir in custodian_dirs:
        for path in sorted(custodian_dir.rglob("*")):
            if path.is_file() and not path.name.startswith("."):
                yield custodian_dir.name, path


def parse_email(path: Path) -> EmailMessage:
    """Read a file as raw bytes and parse it into an EmailMessage."""
    with path.open("rb") as f:
        return PARSER.parse(f)


def ingest(source: Path) -> tuple[list[IngestedEmail], list[ProcessingException]]:
    """Parse every email under source.

    Returns two lists: the emails that parsed, and the files that failed.
    One bad file never stops the whole run; it is logged as an exception.
    """
    emails: list[IngestedEmail] = []
    exceptions: list[ProcessingException] = []

    for custodian, path in find_email_files(source):
        try:
            message = parse_email(path)
        except Exception as exc:  # any failure on one file is recorded, not fatal
            exceptions.append(ProcessingException(custodian, path, repr(exc)))
            continue
        emails.append(IngestedEmail(custodian, path, message))

    return emails, exceptions


def print_summary(emails: list[IngestedEmail], exceptions: list[ProcessingException]) -> None:
    """Print a short ingestion report to the screen."""
    per_custodian = Counter(e.custodian for e in emails)

    print("=== Ingestion summary ===")
    print(f"Emails parsed:         {len(emails)}")
    print(f"Processing exceptions: {len(exceptions)}")
    print()
    print("Emails per custodian:")
    for custodian, count in sorted(per_custodian.items()):
        print(f"  {custodian:<15} {count}")

    if exceptions:
        print()
        print("Exceptions:")
        for exc in exceptions:
            print(f"  {exc.path}: {exc.error}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 1: ingest a maildir collection.")
    parser.add_argument(
        "--source",
        type=Path,
        default=Path("data/maildir"),
        help="folder containing one subfolder per custodian (default: data/maildir)",
    )
    args = parser.parse_args()

    if not args.source.is_dir():
        parser.error(f"source folder not found: {args.source}")

    emails, exceptions = ingest(args.source)
    print_summary(emails, exceptions)


if __name__ == "__main__":
    main()
