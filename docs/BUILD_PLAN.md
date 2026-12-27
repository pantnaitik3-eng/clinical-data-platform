# Mini Clinical Data Platform: Build Plan (Dumroo Problem 3)

Deadline: **28 Dec 2026, 7:00 PM IST**. Submit by **5:00 PM**.

Column names below follow the standard Synthea CSV layout. The real files have **not** been inspected yet, so Step 1 verifies them.

## 0. How to use this with Copilot
1. Put this file in the repo as `docs/BUILD_PLAN.md`.
2. Create `.github/copilot-instructions.md`:

```
Follow docs/BUILD_PLAN.md exactly. Python 3.11+, DuckDB, FastAPI, pytest.
Small pure functions, type hints, short docstrings. Parameterised SQL only.
Never hardcode patient IDs, answers, keys or data paths.
Never print or write raw identifiers, including in logs and errors.
Build one step at a time, with tests. Do not add features not in the plan.
Ask if the real data disagrees with the plan.
```
3. For each step, prompt: *"Implement Step N of the build plan with tests. Then explain the code to me line by line."*
4. Run tests and commit after every step.

## 1. Score map
| Criterion | Points | What earns it |
|---|---|---|
| Data correctness | 25 | Strict rules, row counts, independent cross-check |
| Privacy and safety | 25 | Allowlisted output, leak scan, suppression, bad inputs |
| Code quality | 20 | Small modules, tests, one command |
| Original thinking | 15 | Shift-safe adulthood date, leak gate |
| Demo and AI log | 15 | Clear 3-minute demo, honest log |

## 2. Repo layout
```
run.py                 # python run.py --data <folder> [--out out]
requirements.txt
clinical/
  ingest.py  validate.py  normalize.py  privacy.py
  leakscan.py  query.py  api.py  report.py
scripts/profile.py     # data exploration
scripts/verify.py      # independent answer check
tests/                 # generated fixtures + tests
docs/                  # plan, one-page design
.gitignore             # data/ out/ *.csv *.duckdb .secret_key
```

## 3. Build steps

### Step 1: Profile the data
`scripts/profile.py` prints, per file: columns, row count, exact duplicate rows, blanks per column, date formats, and units per LOINC code. For HbA1c (`4548-4`) also print min, max and units. For metformin, list the distinct descriptions.
Do **not** print patient values. Adjust the rules below to what you find.

### Step 2: Ingestion
- Check that all four files and required columns exist. If not, stop with a clear message.
- Read every column as text into an **in-memory** DuckDB. Capture malformed lines (`store_rejects`).
- Keep a `record_no` per row.
- `rejections` output: `file, record_no, rule, action`. No IDs, no values.
- Check this for each file: `rows read = kept + removed`. Fail the run if it doesn't balance.

### Step 3: Validation and normalization
| Case | Rule |
|---|---|
| Exact duplicate row | Keep first, log the others |
| Unknown patient | Reject |
| Duplicate patient ID with different data | Reject all copies and their records |
| Missing or invalid birth date | Reject patient and their records |
| Date format | Accept `YYYY-MM-DD` or ISO timestamp. Use the first 10 characters, parsed strictly. No timezone conversion |
| Impossible date, before birth, or start in the future | Reject row |
| STOP before START | Keep row, blank STOP, flag |
| Blank STOP | Keep (ongoing) |
| Blank patient, code, start date or lab value | Reject |
| Record after death | Keep, flag |
| Non-numeric observation | Exclude from the safe store and log it. Free text can leak identity |
| HbA1c in `mmol/mol` | `% = value × 0.09148 + 2.152` |
| HbA1c unknown unit, or outside 2 to 20 % | Reject |
| Other lab codes | One canonical unit per code (the most common). Convert with a known table, otherwise reject |
| Drug name | Lowercase ingredient names, dose and form removed. Keep RxNorm code. Flag unmapped names |

Any metformin description, including combination drugs, counts as metformin. Write one test for that.

The report lists every rule with its affected row count.

### Step 4: Privacy
- Key: `PSEUDONYM_KEY` environment variable, or generate `.secret_key` on first run.
- Token = HMAC-SHA256(key, field type + value), truncated to 16 hex characters. Check for collisions.
- Output tables are an **allowlist**:
  - `patients(pid, name_token, address_token, ssn_token, drivers_token, passport_token, sex, adult_date)`
  - `conditions(pid, code, date)`
  - `medications(pid, rxnorm, drug, start_date, stop_date)`
  - `observations(pid, loinc, value, unit, date)`
- Blank identifiers stay blank. Don't tokenise empty strings.
- Do not store birth date, ZIP, coordinates, birthplace, city or encounter IDs.
- Only this safe database is written to disk.

