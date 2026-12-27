"""Zero-PII canary: search every output for real identifiers from the input folder."""
import csv
import re
from pathlib import Path

import duckdb

FIELDS = ["Id", "FIRST", "LAST", "MAIDEN", "SSN", "ADDRESS", "PASSPORT", "DRIVERS",
          "BIRTHPLACE", "CITY", "COUNTY", "ZIP", "LAT", "LON"]
TOKEN = re.compile(r"[a-z0-9\-.]+")
PSEUDONYM = re.compile(r"p_[0-9a-f]{12}")
VOCABULARY = {"description", "note", "drug", "reason"}  # shared medical / pipeline wording


def identifiers(data_dir):
    """Read with the csv module so malformed rows are still included."""
    found = set()
    with open(Path(data_dir) / "patients.csv", newline="", encoding="utf-8-sig", errors="replace") as f:
        for row in csv.DictReader(f):
            found |= {(row.get(k) or "").strip().lower() for k in FIELDS}
    return {v for v in found if len(v) >= 3}


def tokens_of(text):
    words = {t.strip(".-") for t in TOKEN.findall(PSEUDONYM.sub(" ", text))}
    return words | {w.rstrip("0123456789") for w in words}  # catches smith123


def scan(data_dir, db_path, extra_texts):
    secrets_ = identifiers(data_dir)
    data, vocabulary, numbers = {t.lower() for t in extra_texts}, set(), set()
    with duckdb.connect(str(db_path), read_only=True) as con:
        columns = con.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
            WHERE data_type <> 'DATE'""").fetchall()
        for table, col, kind in columns:
            values = {r[0].lower() for r in con.execute(
                f'SELECT DISTINCT CAST("{col}" AS VARCHAR) FROM "{table}"').fetchall() if r[0]}
            if kind != "VARCHAR":
                numbers |= values
            elif col in VOCABULARY:
                vocabulary |= values
            else:
                data |= values

    single = {s for s in secrets_ if TOKEN.fullmatch(s)}
    phrases = secrets_ - single
    blob, words = "\n".join(data), "\n".join(vocabulary)
    leaked = single & tokens_of(blob)
    # A surname such as "Normal" may be a medical word: in shared wording only distinctive values count.
    leaked |= {s for s in single & tokens_of(words) if not s.isalpha()}
    leaked |= {s for s in single & numbers if not s.isdigit()}  # ZIPs would collide with counts
    leaked |= {s for s in phrases if s in blob or s in words}
    return {"identifiers_checked": len(secrets_), "leaks": len(leaked)}
