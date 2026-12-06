# eDiscovery Processor

A command-line tool that processes a collection of email the way an eDiscovery platform does. It ingests raw emails, extracts their metadata, de-duplicates with SHA-256, reports search term hits, culls by custodian and date, and produces a Bates-numbered volume with a Concordance load file.

It uses only the Python standard library, so there is nothing to `pip install`.

## EDRM stages covered

The [Electronic Discovery Reference Model (EDRM)](https://edrm.net/) describes the phases of an eDiscovery project. This tool covers the **Processing**, **Analysis** and **Production** phases:

| Stage | Module | EDRM phase | What it does |
|---|---|---|---|
| 1. Ingestion | `ediscovery/ingest.py` | Processing | Walks a maildir collection, parses every email, logs failures as processing exceptions |
| 2. Metadata extraction | `ediscovery/metadata.py` | Processing | Assigns control numbers. Writes custodian, From, To, CC, date (normalized to UTC), subject and path to CSV |
| 3. De-duplication | `ediscovery/dedupe.py` | Processing | Computes a file-level and a content-level SHA-256, marks Primary/Duplicate, global or per-custodian |
| 4. Search term report | `ediscovery/search.py` | Analysis | Searches with whole words, wildcards and phrases. Reports document hits, unique hits and per-custodian counts |
| 5. Culling | `ediscovery/cull.py` | Processing | Filters by custodian and date range as a waterfall, with a reason recorded for every excluded document |
| 6. Production | `ediscovery/produce.py` | Production | Assigns Bates numbers, writes hash-verified natives, extracted text and a Concordance `.dat` load file |

Each stage runs the stages before it, so every command works on its own.

## Install

Requires **Python 3.11 or newer** (developed on 3.13). Developed and tested on Windows.

```powershell
git clone https://github.com/igarcia-sec/ediscovery-processor.git
cd ediscovery-processor
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

On macOS/Linux, use `python3 -m venv .venv`, `source .venv/bin/activate`, and `python3` in place of `py` below.

## Sample data

`samples/maildir/` contains 8 made-up emails from two fake custodians (`doe-j`, `smith-a`). All of them use `example.com` addresses. They follow the same layout as the Enron corpus:

```
samples/maildir/<custodian>/<folder>/<email file>
```

The samples include duplicates on purpose: one copy filed in two folders of the same mailbox, and one email that sits in both custodians' mailboxes. `samples/search_terms.txt` is a sample search term list.

## Usage

Every command reads `data/maildir` by default and writes to `output/`. The examples below use the sample data and write to `output/samples`. Run `py -m ediscovery.<stage> --help` to see every option.

### 1. Ingestion

```powershell
py -m ediscovery.ingest --source samples/maildir
```
```
=== Ingestion summary ===
Emails parsed:         8
Processing exceptions: 0

Emails per custodian:
  doe-j           5
  smith-a         3
```

### 2. Metadata extraction

```powershell
py -m ediscovery.metadata --source samples/maildir --output-dir output/samples
```
Writes `metadata.csv` (one row per email) and `exceptions.csv`.

| Column | Meaning |
|---|---|
| ControlNumber | Unique processing ID, e.g. `DOC000001` |
| Custodian | Mailbox owner (the top-level folder name) |
| From, To, CC | Parsed addresses, separated by `; ` |
| DateSentUTC | Sent date normalized to UTC (`YYYY-MM-DD HH:MM:SS`) |
| DateOriginal | Date as written in the email, with its own time zone |
| Subject | Subject line |
| FilePath | Path relative to the source folder |

### 3. De-duplication

```powershell
py -m ediscovery.dedupe --source samples/maildir --output-dir output/samples
py -m ediscovery.dedupe --source samples/maildir --output-dir output/samples --scope custodian
```
```
=== De-duplication (scope: global) ===
Emails processed: 8
Unique (Primary): 6
Duplicates:       2  (25.0% reduction)
```
Writes `dedup.csv`, which adds `FileHash`, `DedupHash`, `DuplicateStatus`, `DuplicateOf` (the primary's control number) and `AllCustodians`.

### 4. Search term report

```powershell
py -m ediscovery.search --source samples/maildir --terms samples/search_terms.txt --output-dir output/samples
```
```
Term                           DocHits  UniqueHits       doe-j     smith-a
--------------------------------------------------------------------------
budget                               3           0           3           0
contract*                            3           0           2           1
confidential                         2           0           1           1
Project Falcon                       1           0           1           0
energy                               1           1           0           1
merger                               0           0           0           0
--------------------------------------------------------------------------
TOTAL: docs with any hit             5                       3           2
TOTAL: docs with no hits             1                       1           0
TOTAL: docs searched                 6                       4           2
```

Term syntax, one term per line:

- `budget`: whole word, case-insensitive
- `contract*`: wildcard (contract, contracts, contractor)
- `"Project Falcon"`: phrase
- `#`: starts a comment

By default only unique (Primary) documents are searched. Add `--all-docs` to search duplicates too. Writes `search_report.csv` and `search_results.csv` (the terms each document hit).

### 5. Culling

```powershell
py -m ediscovery.cull --source samples/maildir --start 2001-01-01 --end 2001-06-30 --output-dir output/samples
```
```
  Documents processed                        8
  - Custodian not selected                   0
  - Duplicate                                2
  - No valid date                            0
  - Suspect date (before 1990)               0
  - Before start date                        1
  - After end date                           2
  = Documents included                       3
```
Options:

- `--custodians NAME [NAME ...]`: keep only these custodians
- `--start` / `--end YYYY-MM-DD`: inclusive dates, compared in UTC
- `--include-duplicates`: keep duplicates
- `--keep-undated`: keep documents with a missing or placeholder date

Writes `cull.csv` (every document with `CullStatus` and `CullReason`) and `cull_summary.csv`.

### 6. Production

```powershell
py -m ediscovery.produce --source samples/maildir --prefix ABC --output-dir output/samples
```
```
=== Production ===
Documents processed:        8
Included after culling:     6
Documents produced:         6
Bates range:                ABC000001 - ABC000006
Natives hash-verified:      6 of 6
```
It accepts all the culling options, plus:

- `--terms FILE`: produce only documents with a search term hit
- `--start-number` and `--digits`: control the Bates numbers
- `--volume`: the volume name
- `--overwrite`: replace an existing volume

Output:

```
output/samples/production/ABC_VOL001/
├── NATIVES/ABC000001.eml   exact copy of the original, SHA-256 verified
├── TEXT/ABC000001.txt      extracted header fields and body
└── DATA/ABC_VOL001.dat     Concordance load file (þ quote, ASCII 20 separator)
    DATA/ABC_VOL001.csv     the same fields as CSV
```
Load file fields: BEGBATES, ENDBATES, CONTROLNUMBER, CUSTODIAN, ALLCUSTODIANS, FROM, TO, CC, DATESENT, SUBJECT, SHA256, ORIGINALPATH, NATIVELINK, TEXTLINK.

## Results on the Enron email corpus

The tool was run on two custodian mailboxes from the public [Enron Email Dataset](https://www.cs.cmu.edu/~enron/) published by Carnegie Mellon University. Only aggregate numbers are reported here.

**Ingestion and metadata**

| Measure | Result |
|---|---|
| Files in collection | 8,971 (19.9 MB) |
| Emails parsed | 8,971 |
| Processing exceptions | 0 |
| Emails with no parseable date | 0 |
| Emails with a placeholder date (1 Jan 1980 UTC) | 18 |
| Date span of real dates | 1999 – 2002 |

**De-duplication**

| Method | Unique | Duplicates |
|---|---|---|
| Hash of raw file bytes | 8,971 | 0 |
| Hash of normalized content fields, global | 5,038 | **3,933 (43.8%)** |
| Hash of normalized content fields, per custodian | 5,049 | 3,922 (43.7%) |

The 11-document difference between global and per-custodian de-duplication is emails that appear in both custodians' mailboxes.

**Search term report** (with `samples/search_terms.txt`, on the 5,038 unique documents)

| Term | Doc hits | Unique hits |
|---|---|---|
| budget | 95 | 59 |
| contract* | 261 | 147 |
| confidential | 162 | 87 |
| Project Falcon | 0 | 0 |
| energy | 1,488 | 1,391 |
| merger | 58 | 36 |
| **Docs with any hit** | **1,877** | |

`energy` is an example of an over-broad term: it hits about 30% of the documents, and most of those hits are unique to that term.

**Culling waterfall** (`--start 2000-01-01 --end 2001-12-31`)

```
  Documents processed                     8971
  - Custodian not selected                   0
  - Duplicate                             3933
  - No valid date                            0
  - Suspect date (before 1990)              12
  - Before start date                       45
  - After end date                        1324
  = Documents included                    3657
```
Of the 18 placeholder-dated emails, 6 had already been removed as duplicates, so 12 appear under "Suspect date".

**Production**

| Measure | Result |
|---|---|
| Documents produced | 3,657 |
| Bates range | ENR000001 – ENR003657 |
| Natives hash-verified | 3,657 of 3,657 |
| Load file | 3,658 lines (header + 1 per document) |
| Volume size | 18.6 MB (natives 8.9 MB, text 6.7 MB, data 3.0 MB) |

### Running it on the Enron data yourself

Download the corpus from CMU and extract the custodian folders you want into `data/maildir/`. Then run any command without `--source`, for example:

```powershell
py -m ediscovery.produce --prefix ENR --start 2000-01-01 --end 2001-12-31
```

> **`data/` and `output/` are listed in `.gitignore` and are never committed.** The Enron corpus is public, but it holds real people's email. Only code and the made-up sample emails belong in this repository.

## Design notes

**Windows paths ending in a dot (`\\?\` extended paths).**
Enron files are named `1.`, `2.`, and so on. Windows silently strips a trailing dot, so `...\1.` becomes `...\1`, which doesn't exist. A first version skipped every file without raising an error. The tool now resolves the source folder once, adds the `\\?\` extended-length prefix, and builds every file path from that root. Windows then uses those paths exactly as written. `Path.resolve()` and `os.path.relpath()` also strip trailing dots, so they are never called on file paths.

**Two hashes for de-duplication.**
Every Enron file carries its own `X-Folder`, `X-FileName` and `X-Origin` headers. A hash of the raw bytes therefore found **zero** duplicates. The tool computes two SHA-256 values:

- **FileHash** hashes the exact file bytes. It is used for integrity and chain of custody, and production re-checks every native copy against it.
- **DedupHash** hashes the normalized From, To, CC, BCC, sent date (UTC), subject and body, with the fields joined by a separator character. This is the de-duplication key.

If a body can't be decoded, DedupHash falls back to FileHash. That can miss a duplicate, but it can never wrongly mark a unique document as a duplicate.

**De-duplication after custodian culling.**
Culling re-runs de-duplication inside the selected custodians. Otherwise, an email whose primary copy belonged to a culled custodian would be dropped as a "duplicate" and vanish from the review set.

**CSV injection defense.**
A cell that starts with `=`, `+`, `-`, `@`, tab or carriage return can run as a formula when a reviewer opens the CSV in Excel. Such cells get a leading `'` (OWASP guidance). The production `.dat` load file is written from the original values, so produced metadata is not altered.

**Exceptions are never silently dropped.**
Every file goes into one of two lists:

- **parsed emails**
- **processing exceptions:** unreadable files and folders, files outside a custodian folder, metadata or hashing failures, and bodies that could only be partly searched

Each exception is written to `exceptions.csv`, so files found always equal emails processed plus exceptions. In the same spirit, culling excludes documents and records the reason; it never deletes them. Placeholder dates are reported as "Suspect date", not hidden inside the date-range count.

**Defensible, repeatable output.**
Files are processed in sorted order, control and Bates numbers are assigned deterministically, and an existing production volume is never overwritten unless `--overwrite` is given.

## Limitations and possible extensions

- Attachments are not extracted as separate documents (the Enron maildir corpus has no attachments). No family grouping.
- No email threading, near-duplicate detection or Boolean / proximity search (`AND`, `w/5`).
- Documents are produced as natives only. No page images and no `.opt` image cross-reference file.
- Date ranges are compared in UTC. There is no option for a case-specific time zone.
- No automated test suite yet.

## Project structure

```
ediscovery-processor/
├── ediscovery/
│   ├── ingest.py       Stage 1
│   ├── metadata.py     Stage 2
│   ├── dedupe.py       Stage 3
│   ├── search.py       Stage 4
│   ├── cull.py         Stage 5
│   └── produce.py      Stage 6
├── samples/
│   ├── maildir/            made-up sample emails
│   └── search_terms.txt    sample search terms
├── .gitattributes      keeps sample bytes (and hashes) identical across platforms
└── .gitignore          excludes data/, output/, .venv/
```
