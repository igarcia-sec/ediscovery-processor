"""Stage 5 - Culling.

Narrow the collection down to the documents that are in scope, and record
WHY every other document was left out. Nothing is deleted: every document
stays in cull.csv, marked Included or Excluded with a reason.

Filters are applied as a "waterfall", in this order. A document is removed
by the first step it fails, so the step counts add up exactly:

    1. Custodian not selected     --custodians allen-p lay-k
    2. Duplicate                  (skip with --include-duplicates)
    3. No valid date              Date header missing or unreadable
    4. Suspect date               before 1990: a placeholder, not a real send date
                                  (e.g. Enron's 1 Jan 1980). Keep steps 3-4 with --keep-undated
    5. Before start date          --start 2000-01-01
    6. After end date             --end 2001-12-31

Dates are compared in UTC (the DateSentUTC column from Stage 2).
Both --start and --end are inclusive whole days.

Writes:
    <output-dir>/cull.csv           every document with CullStatus and CullReason
    <output-dir>/cull_summary.csv   the waterfall counts
    <output-dir>/exceptions.csv     files that could not be processed

Run it:
    py -m ediscovery.cull --source samples/maildir --start 2001-01-01 --end 2001-06-30
"""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from ediscovery.dedupe import OUTPUT_FIELDS as DEDUP_OUTPUT_FIELDS
from ediscovery.dedupe import mark_duplicates, run_dedupe
from ediscovery.ingest import IngestedEmail, ProcessingException
from ediscovery.metadata import EXCEPTION_FIELDS, exception_rows, write_csv

CULL_FIELDS = DEDUP_OUTPUT_FIELDS + ["CullStatus", "CullReason"]
SUMMARY_FIELDS = ["Step", "Documents"]

# Anything sent before this date is treated as a placeholder, not a real date.
SUSPECT_BEFORE = date(1990, 1, 1)

NOT_SELECTED = "Custodian not selected"
DUPLICATE = "Duplicate"
NO_DATE = "No valid date"
SUSPECT_DATE = f"Suspect date (before {SUSPECT_BEFORE.year})"
BEFORE_START = "Before start date"
AFTER_END = "After end date"
CULL_STEPS = [NOT_SELECTED, DUPLICATE, NO_DATE, SUSPECT_DATE, BEFORE_START, AFTER_END]


@dataclass
class CullSettings:
    """Everything that decides what is in scope. None means "no filter"."""

    custodians: list[str] | None = None
    start: date | None = None
    end: date | None = None
    include_duplicates: bool = False
    keep_undated: bool = False


def cull_reason(custodian: str, row: dict[str, str], settings: CullSettings) -> str:
    """Return why a document is excluded, or "" if it is included.

    Checks run in waterfall order; the first failed check is the reason.
    """
    if settings.custodians is not None and custodian not in settings.custodians:
        return NOT_SELECTED
    if not settings.include_duplicates and row["DuplicateStatus"] == "Duplicate":
        return DUPLICATE

    if not row["DateSentUTC"]:
        return "" if settings.keep_undated else NO_DATE
    sent = datetime.fromisoformat(row["DateSentUTC"]).date()
    if sent < SUSPECT_BEFORE:
        return "" if settings.keep_undated else SUSPECT_DATE

    if settings.start is not None and sent < settings.start:
        return BEFORE_START
    if settings.end is not None and sent > settings.end:
        return AFTER_END
    return ""


def run_cull(
    source: Path, settings: CullSettings
) -> tuple[Path, list[tuple[IngestedEmail, dict[str, str]]], list[ProcessingException]]:
    """Run Stages 1-3, then cull. Every record gets CullStatus and CullReason.

    Raises ValueError if a requested custodian does not exist in the collection.
    """
    root, records, exceptions = run_dedupe(source, scope="global")

    available = sorted({email.custodian for email, _ in records})
    if settings.custodians is not None:
        unknown = sorted(set(settings.custodians) - set(available))
        if unknown:
            raise ValueError(
                f"unknown custodian(s): {', '.join(unknown)}. "
                f"Available: {', '.join(available)}"
            )

    # De-duplicate again, but only among the selected custodians. Otherwise a
    # kept custodian's copy could be marked "Duplicate" of a copy we cull away,
    # and the email would disappear completely.
    in_scope = [(e, r) for e, r in records
                if settings.custodians is None or e.custodian in settings.custodians]
    mark_duplicates(in_scope, scope="global")

    for email, row in records:
        reason = cull_reason(email.custodian, row, settings)
        if reason == NOT_SELECTED:
            row["DuplicateStatus"] = row["DuplicateOf"] = row["AllCustodians"] = ""
        row["CullStatus"] = "Excluded" if reason else "Included"
        row["CullReason"] = reason

    return root, records, exceptions


