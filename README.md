# Mini Clinical Data Platform

This project validates four Synthea-style CSV files, normalizes clinical values, creates a pseudonymized and date-shifted allowlisted DuckDB database, checks outputs for raw identifiers, and answers one suppressed aggregate research query.

## Setup

Use Python 3.11 or newer. From the repository directory, install the dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Place `patients.csv`, `conditions.csv`, `medications.csv`, and `observations.csv` in a data folder. The default `data/` and `out/` folders are ignored by Git.

## Run the pipeline

The one command is:

```powershell
python run.py --data data
```

To choose another output directory:

```powershell
python run.py --data path\to\csv-folder --out path\to\output
```

The pipeline prints stage timings and the research answer. It writes `safe.duckdb`, `rejections.csv`, and `rule_counts.csv` under the output directory. Reports contain rule names and counts, not rejected values or patient identifiers. `.secret_key` is generated locally when `PSEUDONYM_KEY` is not set; never share or commit it. The optional `--no-shift` flag is for testing only.

## Start the API

After running the pipeline, start the local API:

```powershell
python scripts/serve.py --out out
```

The server listens only on `127.0.0.1:8000`. `--out` defaults to `out`.

A working research query returns the same count as the command line:

```text
http://127.0.0.1:8000/count?diagnosis=44054006&drug=metformin&lab=4548-4&op=gt&value=5.7&adult_at_drug_start=true&lab_after_drug_start=true
```

This query is refused because it matches fewer than 10 patients:

```text
http://127.0.0.1:8000/count?lab=4548-4&op=gt&value=99.9
```

## Tests and bad-input demo

Run the test suite:

```powershell
python -m pytest -q
```

The made-up invalid-input examples can be demonstrated with:

```powershell
python -m scripts.demo_bad_inputs
```

It reports only the affected rules and counts for an impossible date, a blank medication start date, and a nonnumeric observation. It also demonstrates the standard refusal for a synthetic query with fewer than 10 matches.

## Limits

- Pseudonymized data is not anonymous; auxiliary information may still identify people.
- Small-count suppression does not prevent differencing attacks across multiple queries.
- Unknown or unsupported lab units and conversions are rejected.
- The project has no UI, authentication, query-budget enforcement, or differential privacy.
- No source data or generated secret key is included in the repository.
