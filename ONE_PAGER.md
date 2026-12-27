# Design, rules and limits

**Flow.** Raw CSVs load into an in-memory DuckDB, are validated and normalised, then only whitelisted
columns are written to disk. Raw identifiers are never written to the output database.

## Rules and rows affected (provided data)
| Rule | Rows | Why |
|---|---|---|
| Exact duplicate observations removed (one copy kept) | 1,249 | Would double-count |
| Globulin labelled g/L: value 1-6 relabelled g/dL; 10.5-60 divided by 10; anything else rejected | 12,773 relabelled | Label did not match values |
| eGFR `mL/min` to `mL/min/{1.73_m2}` | 14,640 | Same test, two spellings |
| `[IU]/L` to `U/L` (three enzymes) | 30 | Equivalent units |
| Drug descriptions reduced to ingredient names | 371,210 | Generic names |
| Text or blank lab values not exported | 108,308 | Free text could identify people |
| Blank STOP kept (conditions 22,007; medications 11,819) | 33,826 | May be ongoing |
| Blank REASONCODE kept | 83,270 | Optional field |
| Blank UNITS kept | 51,831 | Not every value has a unit |
| Blank DEATHDATE / MARITAL / PASSPORT / DRIVERS kept | 2,000 / 292 / 104 / 55 | Optional fields |
| Medication STOP before START, flagged and kept | 70 | Start date is still usable |

Dates are the first 10 characters as written, with no timezone conversion. Invalid dates, unknown patients,
and bad HbA1c values or units are rejected and recorded with table, row number and rule.

In the provided data there were no invalid dates, unknown patients or rejected HbA1c rows. HbA1c in
mmol/mol would be converted as `0.09148 * value + 2.152`. The research answer is **66**; `report.json`
shows the cohort step by step under `funnel`.

## Privacy
IDs become salted HMAC pseudonyms. Names, addresses, ID numbers, encounter and payer IDs are dropped.
Each patient's dates shift by one non-zero offset of up to 365 days. An exact 18th-birthday date is shifted
with them, so leap days cannot change the answer. Counts under 10 (including 0) are refused, as are counts
where all but 1-9 patients match.

## Several queries that reveal one person (not coded)
Two allowed counts can still differ by one patient (for example, the same filter with a slightly different
age). I would: require login and log queries; refuse a query whose patient set differs from an earlier one by
1-9 patients; limit how finely filters can be set; and add calibrated noise (differential privacy) with a query
budget. Rounding alone is not enough.

## Own feature: PII canary
After each run it searches the outputs for names, SSNs, addresses, patient IDs, passport and licence numbers
from the input, and deletes the database if any is found. The idea was suggested by an AI assistant during
planning: test the privacy promise instead of assuming it.

## Limits and what was left out
- Drug names come from a text rule, not RxNorm. Combination drugs containing metformin are grouped as metformin.
- The canary skips plain-word names in medical text, and does not check city, ZIP or coordinates (never exported).
- Shifted birth and death dates still show lifespan, including ages over 90.
- Audit row numbers can be traced by someone who already holds the raw files.
- `age_years` is at death or the latest observation, capped at 90, and blank if death precedes birth.
- Unit fixes are a hand-written list. New unit variants in another folder are rejected as MIXED_UNIT.
- No login, rate limit or user interface.
