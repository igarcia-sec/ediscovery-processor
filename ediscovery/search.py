"""Stage 4 - Search term report.

Read a list of search terms from a text file, search every email's subject
and body, and report how many documents each term hits, overall and per
custodian.

Term syntax (one per line in the terms file):
    budget            whole word, case-insensitive (does NOT match "budgets")
    contract*         wildcard: contract, contracts, contractor, ...
    "Project Falcon"  phrase: words next to each other (quotes optional)
    # comment         ignored, as are blank lines

By default only unique documents (Primary after global de-duplication) are
searched, the same set a review team would look at. Use --all-docs to
search duplicates too.

Writes:
    <output-dir>/search_report.csv    one row per term: doc hits, unique hits, per custodian
    <output-dir>/search_results.csv   one row per searched document with the terms it hit
    <output-dir>/exceptions.csv       files that could not be processed or fully searched

Run it:
    py -m ediscovery.search --source samples/maildir --terms samples/search_terms.txt
"""

import argparse
import re
from collections import Counter
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from ediscovery.dedupe import body_text, run_dedupe
from ediscovery.ingest import IngestedEmail, ProcessingException
from ediscovery.metadata import (
    EXCEPTION_FIELDS,
    clean_text,
    csv_safe,
    exception_rows,
    write_csv,
)

RESULT_FIELDS = [
    "ControlNumber",
    "Custodian",
    "DateSentUTC",
    "From",
    "Subject",
    "FilePath",
    "HitCount",   # how many different terms this document hit
    "HitTerms",   # which terms, joined with "; "
]


@dataclass
class SearchTerm:
    text: str              # the term as written in the terms file
    pattern: re.Pattern    # the compiled regular expression that finds it


def compile_term(term: str) -> re.Pattern:
    """Turn one search term into a regular expression.

    Each word is escaped so characters like . or + are matched literally.
    A trailing * becomes \\w* ("any letters/digits after this").
    Words in a phrase may be separated by any whitespace, including line breaks.
    (?<!\\w) and (?!\\w) mean "no letter or digit right before / after", which
    gives whole-word matching even for terms like "AT&T" or "C++".
    """
    parts = []
    for word in term.split():
        if word.endswith("*"):
            stem = word.rstrip("*")
            if not stem:
                raise ValueError(f"wildcard needs at least one character before *: {term!r}")
            parts.append(re.escape(stem) + r"\w*")
        else:
            parts.append(re.escape(word))
    pattern = r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)"
    return re.compile(pattern, re.IGNORECASE)


def load_terms(path: Path) -> list[SearchTerm]:
    """Read the terms file. Skips blanks, comments and repeated terms."""
    terms: list[SearchTerm] = []
    seen: set[str] = set()

    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1].strip()          # "Project Falcon" -> Project Falcon
        if text.lower() in seen:
            continue
        try:
            terms.append(SearchTerm(text, compile_term(text)))
        except ValueError as exc:
            raise ValueError(f"{path}, line {line_number}: {exc}") from exc
        seen.add(text.lower())

    if not terms:
        raise ValueError(f"no search terms found in {path}")
    return terms


def searchable_text(message: EmailMessage) -> tuple[str, bool]:
    """Return (subject + body, fully_searchable).

    If the body can't be decoded, only the subject is searched and the
    document is flagged so it shows up in the exceptions report.
    """
    subject = clean_text(message.get("Subject"))
    body = body_text(message)
    if body is None:
        return subject, False
    return subject + "\n" + body, True


def search_documents(
    records: list[tuple[IngestedEmail, dict[str, str]]], terms: list[SearchTerm]
) -> tuple[dict[str, list[str]], list[ProcessingException]]:
    """Search every document for every term.

    Returns {control number: [terms it hit]} and a list of documents
    that could only be partly searched.
    """
    hits: dict[str, list[str]] = {}
    exceptions: list[ProcessingException] = []

    for email, row in records:
        text, fully_searchable = searchable_text(email.message)
        if not fully_searchable:
            exceptions.append(ProcessingException(
                email.custodian, email.path, "search: body could not be decoded; searched subject only"
            ))
        hits[row["ControlNumber"]] = [t.text for t in terms if t.pattern.search(text)]

    return hits, exceptions


