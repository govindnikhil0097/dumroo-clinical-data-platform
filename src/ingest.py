"""Load raw CSVs into an IN-MEMORY DuckDB and quarantine bad rows.

Raw data never touches disk. Audit tables hold only table, record number and rule.
"""
import csv
from pathlib import Path

SCHEMA = {  # table: (needed columns, keys that must be non-blank, date columns)
    "patients": (["Id", "BIRTHDATE", "DEATHDATE", "GENDER", "RACE", "ETHNICITY", "MARITAL",
                  "FIRST", "LAST", "SSN", "ADDRESS", "PASSPORT", "DRIVERS"],
                 ["Id", "BIRTHDATE"], ["BIRTHDATE", "DEATHDATE"]),
    "conditions": (["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                   ["PATIENT", "CODE", "START"], ["START", "STOP"]),
    "medications": (["START", "STOP", "PATIENT", "CODE", "DESCRIPTION", "REASONCODE"],
                    ["PATIENT", "CODE", "START"], ["START", "STOP"]),
    "observations": (["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
                     ["PATIENT", "CODE", "DATE"], ["DATE"]),
}
OPTIONAL_DATES = {"DEATHDATE", "STOP"}  # invalid -> blanked and logged, row kept


def date_sql(col):
    """Calendar date exactly as written (first 10 chars), or NULL. No timezone maths."""
    return (f"CASE WHEN regexp_full_match(trim(\"{col}\"), '\\d{{4}}-\\d{{2}}-\\d{{2}}([T ]([01]\\d|2[0-3]):[0-5]\\d(:[0-5]\\d(\\.\\d+)?)?(Z|[+-](0\\d|1[0-4]):?[0-5]\\d)?)?') "
            f"THEN TRY_CAST(left(trim(\"{col}\"), 10) AS DATE) END")


def log(con, rule, table, action, rows, note):
    if rows:
        con.execute("INSERT INTO audit_summary VALUES (?,?,?,?,?)", [rule, table, action, rows, note])


def quarantine(con, table, source):
    """Move every row of `source` that has a rule code into the audit tables."""
    con.execute(f"""INSERT INTO audit_rejections
        SELECT '{table}', row_num, rule, replace(lower(rule), '_', ' ')
        FROM {source} WHERE rule IS NOT NULL""")
    for rule, n in con.execute(f"SELECT rule, count(*) FROM {source} WHERE rule IS NOT NULL GROUP BY 1").fetchall():
        log(con, rule, table, "rejected", n, rule.replace("_", " ").lower())


def load_raw(con, table, path):
    if not path.is_file():
        raise SystemExit(f"Missing input file: {path.name}")
    safe = str(path).replace("'", "''")
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        header = next(csv.reader(f), [])
    cols = ", ".join("'" + c.replace("'", "''") + "': 'VARCHAR'" for c in header)
    # auto_detect=false: a broken line cannot derail DuckDB's format sniffing.
    con.execute(f"""CREATE TABLE raw_{table} AS SELECT row_number() OVER () AS row_num, *
        FROM read_csv('{safe}', auto_detect=false, columns={{{cols}}}, header=true, delim=',',
                      quote='"', escape='"', store_rejects=true)""")
    # DuckDB's reject table contains the raw line: copy only line number and error type.
    bad = con.execute("SELECT line, min(error_type::VARCHAR) FROM reject_errors GROUP BY line").fetchall()
    for line, kind in bad:
        con.execute("INSERT INTO audit_rejections VALUES (?,?,?,?)", [table, line, "MALFORMED_LINE", kind])
    log(con, "MALFORMED_LINE", table, "rejected", len(bad), "unparseable CSV line (row_num = file line)")
    con.execute("DROP TABLE reject_errors; DROP TABLE reject_scans")
    key = "Id" if table == "patients" else "PATIENT"
    if any(r[0] == key for r in con.execute(f"DESCRIBE raw_{table}").fetchall()):
        con.execute(f'UPDATE raw_{table} SET "{key}" = trim("{key}") WHERE "{key}" <> trim("{key}")')
    have = {r[0] for r in con.execute(f"DESCRIBE raw_{table}").fetchall()}
    missing = set(SCHEMA[table][0]) - have
    if missing:
        raise SystemExit(f"{table}.csv is missing columns: {sorted(missing)}")


def check(con, table):
    _, keys, dates = SCHEMA[table]
    cols = [r[0] for r in con.execute(f"DESCRIBE raw_{table}").fetchall() if r[0] != "row_num"]
    all_cols = ", ".join(f'"{c}"' for c in cols)
    cases = ["WHEN copy_no > 1 THEN 'EXACT_DUPLICATE'"]
    cases += [f"WHEN nullif(trim(\"{k}\"), '') IS NULL THEN 'BLANK_{k.upper()}'" for k in keys]
    cases += [f"WHEN ({date_sql(d)}) IS NULL THEN 'INVALID_{d}'" for d in dates if d not in OPTIONAL_DATES]
    if table == "patients":
        cases.append("WHEN id_copies > 1 AND copy_no = 1 THEN 'CONFLICTING_DUPLICATE_ID'")
        extra = ', count(*) OVER (PARTITION BY copy_no, "Id") AS id_copies'
    else:
        cases.append('WHEN "PATIENT" NOT IN (SELECT "Id" FROM ok_patients) THEN \'UNKNOWN_PATIENT\'')
        extra = ""
    con.execute(f"""CREATE TABLE chk_{table} AS
        SELECT *, CASE {' '.join(cases)} END AS rule FROM (
          SELECT *{extra} FROM (
            SELECT *, row_number() OVER (PARTITION BY {all_cols} ORDER BY row_num) AS copy_no
            FROM raw_{table}))""")
    quarantine(con, table, f"chk_{table}")
    for d in dates:
        if d in OPTIONAL_DATES:
            n = con.execute(f"""SELECT count(*) FROM chk_{table} WHERE rule IS NULL
                AND nullif(trim("{d}"), '') IS NOT NULL AND ({date_sql(d)}) IS NULL""").fetchone()[0]
            log(con, f"INVALID_{d}", table, "blanked", n, "invalid optional date set to blank")
    con.execute(f"CREATE TABLE ok_{table} AS SELECT * FROM chk_{table} WHERE rule IS NULL")
    for c in SCHEMA[table][0]:
        n = con.execute(f'SELECT count(*) FROM ok_{table} WHERE "{c}" IS NULL').fetchone()[0]
        log(con, f"BLANK_{c.upper()}_KEPT", table, "kept", n, "blank value, row kept")
    con.execute(f"DROP TABLE chk_{table}")


def ingest(con, data_dir):
    con.execute("""CREATE TABLE audit_rejections(table_name VARCHAR, row_num BIGINT, rule_code VARCHAR, reason VARCHAR);
        CREATE TABLE audit_summary(rule_code VARCHAR, table_name VARCHAR, action VARCHAR, rows_affected BIGINT, note VARCHAR)""")
    for table in SCHEMA:  # patients first: the others are checked against it
        load_raw(con, table, Path(data_dir) / f"{table}.csv")
        check(con, table)