def summary_rows(records: list[tuple[IngestedEmail, dict[str, str]]]) -> list[dict[str, str]]:
    """Build the waterfall: start total, minus each step, equals remaining."""
    removed = Counter(row["CullReason"] for _, row in records if row["CullReason"])
    included = sum(1 for _, row in records if row["CullStatus"] == "Included")

    rows = [{"Step": "Documents processed", "Documents": str(len(records))}]
    rows += [{"Step": f"- {step}", "Documents": str(removed[step])} for step in CULL_STEPS]
    rows.append({"Step": "= Documents included", "Documents": str(included)})
    return rows


def describe(settings: CullSettings) -> list[str]:
    """Human-readable list of the filters used, for the screen."""
    return [
        f"Custodians:  {', '.join(settings.custodians) if settings.custodians else 'all'}",
        f"Date range:  {settings.start or 'any'} to {settings.end or 'any'} (UTC, inclusive)",
        f"Duplicates:  {'kept' if settings.include_duplicates else 'removed'}",
        f"Undated / suspect dates: {'kept' if settings.keep_undated else 'removed'}",
    ]


def iso_date(text: str) -> date:
    """argparse helper: turn 'YYYY-MM-DD' into a date, with a clear error."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a valid date (use YYYY-MM-DD): {text!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 5: cull by custodian and date range.")
    parser.add_argument("--source", type=Path, default=Path("data/maildir"),
                        help="folder containing one subfolder per custodian (default: data/maildir)")
    parser.add_argument("--output-dir", type=Path, default=Path("output"),
                        help="where to write the reports (default: output)")
    parser.add_argument("--custodians", nargs="+", metavar="NAME",
                        help="keep only these custodians (default: all)")
    parser.add_argument("--start", type=iso_date, help="first date to keep, YYYY-MM-DD (UTC)")
    parser.add_argument("--end", type=iso_date, help="last date to keep, YYYY-MM-DD (UTC)")
    parser.add_argument("--include-duplicates", action="store_true",
                        help="keep duplicates instead of removing them")
    parser.add_argument("--keep-undated", action="store_true",
                        help="keep documents with no valid date or a suspect (pre-1990) date")
    args = parser.parse_args()

    if not args.source.is_dir():
        parser.error(f"source folder not found: {args.source}")
    if args.start and args.end and args.start > args.end:
        parser.error(f"--start ({args.start}) is after --end ({args.end})")

    settings = CullSettings(
        custodians=args.custodians,
        start=args.start,
        end=args.end,
        include_duplicates=args.include_duplicates,
        keep_undated=args.keep_undated,
    )
    try:
        root, records, exceptions = run_cull(args.source, settings)
    except ValueError as exc:
        parser.error(str(exc))

    summary = summary_rows(records)
    cull_csv = args.output_dir / "cull.csv"
    summary_csv = args.output_dir / "cull_summary.csv"
    exceptions_csv = args.output_dir / "exceptions.csv"
    write_csv(cull_csv, CULL_FIELDS, [row for _, row in records])
    write_csv(summary_csv, SUMMARY_FIELDS, summary)
    write_csv(exceptions_csv, EXCEPTION_FIELDS, exception_rows(exceptions, root))

    print("=== Culling ===")
    for line in describe(settings):
        print(f"  {line}")
    print()
    for row in summary:
        print(f"  {row['Step']:<36} {row['Documents']:>7}")
    print()
    print(f"Processing exceptions: {len(exceptions)}  -> {exceptions_csv}")
    print(f"Every document with its status: {cull_csv}")
    print(f"Waterfall summary:              {summary_csv}")


if __name__ == "__main__":
    main()
