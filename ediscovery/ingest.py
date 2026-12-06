"""Stage 1 - Ingestion.

Walk a maildir-style collection, parse every email file, and count them.

Expected layout (same as the Enron dataset):

    <source>/
        <custodian>/          e.g. allen-p
            <folder>/         e.g. inbox, sent, all_documents (any depth)
                <email file>  one raw email per file, e.g. "1." (no extension)

Windows note: Enron file names end in a dot ("1.", "2."). Windows normally
strips a trailing dot from a path, so "...\\1." silently becomes "...\\1",
which does not exist. Paths starting with the extended-length prefix \\\\?\\
are passed to Windows exactly as written, so we use that prefix for every
path we walk and open.

Run it:
    py -m ediscovery.ingest --source samples/maildir
"""

import argparse
import os
from collections import Counter
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Iterator

IS_WINDOWS = os.name == "nt"
EXTENDED_PREFIX = "\\\\?\\"          # the four characters \\?\
EXTENDED_UNC_PREFIX = "\\\\?\\UNC\\"  # \\?\UNC\ for network shares


@dataclass
class IngestedEmail:
    """One successfully parsed email plus where it came from."""

    custodian: str          # whose mailbox it came from (top-level folder name)
    path: Path              # full path to the original file (openable on this OS)
    message: EmailMessage   # the parsed email (headers + body)


@dataclass
class ProcessingException:
    """A file or folder that could not be read or parsed."""

    custodian: str
    path: Path
    error: str


# One parser, reused for every file. policy.default gives us the modern
# EmailMessage API (easy header access, decoded values).
PARSER = BytesParser(policy=policy.default)


def to_extended_path(path: Path) -> Path:
    r"""Return an absolute path that Windows will not "clean up".

    On Windows, C:\data\maildir becomes \\?\C:\data\maildir. Anything joined
    onto it later (like a file named "1.") is kept exactly as written.

    Only call this on the root folder: resolve() itself strips trailing dots,
    so it must run before we join on the Enron file names.
    On macOS/Linux there is no such problem, so we just return the absolute path.
    """
    absolute = path.resolve()
    if not IS_WINDOWS:
        return absolute

    text = str(absolute)
    if text.startswith(EXTENDED_PREFIX):
        return absolute                                          # already extended
    if text.startswith("\\\\"):                                  # \\server\share\...
        return Path(EXTENDED_UNC_PREFIX + text[2:])
    return Path(EXTENDED_PREFIX + text)                          # C:\...


def display_path(path: Path) -> str:
    r"""Return the path without the \\?\ prefix, for reports and screens.

    The trailing dot is kept, so the report shows the file's real name.
    """
    text = str(path)
    if text.startswith(EXTENDED_UNC_PREFIX):
        return "\\\\" + text[len(EXTENDED_UNC_PREFIX):]
    if text.startswith(EXTENDED_PREFIX):
        return text[len(EXTENDED_PREFIX):]
    return text


def walk_collection(source: Path) -> Iterator[tuple[str, Path | None, ProcessingException | None]]:
    """Walk the collection and yield one item per file or problem found.

    Yields (custodian, file_path, None) for each file, or
    (custodian, None, ProcessingException) for a folder or stray file
    that cannot be processed. Nothing is skipped silently.
    """
    root = to_extended_path(source)

    with os.scandir(root) as entries:
        top_level = sorted(entries, key=lambda e: e.name)

    for entry in top_level:
        if not entry.is_dir():
            # A file sitting directly in the source folder has no custodian.
            yield "", None, ProcessingException(
                "", Path(entry.path), "file is not inside a custodian folder"
            )
            continue

        custodian = entry.name
        folder_errors: list[OSError] = []

        # os.walk visits every subfolder at any depth. It reports unreadable
        # folders through onerror instead of raising, so we collect them.
        for dirpath, dirnames, filenames in os.walk(entry.path, onerror=folder_errors.append):
            dirnames.sort()     # sorting in place controls the order os.walk descends
            for name in sorted(filenames):
                yield custodian, Path(dirpath) / name, None

        for err in folder_errors:
            yield custodian, None, ProcessingException(
                custodian, Path(err.filename or entry.path), f"cannot read folder: {err!r}"
            )


def parse_email(path: Path) -> EmailMessage:
    """Read a file as raw bytes and parse it into an EmailMessage."""
    with path.open("rb") as f:
        return PARSER.parse(f)


def ingest(source: Path) -> tuple[list[IngestedEmail], list[ProcessingException]]:
    """Parse every email under source.

    Returns two lists: the emails that parsed, and the files/folders that failed.
    One bad file never stops the whole run; it is logged as an exception.
    """
    emails: list[IngestedEmail] = []
    exceptions: list[ProcessingException] = []

    for custodian, path, problem in walk_collection(source):
        if problem is not None:
            exceptions.append(problem)
            continue
        try:
            message = parse_email(path)
        except Exception as exc:  # any failure on one file is recorded, not fatal
            exceptions.append(ProcessingException(custodian, path, repr(exc)))
            continue
        emails.append(IngestedEmail(custodian, path, message))

    return emails, exceptions


def print_summary(
    emails: list[IngestedEmail],
    exceptions: list[ProcessingException],
    max_exceptions_shown: int = 20,
) -> None:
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
        for exc in exceptions[:max_exceptions_shown]:
            print(f"  {display_path(exc.path)}: {exc.error}")
        hidden = len(exceptions) - max_exceptions_shown
        if hidden > 0:
            print(f"  ... and {hidden} more")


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
