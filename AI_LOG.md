# AI log

| Tool | Used for |
|---|---|
| Claude | Main code, tests, demo, drafts of these documents |
| Gemini | Code and rubric review |
| ChatGPT | Red-team run |

## What AI got wrong, and what changed
1. Claude's first version rejected 14,680 valid lab rows because units were spelled differently. Found in the
   audit counts; added explicit unit standardisation.
2. Claude then assumed the g/L globulin label was correct and multiplied 10 rows by 10. Value ranges showed
   those numbers were g/dL. Fixed, with a value guard.
3. Claude reported that API checks passed, but the delivered test file did not call the HTTP routes.
4. An AI plan suggested `python -m platform`, which clashes with Python's `platform` module. Used `run.py`.
5. Gemini's review found a loose date check, untrimmed patient IDs and weak API input checks. Fixed.

6. ChatGPT's red-team run reported 38 passes and 19 failures. It found, among others, whitespace-only
   API filters that the earlier input fixes had missed, and canary blind spots. Claude patched the listed items.

7. After patching, ChatGPT's `tests/redteam.py` gave 51 passes and 6 failures. Claude judged them and
   changed no code:
   - NaN globulin: the row is rejected and logged, under the globulin rule rather than the non-numeric one.
   - Unit written as the text "NULL", on a test with no other unit: exported as written. Known minor gap.
   - Repeated audit rule code: the test expects the old name; the rule is now split into two codes.
   - Canary leak count: it counts distinct identifiers, not occurrences, so one planted name counts as 1.
     Plain-word names found only in audit reason/note columns are not flagged.
   - "Normal"/"Blood" surnames: the test puts medical text into the report, which is checked strictly.
     The real report holds only counts and fixed wording.
   - Missing column: stops with a clear error, as intended.

## Checked by me
I ran the pipeline, demo and API on my laptop. `check.py` (written by Claude, separate logic) also gives 66.
