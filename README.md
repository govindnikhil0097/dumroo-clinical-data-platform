# Mini Clinical Data Platform

Turns four clinical CSVs into a pseudonymised DuckDB dataset with an aggregate-only query API.
Answer to the research question on the provided data: **66**.

## Setup (Python 3.13)
    python -m pip install -r requirements.txt

## Run (one command, any folder with the same layout)
    python run.py --data-dir "<folder with the 4 CSVs>"

To serve the local dashboard and aggregate API together:

    python run.py --data-dir "<folder with the 4 CSVs>" --serve

Then open http://127.0.0.1:8000/ for the dashboard or http://127.0.0.1:8000/docs for the API.

Options: `--out-dir out` (default), `--serve` (start the API and dashboard on http://127.0.0.1:8000).

Outputs: `out/clinical.duckdb` (clean, pseudonymised) and `out/report.json` (answer, row counts, audit, leak check).

For stable patient IDs between runs, set a secret salt first (PowerShell):

    $env:CLINICAL_SALT = [guid]::NewGuid().ToString("N")

Keep that value private and reuse it. Without it, a random salt is used for each run.

## API
- `GET /health`, `GET /summary`, `GET /research-question`
- `GET /query/count?condition_code=&medication=&lab_code=&lab_min=&lab_max=&min_age=&max_age=`
  (`medication` is a generic name such as `metformin`; lab limits are inclusive)

## Checks
    python demo.py                      # bad inputs on made-up patients
    python tests/test_pipeline.py       # pipeline tests on made-up patients
    python tests/redteam.py             # attack tests; known failures are explained in AI_LOG.md
    python check.py "<data folder>"     # recounts the answer without pipeline code

The tests use `httpx`, which `requirements.txt` installs.

Never commit the data, `out/`, or your salt. Data: Coherent Data Set, MITRE, CC BY 4.0.