### Step 5: Date shifting and adulthood
- Offset per patient: `-(1 + HMAC(key, "shift"+id) % 365)` days, applied to every date.
- **Before shifting**, compute `adult_date` = 18th birthday (29 Feb becomes 1 Mar).
- Shift `adult_date` too. Adult at start means `first_metformin >= adult_date`.
- Why: shifting a birth date and then recalculating age can flip edge cases around leap years. Shifting the threshold itself cannot.
- Flag `--no-shift` exists for testing. The answer must match with and without it.
- Limit to state: intervals between a patient's events are preserved.

### Step 6: Leak gate (your extra feature)
- Collect raw IDs, SSN, licence, passport, first, last and maiden names, and addresses in memory.
- Scan every output: each text column of the safe database, reports and logs.
- On any hit, delete the outputs and exit non-zero. Report the file and field, never the value.
- Test it by deliberately planting a name.

### Step 7: Query and API
One function, used by both CLI and API:

`count(diagnosis?, drug?, lab?, op?, value?, adult_at_drug_start?, lab_after_drug_start?)`

- Returns a **distinct patient count** only.
- Refuse if the count is under 10 (including 0).
- Refuse if `total patients − count` is between 1 and 9.
- Use one identical refusal message, so a refusal reveals nothing.
- Allow only known parameters and operators. Allow one decimal place in thresholds.
- `lab_after_drug_start`: lab date **strictly later** than the first start of that drug.
- Endpoint: `GET /count`. No record endpoints. Errors must not echo data.

Research question:
`diagnosis=44054006, drug=metformin, lab=4548-4, op=gt, value=5.7, adult_at_drug_start=true, lab_after_drug_start=true`

`run.py` prints this answer at the end, through the same suppression.

### Step 8: Cross-check
`scripts/verify.py` calculates the answer from raw CSVs using **pandas only**, importing nothing from `clinical/`. Both numbers must match. If they differ, find out which rule caused it and document it.

### Step 9: Tests
Build a tiny fake folder in code, with at least 12 matching patients so the count isn't suppressed.

| Bad input or edge | Expected |
|---|---|
| HbA1c 53 mmol/mol | Converted to about 7.0 % |
| HbA1c 53 labelled `%` | Rejected as out of range |
| Date `2023-02-30` | Rejected |
| Record for unknown patient | Rejected |
| Query matching one patient | Refused |
| Query matching everyone but one | Refused |
| Test on the metformin start day | Not counted |
| HbA1c exactly 5.7 | Not counted |
| 18th birthday on the start day | Counted |
| Duplicate row | Removed and logged |
| Shift on vs off | Same answer |
| Planted name in output | Run fails |

## 4. Combined-query attack (written answer)
Suppressing small counts is not enough: two large counts can differ by one person.
Proposed, not coded:
- Offer only approved filters and fixed threshold bands.
- Log queries per user and refuse a new one if its patient set differs from an earlier one by 1 to 9 patients.
- Set a query budget and require authentication.
- For public use, add noise (differential privacy) or round counts.
- Limit: colluding users can get around per-user logs, so audit across users too.

## 5. Timeline
| IST | Work | Done when |
|---|---|---|
| 27th, 7–9 PM | Setup, Step 1 | You know the data quirks |
| 9 PM–1 AM | Steps 2–3, draft query | A first answer exists |
| 1–3 AM | Steps 4–6 | Leak gate passes |
| 3–8 AM | Sleep | |
| 8–11 AM | Steps 7–9 | All tests pass |
| 11 AM–1 PM | Clean clone test, another folder | One command works |
| 1–3 PM | README, one page | |
| 3–5 PM | Demo, submit | |

If late, start at the current row. Cut the API polish first, never the tests or privacy.

## 6. Deliverables

**README:** what it does, install, the one command, API example, how to run tests, where outputs go. State that no data or keys are included.

**One page:**
1. Pipeline diagram
2. Key decisions and why
3. Row counts per rule
4. Limits: pseudonymised data is not anonymous; combined queries are not enforced; unknown units are rejected
5. Left out: UI, authentication, differential privacy
6. Where your extra feature came from (your own words, truthfully)
7. AI log

| Used AI for | What it got wrong | What I changed or rejected |
|---|---|---|

Fill this as you work, with real entries only.

**Demo (3 minutes):** problem (20 s), one command (30 s), rejection report (30 s), answer and cross-check (30 s), bad inputs and refusals (50 s), leak gate and date shift (20 s).

## 7. Finals preparation (15-minute live call)
Be able to answer:
- Why HMAC instead of a plain hash?
- Why not compute age from days / 365?
- What happens with combination drugs?
- How could someone still identify a patient?

Practise these changes: new threshold, different drug, filter by sex, minimum count of 20.

## 8. Final checklist
- [ ] Fresh clone runs with one command
- [ ] Works on a different folder
- [ ] Tests pass, cross-check matches
- [ ] No data, keys or patient values in the repo or its git history
- [ ] README, one page, demo link open correctly
- [ ] Submitted by 5 PM
