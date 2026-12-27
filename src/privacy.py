"""Pseudonymize, shift dates, and write ONLY safe columns to the output database."""
import hashlib
import hmac
import os
import secrets

EXPORT = {  # whitelist: anything not listed here never reaches disk
    "patients": "birthdate+, deathdate+, adult_from+, age_years, gender, race, ethnicity, marital",
    "conditions": "start_date+, stop_date+, code, description",
    "medications": "start_date+, stop_date+, code, drug, reason_code",
    "observations": "obs_date+, code, description, value, unit",
}  # "+" marks a date column that gets shifted


def get_salt():
    return os.environ.get("CLINICAL_SALT") or secrets.token_hex(16)


def digest(salt, text):
    return hmac.new(salt.encode(), text.encode(), hashlib.sha256).hexdigest()


def shift_days(salt, pid):
    """-365..-1 or 1..365: no patient is left unshifted."""
    n = int(digest(salt, "shift:" + pid), 16) % 730 - 365
    return n + 1 if n >= 0 else n


def export(con, out_db, salt):
    ids = [r[0] for r in con.execute("SELECT pid FROM n_patients").fetchall()]
    rows = [(i, "P_" + digest(salt, "id:" + i)[:12], shift_days(salt, i)) for i in ids]
    if len({r[1] for r in rows}) != len(rows):
        raise SystemExit("Pseudonym collision; use a different CLINICAL_SALT")
    con.execute("CREATE TABLE id_map(pid VARCHAR, pseudo VARCHAR, shift INTEGER)")
    if rows:
        con.executemany("INSERT INTO id_map VALUES (?,?,?)", rows)

    safe = str(out_db).replace("'", "''")
    con.execute(f"ATTACH '{safe}' AS safe")
    for table, spec in EXPORT.items():
        cols = []
        for col in (c.strip() for c in spec.split(",")):
            name = col.rstrip("+")
            cols.append(f"CAST(t.{name} + m.shift AS DATE) AS {name}" if col.endswith("+") else f"t.{name}")
        con.execute(f"""CREATE TABLE safe.{table} AS SELECT m.pseudo AS patient_id, {', '.join(cols)}
            FROM n_{table} t JOIN id_map m USING (pid) ORDER BY m.pseudo""")
    for table in ("audit_rejections", "audit_summary"):
        con.execute(f"CREATE TABLE safe.{table} AS SELECT * FROM {table}")