def build_report(
    records: list[tuple[IngestedEmail, dict[str, str]]],
    terms: list[SearchTerm],
    hits: dict[str, list[str]],
) -> tuple[list[str], list[dict[str, str]]]:
    """Build the hit report: one row per term, plus total rows at the bottom.

    DocHits    documents containing the term
    UniqueHits documents containing this term and NO other term
               (shows what you would lose by dropping the term)
    <custodian> documents from that custodian containing the term
    """
    custodians = sorted({email.custodian for email, _ in records})
    doc_hits: Counter[str] = Counter()
    unique_hits: Counter[str] = Counter()
    per_custodian: Counter[tuple[str, str]] = Counter()
    any_hit: Counter[str] = Counter()     # per custodian: docs hitting at least one term
    searched: Counter[str] = Counter()    # per custodian: docs searched

    for email, row in records:
        found = hits[row["ControlNumber"]]
        searched[email.custodian] += 1
        if found:
            any_hit[email.custodian] += 1
        if len(found) == 1:
            unique_hits[found[0]] += 1
        for term in found:
            doc_hits[term] += 1
            per_custodian[(term, email.custodian)] += 1

    fieldnames = ["Term", "DocHits", "UniqueHits"] + custodians
    rows: list[dict[str, str]] = []
    for term in terms:
        row = {
            "Term": csv_safe(term.text),
            "DocHits": str(doc_hits[term.text]),
            "UniqueHits": str(unique_hits[term.text]),
        }
        for custodian in custodians:
            row[custodian] = str(per_custodian[(term.text, custodian)])
        rows.append(row)

    total_hits = sum(any_hit.values())
    total_searched = sum(searched.values())
    rows.append({"Term": "TOTAL: docs with any hit", "DocHits": str(total_hits), "UniqueHits": "",
                 **{c: str(any_hit[c]) for c in custodians}})
    rows.append({"Term": "TOTAL: docs with no hits", "DocHits": str(total_searched - total_hits),
                 "UniqueHits": "", **{c: str(searched[c] - any_hit[c]) for c in custodians}})
    rows.append({"Term": "TOTAL: docs searched", "DocHits": str(total_searched), "UniqueHits": "",
                 **{c: str(searched[c]) for c in custodians}})
    return fieldnames, rows


def print_report(fieldnames: list[str], rows: list[dict[str, str]], scope_note: str) -> None:
    """Print the report as a simple aligned table."""
    width = max(len(r["Term"]) for r in rows) + 2
    print(f"=== Search term report ({scope_note}) ===")
    header = f"{'Term':<{width}}" + "".join(f"{name:>12}" for name in fieldnames[1:])
    print(header)
    print("-" * len(header))
    for number, row in enumerate(rows):
        if number == len(rows) - 3:          # the last 3 rows are the TOTAL rows
            print("-" * len(header))
        print(f"{row['Term']:<{width}}" + "".join(f"{row[name]:>12}" for name in fieldnames[1:]))


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 4: search term hit report.")
    parser.add_argument(
        "--source",
        type=Path,
        default=Path("data/maildir"),
        help="folder containing one subfolder per custodian (default: data/maildir)",
    )
    parser.add_argument(
        "--terms",
        type=Path,
        required=True,
        help="text file with one search term per line",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="where to write the reports (default: output)",
    )
    parser.add_argument(
        "--all-docs",
        action="store_true",
        help="also search duplicates (default: unique documents only)",
    )
    args = parser.parse_args()

    if not args.source.is_dir():
        parser.error(f"source folder not found: {args.source}")
    if not args.terms.is_file():
        parser.error(f"terms file not found: {args.terms}")
    try:
        terms = load_terms(args.terms)
    except ValueError as exc:
        parser.error(str(exc))

    root, records, exceptions = run_dedupe(args.source, scope="global")
    if args.all_docs:
        scope_note = "all documents, including duplicates"
    else:
        records = [(e, r) for e, r in records if r["DuplicateStatus"] == "Primary"]
        scope_note = "unique documents only"

    hits, search_exceptions = search_documents(records, terms)
    exceptions += search_exceptions

    fieldnames, report_rows = build_report(records, terms, hits)

    result_rows = []
    for _, row in records:
        found = hits[row["ControlNumber"]]
        result = {name: row[name] for name in RESULT_FIELDS if name in row}
        result["HitCount"] = str(len(found))
        result["HitTerms"] = csv_safe("; ".join(found))
        result_rows.append(result)

    report_csv = args.output_dir / "search_report.csv"
    results_csv = args.output_dir / "search_results.csv"
    exceptions_csv = args.output_dir / "exceptions.csv"
    write_csv(report_csv, fieldnames, report_rows)
    write_csv(results_csv, RESULT_FIELDS, result_rows)
    write_csv(exceptions_csv, EXCEPTION_FIELDS, exception_rows(exceptions, root))

    print_report(fieldnames, report_rows, scope_note)
    print()
    print(f"Processing exceptions: {len(exceptions)}  -> {exceptions_csv}")
    print(f"Hit report:        {report_csv}")
    print(f"Per-document hits: {results_csv}")


if __name__ == "__main__":
    main()
