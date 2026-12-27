# SPEC.md — Mini Clinical Data Platform (Dumroo Hackathon Problem 3)

## Goal
One-command Python + DuckDB pipeline turning any folder containing `patients.csv`, `conditions.csv`, `medications.csv`, and `observations.csv` into a clean, pseudonymized, aggregate-only clinical dataset and FastAPI query service.

## Research Question
> How many patients aged 18 or over when they started metformin, with type 2 diabetes, had at least one HbA1c above 5.7% after their first metformin date?

Exact rules:
- Type 2 diabetes: `conditions.CODE = '44054006'` (any date).
- First metformin date: earliest normalized calendar `START` date of any medication row whose normalized generic name is `metformin` (raw code `860975` / description contains `metformin`).
- Age >= 18: exact calendar anniversary check: `first_metformin_date >= BIRTHDATE + 18 years` (NOT `days // 365`).
- HbA1c > 5.7%: `observations.CODE = '4548-4'`, normalized unit `%`, numeric value strictly `> 5.7`, normalized calendar `DATE` strictly `> first_metformin_date`.
- Use calendar dates **as written** in the files (`YYYY-MM-DD` prefix, zero timezone conversion).

## Real Schema (Verified via profile_data.py)
- `patients.csv` (3,539 rows): `Id, BIRTHDATE, DEATHDATE, SSN, DRIVERS, PASSPORT, PREFIX, FIRST, LAST, SUFFIX, MAIDEN, MARITAL, RACE, ETHNICITY, GENDER, BIRTHPLACE, ADDRESS, CITY, STATE, COUNTY, ZIP, LAT, LON, HEALTHCARE_EXPENSES, HEALTHCARE_COVERAGE`
- `conditions.csv` (35,874 rows): `START, STOP, PATIENT, ENCOUNTER, CODE, DESCRIPTION`
- `medications.csv` (371,210 rows): `START, STOP, PATIENT, PAYER, ENCOUNTER, CODE, DESCRIPTION, BASE_COST, PAYER_COVERAGE, DISPENSES, TOTALCOST, REASONCODE, REASONDESCRIPTION`
- `observations.csv` (1,480,409 rows): `DATE, PATIENT, ENCOUNTER, CODE, DESCRIPTION, VALUE, UNITS, TYPE`

## Pipeline Modules
1. `src/ingest.py`
   - Load all 4 CSVs with `all_varchar=true` into DuckDB raw views.
   - Validate schema, non-empty required keys, valid calendar dates (`YYYY-MM-DD` prefix that parses as a real calendar date), valid foreign key (`PATIENT` exists in `patients.Id`), and exact duplicate rows (keep 1, quarantine extras).
   - Quarantine table `audit_rejections`: `(table_name, row_num, rule_code, reason)`. **NEVER** store raw CSV rows, names, addresses, or raw patient IDs in `audit_rejections`.
   - Record rule-level counts in `audit_summary`: `(rule_code, table_name, action, rows_affected, note)`.

2. `src/normalize.py`
   - Dates: extract literal `YYYY-MM-DD` prefix (works for both 10-char dates and 20-char ISO timestamps). Reject impossible dates (e.g., `2025-02-30`).
   - Medications: normalize `DESCRIPTION` to lowercase generic ingredient name (`generic_name`), e.g., any string containing `metformin` -> `metformin`. Log how many rows changed.
   - Observations: normalize `CODE = '4548-4'` to `%`. If `UNITS` is `mmol/mol` (e.g., bad-input test), convert via `NGSP = 0.09148 * val + 2.152` and log conversion. If `UNITS` is incompatible (e.g., `mg/dL`, blank for `4548-4`) or `VALUE` is non-numeric, reject into `audit_rejections`. For non-`4548-4` observations with blank `UNITS`, keep if valid and log count in `audit_summary`.
   - Keep rows with blank `STOP`, `REASONCODE`, `REASONDESCRIPTION`, `ENCOUNTER` (log counts in `audit_summary`).

3. `src/privacy.py`
   - Read salt from `CLINICAL_SALT` env var; if unset, generate a random ephemeral salt via `secrets.token_hex(16)` for the run (never hardcode secrets).
   - Replace `Id`/`PATIENT` with stable HMAC-SHA256 pseudonym `P_<12-hex-chars>`.
   - Drop ALL direct PII columns from `clean_patients`: `Id, SSN, DRIVERS, PASSPORT, PREFIX, FIRST, LAST, SUFFIX, MAIDEN, ADDRESS, CITY, STATE, COUNTY, ZIP, LAT, LON, BIRTHPLACE`. Keep only `patient_pid, birth_year` (or shifted dates), `GENDER, RACE, ETHNICITY, MARITAL, HEALTHCARE_EXPENSES, HEALTHCARE_COVERAGE`.
   - **Bonus 1 (Date Shifting):** Deterministically derive an integer shift in `[-365, +365]` days per patient from HMAC-SHA256, shift every date column for that patient across all 4 clean tables by the same offset, and prove in `tests/` that the research question count is identical before and after shifting.

4. `src/query_api.py`
   - FastAPI service reading the persisted `.duckdb` file.
   - **Aggregate counts ONLY** — zero row-level patient endpoints.
   - Enforce `k >= 10` suppression: any query returning `< 10` (and `> 0`) returns HTTP 200 with `{"suppressed": true, "reason": "Count below minimum privacy threshold (k=10)"}` and omits the exact number.
   - Endpoints:
     - `GET /health`
     - `GET /summary` (cleaning funnel, audit_summary, rejection counts by rule)
     - `GET /research-question` (exact answer + breakdown of cohort funnel: total patients -> diabetes -> metformin -> age >= 18 -> HbA1c > 5.7% after first metformin date)
     - `GET /query/count?condition_code=&medication=&lab_code=&lab_min=&lab_max=&min_age=&max_age=` (returns aggregate patient count with `k>=10` check)

5. `src/canary.py` (**Bonus 2: Zero-PII Canary Scanner**)
   - Reads raw identifying values (`FIRST`, `LAST`, `SSN`, `ADDRESS`, raw `Id`, `PASSPORT`, `DRIVERS`) from `--data-dir` in memory, scans all generated output files/JSONs/`audit_rejections`/`audit_summary`, and asserts ZERO matches leaked.

6. `run.py`
   - Single command: `python run.py --data-dir <path> [--out-dir out] [--serve]`
   - Runs ingest -> normalize -> privacy -> research question -> canary scan -> prints a clean summary report + saves `out/report.json` and `out/clinical.duckdb`.