"""Synthetic-only adversarial checks for Dumroo Problem 3.

Run from the repository root with:
    python tests/redteam.py

Optional: python tests/redteam.py --repo C:/path/to/dumroo-clinical-data-platform
The suite creates all CSVs and DuckDB files under a temporary directory. It never
opens the project's `out/` files or any real clinical dataset.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


PAT = ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST",
       "ADDRESS", "MARITAL", "RACE", "ETHNICITY", "GENDER"]
CON = ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"]
MED = ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "REASONCODE"]
OBS = ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]


@dataclass
class Result:
    name: str
    status: str
    detail: str
    rule: str = "-"
    count: str = "-"


RESULTS: list[Result] = []
ROOT: Path
RUN = None
DUCKDB = None
SCAN = None
COUNT_PATIENTS = None
TESTCLIENT = None
CODE_ROOT: Path


class Fixture:
    def __init__(self, path: Path, *, bom: bool = False, extra_patient_columns=()):
        self.path = path
        self.path.mkdir(parents=True, exist_ok=True)
        self.headers = {
            "patients": PAT + list(extra_patient_columns),
            "conditions": CON,
            "medications": MED,
            "observations": OBS,
        }
        self.rows: dict[str, list[list[str]]] = {name: [] for name in self.headers}
        self.bom = bom
        # Twenty qualifying and twenty non-qualifying people keep both sides of
        # the k=10 output guard above threshold in targeted single-person tests.
        for i in range(40):
            pid = f"control-{i:02d}"
            self.patient(pid, "1970-02-03", first=f"First{i}", last=f"Last{i}")
            if i < 20:
                self.condition(pid, "2000-01-01", "44054006", "Diabetes")
                self.med(pid, "2010-05-01T10:00:00Z", "860975", "Metformin 500 MG Oral Tablet")
                self.obs(pid, "2011-01-01T10:00:00Z", "4548-4", "HbA1c", "6.5", "%")

    def patient(self, pid, birth="1970-01-01", death="", first="Alex", last="Example", **extra):
        values = {"Id": pid, "BIRTHDATE": birth, "DEATHDATE": death, "SSN": "900-00-0001",
                  "DRIVERS": "DUMMY-1", "PASSPORT": "PSEUDO-1", "FIRST": first, "LAST": last,
                  "ADDRESS": "1 Synthetic Street", "MARITAL": "M", "RACE": "white",
                  "ETHNICITY": "nonhispanic", "GENDER": "F"}
        values.update(extra)
        self.rows["patients"].append([str(values.get(h, "")) for h in self.headers["patients"]])

    def condition(self, pid, start="2000-01-01", code="44054006", desc="Diabetes", stop=""):
        self.rows["conditions"].append([start, stop, pid, "enc-1", code, desc])

    def med(self, pid, start="2010-01-01", code="860975", desc="Metformin 500 MG", stop=""):
        self.rows["medications"].append([start, stop, pid, "enc-1", code, desc, ""])

    def obs(self, pid, day="2011-01-01", code="4548-4", desc="HbA1c", val="6.5", unit="%"):
        self.rows["observations"].append([day, pid, "enc-1", code, desc, str(val), unit, "numeric"])

    def write(self, malformed: dict[str, list[str]] | None = None):
        malformed = malformed or {}
        for table, header in self.headers.items():
            enc = "utf-8-sig" if self.bom and table == "patients" else "utf-8"
            with (self.path / f"{table}.csv").open("w", encoding=enc, newline="") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerow(header)
                w.writerows(self.rows[table])
                for raw in malformed.get(table, []):
                    f.write(raw + "\n")
        return self.path


def check(name: str, predicate: Callable[[], tuple[bool, str, str, str] | bool], *, default_rule="-"):
    try:
        value = predicate()
        if isinstance(value, tuple):
            ok, detail, rule, count = value
        else:
            ok, detail, rule, count = bool(value), "assertion", default_rule, "-"
        RESULTS.append(Result(name, "PASS" if ok else "FAIL", detail, rule, str(count)))
    except BaseException as exc:
        RESULTS.append(Result(name, "FAIL", f"{type(exc).__name__}: {exc}", default_rule, "-"))


def make_run(name: str, mutator: Callable[[Fixture], None] | None = None, *, bom=False,
             extra_patient_columns=()):
    f = Fixture(ROOT / name / "data", bom=bom, extra_patient_columns=extra_patient_columns)
    if mutator:
        mutator(f)
    f.write()
    report, db = RUN(f.path, ROOT / name / "out")
    return f, report, Path(db)


def audit(db: Path):
    with DUCKDB.connect(str(db), read_only=True) as con:
        rej = con.execute("SELECT rule_code, count(*) FROM audit_rejections GROUP BY 1").fetchall()
        summary = con.execute("SELECT rule_code, sum(rows_affected) FROM audit_summary GROUP BY 1").fetchall()
        return dict(rej), dict(summary)


def saved_count(report):
    answer = report.get("research_answer", {})
    return answer.get("count") if not answer.get("suppressed") else f"SUPPRESSED:{answer.get('reason')}"


def query_db(db: Path, sql: str, args=()):
    with DUCKDB.connect(str(db), read_only=True) as con:
        return con.execute(sql, args).fetchall()


def add_person_case(f: Fixture, pid="edge", birth="2000-01-01", *, diabetes=True,
                    meds=(), labs=(), first="Alice", last="Normal"):
    f.patient(pid, birth, first=first, last=last)
    if diabetes:
        f.condition(pid)
    for date_, code, desc in meds:
        f.med(pid, date_, code, desc)
    for date_, code, desc, val, unit in labs:
        f.obs(pid, date_, code, desc, val, unit)


def expected_delta_case(name, meds, labs, *, birth="2000-01-01", diabetes=True, expected_delta=1):
    def mut(f):
        add_person_case(f, name, birth, diabetes=diabetes, meds=meds, labs=labs)
    _, report, db = make_run("research-" + name, mut)
    count = saved_count(report)
    ok = count == 20 + expected_delta
    return ok, f"answer={count}; expected {20 + expected_delta}", "-", count


def run_research_cases():
    check("18th birthday included", lambda: expected_delta_case(
        "exact18", [("2018-01-01", "860975", "Metformin")],
        [("2018-01-02", "4548-4", "HbA1c", "6.0", "%")], birth="2000-01-01"))
    check("17y364d excluded", lambda: expected_delta_case(
        "under18", [("2017-12-31", "860975", "Metformin")],
        [("2018-01-02", "4548-4", "HbA1c", "6.0", "%")], birth="2000-01-01", expected_delta=0))
    check("Feb 29 age boundary", lambda: expected_delta_case(
        "leap", [("2026-02-28", "860975", "Metformin")],
        [("2026-03-01", "4548-4", "HbA1c", "6.0", "%")], birth="2008-02-29"))
    check("earliest metformin at 17 wins over later age-19 row", lambda: expected_delta_case(
        "earliest17", [("2017-12-31", "860975", "Metformin"),
                       ("2019-01-02", "860975", "Metformin")],
        [("2019-01-03", "4548-4", "HbA1c", "6.0", "%")], birth="2000-01-01", expected_delta=0))
    check("combination pill containing metformin", lambda: expected_delta_case(
        "combo", [("2018-01-01", "999999", "Sitagliptin 50 MG / Metformin 1000 MG")],
        [("2018-01-02", "4548-4", "HbA1c", "6.0", "%")]))
    check("HbA1c exactly 5.7 excluded", lambda: expected_delta_case(
        "boundary57", [("2018-01-01", "860975", "Metformin")],
        [("2018-01-02", "4548-4", "HbA1c", "5.7", "%")], expected_delta=0))
    check("later timestamp on same calendar date excluded", lambda: expected_delta_case(
        "same-day", [("2018-01-01T10:00:00Z", "860975", "Metformin")],
        [("2018-01-01T23:59:00Z", "4548-4", "HbA1c", "9.0", "%")], expected_delta=0))
    check("calendar-date timezone trap", lambda: expected_delta_case(
        "timezone", [("2010-05-01T23:30:00Z", "860975", "Metformin")],
        [("2010-05-02T00:10:00Z", "4548-4", "HbA1c", "6.0", "%")], birth="1990-01-01"))
    check("38 mmol/mol converts below threshold", lambda: expected_delta_case(
        "mmol38", [("2018-01-01", "860975", "Metformin")],
        [("2018-01-02", "4548-4", "HbA1c", "38", "mmol/mol")], expected_delta=0))
    check("39 mmol/mol converts above threshold", lambda: expected_delta_case(
        "mmol39", [("2018-01-01", "860975", "Metformin")],
        [("2018-01-02", "4548-4", "HbA1c", "39", "mmol/mol")]))
    check("prediabetes only is not type 2 diabetes", lambda: expected_delta_case(
        "prediabetes", [("2018-01-01", "860975", "Metformin")],
        [("2018-01-02", "4548-4", "HbA1c", "6.0", "%")], diabetes=False, expected_delta=0))

    def nonpercent():
        f, report, db = make_run("research-wrong-unit", lambda x: add_person_case(
            x, "wrong-unit", "1990-01-01", meds=[("2018-01-01", "860975", "Metformin")],
            labs=[("2018-01-02", "4548-4", "HbA1c", "6.5", "mg/dL")]))
        r, s = audit(db)
        count = saved_count(report)
        return "UNSUPPORTED_HBA1C_UNIT" in r and count == 20, f"answer={count}; reject={r}", "UNSUPPORTED_HBA1C_UNIT", count
    check("HbA1c non-% unit rejected", nonpercent)


def run_ingestion_cases():
    _, report, db = make_run("ingest-bom", bom=True)
    check("UTF-8 BOM patient header", lambda: (saved_count(report) == 20,
          f"answer={saved_count(report)}", "-", saved_count(report)))

    def malformed():
        f = Fixture(ROOT / "ingest-malformed" / "data")
        f.write({"observations": ['2012-01-01,control-00,enc-1,4548-4,"unclosed,7.0,%']})
        rep, dbp = RUN(f.path, ROOT / "ingest-malformed" / "out")
        r, s = audit(Path(dbp))
        nrej = r.get("MALFORMED_LINE", 0)
        return nrej >= 1 and s.get("MALFORMED_LINE", 0) >= 1, f"reject_rows={nrej}; summary={s.get('MALFORMED_LINE', 0)}", "MALFORMED_LINE", nrej
    check("unclosed quote is quarantined", malformed)

    def conflict():
        def mut(f):
            f.patient("same-id", "1980-01-01", first="A")
            f.patient("same-id", "1980-01-01", first="B")
        _, rep, dbp = make_run("ingest-conflict", mut)
        r, _ = audit(dbp)
        n = r.get("CONFLICTING_DUPLICATE_ID", 0)
        return n == 2, f"conflict_rows={n}", "CONFLICTING_DUPLICATE_ID", n
    check("conflicting duplicate patient IDs reject every copy", conflict)

    def whitespace():
        def mut(f):
            f.patient(" ws ", " 2000-01-01 ")
            f.condition("ws", "2000-01-01", " 44054006 ", "Diabetes")
            f.med("ws", " 2018-01-01 ", " 860975 ", "Metformin")
            f.obs("ws", " 2018-01-02 ", " 4548-4 ", "HbA1c", "6.0", "%")
        _, rep, dbp = make_run("ingest-whitespace", mut)
        count = saved_count(rep)
        return count == 21, f"answer={count}", "-", count
    check("whitespace-padded IDs, codes and dates normalize", whitespace)

    def trailing():
        _, rep, dbp = make_run("ingest-trailing", lambda f: add_person_case(
            f, "trail", "1990-01-01", meds=[("2018-01-01garbage", "860975", "Metformin")],
            labs=[("2018-01-02", "4548-4", "HbA1c", "7", "%")]))
        r, _ = audit(dbp)
        n = r.get("INVALID_START", 0)
        return n >= 1 and saved_count(rep) == 20, f"answer={saved_count(rep)}; invalid_start={n}", "INVALID_START", n
    check("trailing date garbage rejected", trailing)

    def bogus_offset():
        _, rep, dbp = make_run("ingest-offset", lambda f: add_person_case(
            f, "offset", "1990-01-01", meds=[("2018-01-01T10:00:00+99:99", "860975", "Metformin")],
            labs=[("2018-01-02", "4548-4", "HbA1c", "7", "%")]))
        r, _ = audit(dbp)
        n = r.get("INVALID_START", 0)
        return n >= 1, f"bogus offset accepted; answer={saved_count(rep)}; invalid_start={n}", "INVALID_START", n
    check("bogus timezone offset rejected", bogus_offset)

    def impossible_timestamp():
        _, rep, dbp = make_run("ingest-badtime", lambda f: add_person_case(
            f, "badtime", "1990-01-01", meds=[("2025-01-15T99:99:99Z", "860975", "Metformin")],
            labs=[("2018-01-02", "4548-4", "HbA1c", "7", "%")]))
        r, _ = audit(dbp)
        n = r.get("INVALID_START", 0)
        return n >= 1, f"invalid_start={n}", "INVALID_START", n
    check("impossible timestamp rejected", impossible_timestamp)

    def order_dates():
        def mut(f):
            f.patient("bad-life", "2000-01-01", "1990-01-01")
            f.condition("control-00", "2010-01-01", stop="2009-01-01")
        _, rep, dbp = make_run("ingest-order", mut)
        r, summary = audit(dbp)
        age = query_db(dbp, "SELECT age_years FROM patients WHERE patient_id IN (SELECT patient_id FROM patients WHERE age_years < 0) LIMIT 1")
        n_death = summary.get("DEATH_BEFORE_BIRTH", 0)
        n_stop = summary.get("STOP_BEFORE_START", 0)
        ok = n_death == 1 and n_stop >= 1 and not age
        return ok, f"summary death-before-birth={n_death}; stop-before-start={n_stop}; negative_age_rows={len(age)} (invalid death still exported as negative age)", "DEATH_BEFORE_BIRTH/STOP_BEFORE_START", n_death + n_stop
    check("death-before-birth and stop-before-start are flagged", order_dates)

    def globulin():
        def mut(f):
            for i, val in enumerate(("2.6", "10", "28", "NaN")):
                f.obs(f"control-{i:02d}", "2012-01-01", "10834-0", "Globulin", val, "g/L")
        _, rep, dbp = make_run("ingest-globulin", mut)
        got = query_db(dbp, "SELECT value, unit FROM observations WHERE code='10834-0' ORDER BY value NULLS LAST")
        r, s = audit(dbp)
        detail = f"converted={got}; nonnumeric_audit={s.get('NON_NUMERIC_VALUE_NOT_EXPORTED', 0)}"
        # NaN must be logged when it becomes NULL; this checks the audit, not only output.
        return s.get("NON_NUMERIC_VALUE_NOT_EXPORTED", 0) >= 1, detail, "NON_NUMERIC_VALUE_NOT_EXPORTED", s.get("NON_NUMERIC_VALUE_NOT_EXPORTED", 0)
    check("globulin g/L values and NaN audit", globulin)

    def blank_non_hba1c_unit():
        def mut(f):
            f.obs("control-00", "2012-01-01", "9999-1", "Test", "3.2", "")
            f.obs("control-01", "2012-01-01", "9999-1", "Test", "4.1", "NULL")
        _, rep, dbp = make_run("ingest-blank-unit", mut)
        rows = query_db(dbp, "SELECT value, unit FROM observations WHERE code='9999-1'")
        return len(rows) == 0, f"blank/NULL-unit numeric rows exported={rows}", "MIXED_UNIT/UNSUPPORTED_UNIT", len(rows)
    check("numeric lab with blank unit is not silently exported", blank_non_hba1c_unit)

    def nonfinite():
        _, rep, dbp = make_run("ingest-nonfinite", lambda f: [
            f.obs("control-00", "2012-01-01", "9999-2", "Test", "NaN", "u"),
            f.obs("control-01", "2012-01-01", "9999-2", "Test", "Infinity", "u"),
            f.obs("control-02", "2012-01-01", "9999-2", "Test", "abc", "u")])
        rows = query_db(dbp, "SELECT value FROM observations WHERE code='9999-2'")
        _, s = audit(dbp)
        count = s.get("NON_NUMERIC_VALUE_NOT_EXPORTED", 0)
        return count == 3, f"exported_values={rows}; logged_rows={count}", "NON_NUMERIC_VALUE_NOT_EXPORTED", count
    check("NaN, Infinity and nonnumeric labs all logged", nonfinite)

    def exact_duplicate():
        f = Fixture(ROOT / "ingest-duplicate" / "data")
        f.rows["observations"].append(f.rows["observations"][0].copy())
        f.write()
        _, dbp = RUN(f.path, ROOT / "ingest-duplicate" / "out")
        r, s = audit(Path(dbp))
        exported = query_db(Path(dbp), "SELECT count(*) FROM observations WHERE patient_id LIKE 'P_%' AND code='4548-4'")[0][0]
        return r.get("EXACT_DUPLICATE", 0) == 1 and s.get("EXACT_DUPLICATE", 0) == 1, f"reject={r.get('EXACT_DUPLICATE', 0)}; summary={s.get('EXACT_DUPLICATE', 0)}; hba_rows={exported}", "EXACT_DUPLICATE", r.get("EXACT_DUPLICATE", 0)
    check("exact duplicate removed and counted once", exact_duplicate)

    def duplicate_summary_rule():
        def mut(f):
            f.obs("control-00", "2012-01-01", "10834-0", "Globulin", "2.6", "g/L")
            f.obs("control-01", "2012-01-01", "10834-0", "Globulin", "28", "g/L")
        _, _, dbp = make_run("ingest-duplicate-rule", mut)
        rows = query_db(dbp, "SELECT rows_affected, note FROM audit_summary WHERE rule_code='UNIT_STANDARDIZED_10834-0'")
        total = sum(r[0] for r in rows)
        return len(rows) == 2 and total == 2, f"same rule_code rows={rows}; summed={total}", "UNIT_STANDARDIZED_10834-0", total
    check("audit summary preserves counts for repeated rule codes", duplicate_summary_rule)


def run_privacy_cases():
    def canary_setup(name, patient_headers=PAT, patient_row=None, output_text="", column="description", malformed=()):
        path = ROOT / name
        path.mkdir()
        with (path / "patients.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(patient_headers)
            if patient_row: w.writerow(patient_row)
            for raw in malformed: f.write(raw + "\n")
        db = path / "tiny.duckdb"
        with DUCKDB.connect(str(db)) as con:
            con.execute("CREATE TABLE conditions(patient_id VARCHAR, description VARCHAR)")
            con.execute("INSERT INTO conditions VALUES (?, ?)", ["P_SYNTHETIC", output_text])
        return SCAN(path, db, [json.dumps({"report": output_text})])

    def alpha_leak():
        headers = PAT + ["MAIDEN"]
        row = ["raw-a", "1970-01-01", "", "900-00-0001", "DUMMY", "PASS", "Alice", "Normal", "1 St", "M", "white", "n/a", "F", "Maiden"]
        result = canary_setup("canary-alpha", headers, row, "Alice Normal Maiden in synthetic note")
        return result["leaks"] > 0, f"canary={result}; output contains alphabetic FIRST/LAST/MAIDEN names", "PII_CANARY", result["leaks"]
    check("alphabetic first/last/maiden name in text is detected", alpha_leak)

    def audit_leaks():
        path = ROOT / "canary-audit"
        path.mkdir()
        with (path / "patients.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(PAT)
            w.writerow(["raw-audit", "1970-01-01", "", "900-00-0011", "D", "P", "Alice", "Audit", "1 St", "M", "white", "n/a", "F"])
        db = path / "tiny.duckdb"
        with DUCKDB.connect(str(db)) as con:
            con.execute("CREATE TABLE audit_rejections(table_name VARCHAR, row_num BIGINT, rule_code VARCHAR, reason VARCHAR)")
            con.execute("INSERT INTO audit_rejections VALUES ('patients',1,'BAD','Alice')")
            con.execute("CREATE TABLE audit_summary(rule_code VARCHAR, note VARCHAR)")
            con.execute("INSERT INTO audit_summary VALUES ('BAD','Alice')")
        result = SCAN(path, db, ['{"FIRST":"Alice"}'])
        return result["leaks"] >= 3, f"canary={result}; FIRST leaked in report.json/audit_rejections/audit_summary", "PII_CANARY", result["leaks"]
    check("canary detects alphabetic PII in report and audit tables", audit_leaks)

    def missing_columns():
        headers = PAT + ["BIRTHPLACE", "CITY", "COUNTY", "ZIP", "LAT", "LON"]
        row = ["raw-b", "1970-01-01", "", "900-00-0002", "DUMMY", "PASS", "Bob", "Blood", "1 St", "M", "white", "n/a", "F", "X", "Springfield", "X County", "98765", "12.1", "-22.1"]
        result = canary_setup("canary-missing-fields", headers, row, "ZIP 98765")
        return result["leaks"] > 0, f"canary={result}; ZIP/BIRTHPLACE/CITY/COUNTY/LAT/LON are not source fields", "PII_CANARY", result["leaks"]
    check("canary includes extra PII columns", missing_columns)

    def malformed_patient_row():
        headers = PAT
        row = ["raw-good", "1970-01-01", "", "900-00-0003", "DUMMY", "PASS", "Carol", "Okay", "1 St", "M", "white", "n/a", "F"]
        # Malformed row has one extra field and a distinctive ID; a fail-open
        # parser can silently omit it while the output contains that token.
        result = canary_setup("canary-malformed", headers, row, "hiddenid987", malformed=['hiddenid987,1970-01-01,,x,x,x,Hidden,Person,1 St,M,white,n/a,F,unexpected-extra'])
        return result["leaks"] > 0, f"canary={result}; malformed patient row was ignored instead of reported", "PII_CANARY_INPUT_PARSE", result["leaks"]
    check("canary fails closed on malformed patient rows", malformed_patient_row)

    def numeric_and_concat():
        headers = PAT
        row = ["raw-c", "1970-01-01", "", "123-45-6789", "DUMMY", "PASS", "Dave", "Smith123", "1 St", "M", "white", "n/a", "F"]
        a = canary_setup("canary-numeric", headers, row, "123-45-6789")
        b = canary_setup("canary-concat", headers, row, "Smith123")
        return a["leaks"] > 0 and b["leaks"] > 0, f"numeric={a}; concatenated={b}", "PII_CANARY", a["leaks"] + b["leaks"]
    check("numeric identifiers and concatenated tokens detected", numeric_and_concat)

    def common_words():
        headers = PAT
        row = ["raw-d", "1970-01-01", "", "900-00-0004", "DUMMY", "PASS", "Normal", "Blood", "1 St", "M", "white", "n/a", "F"]
        result = canary_setup("canary-common", headers, row, "Blood normal test")
        return result["leaks"] == 0, f"canary={result}; ordinary medical vocabulary should not crash or false-positive", "PII_CANARY_FALSE_POSITIVE", result["leaks"]
    check("common surnames Normal/Blood do not crash or false-positive", common_words)

    def no_zero_shifts():
        from src.privacy import shift_days
        shifts = [shift_days("redteam-fixed", f"pid-{i}") for i in range(2000)]
        return all(-365 <= n <= 365 and n != 0 for n in shifts), f"zero_count={sum(n == 0 for n in shifts)}; min={min(shifts)}; max={max(shifts)}", "DATE_SHIFT", sum(n == 0 for n in shifts)
    check("date shift never equals zero", no_zero_shifts)

    def age_cap():
        _, report, db = make_run("privacy-age90", lambda f: f.patient("long-life", "1900-01-01", "1995-01-01"))
        rec = query_db(db, "SELECT age_years, date_sub('year', birthdate, deathdate) FROM patients WHERE age_years >= 90")
        ok = any(age == 90 and life >= 95 for age, life in rec)
        return ok, f"age_years/lifespan={rec}; implementation caps age_years at 90", "AGE_CAP", len(rec)
    check("date shift preserves lifespan over 90", age_cap)

    def salt_stability():
        f = Fixture(ROOT / "privacy-salt" / "data")
        f.write()
        keep = os.environ.get("CLINICAL_SALT")
        try:
            os.environ["CLINICAL_SALT"] = "stable-synthetic-secret"
            _, db1 = RUN(f.path, ROOT / "privacy-salt" / "out1")
            _, db2 = RUN(f.path, ROOT / "privacy-salt" / "out2")
            ids1 = query_db(Path(db1), "SELECT patient_id FROM patients ORDER BY 1")
            ids2 = query_db(Path(db2), "SELECT patient_id FROM patients ORDER BY 1")
            stable_salt = ids1 == ids2
            os.environ.pop("CLINICAL_SALT", None)
            _, db3 = RUN(f.path, ROOT / "privacy-salt" / "out3")
            _, db4 = RUN(f.path, ROOT / "privacy-salt" / "out4")
            ids3 = query_db(Path(db3), "SELECT patient_id FROM patients ORDER BY 1")
            ids4 = query_db(Path(db4), "SELECT patient_id FROM patients ORDER BY 1")
            random_without = ids3 != ids4
        finally:
            if keep is None: os.environ.pop("CLINICAL_SALT", None)
            else: os.environ["CLINICAL_SALT"] = keep
        return stable_salt and random_without, f"same salt stable={stable_salt}; absent salt changes IDs={random_without} (README documents this)", "PSEUDONYM_STABILITY", f"{stable_salt}/{random_without}"
    check("pseudonym stability with and without CLINICAL_SALT", salt_stability)

    def complementary_and_difference():
        def mut(f):
            # Give 20 people a shared condition; only 19 have the extra lab.
            for i in range(20):
                f.condition(f"control-{i:02d}", "2000-01-01", "COMMON", "Common")
                if i < 19:
                    f.obs(f"control-{i:02d}", "2012-01-01", "EXTRA", "Extra", "1", "u")
        _, _, db = make_run("privacy-differencing", mut)
        with DUCKDB.connect(str(db), read_only=True) as con:
            a = COUNT_PATIENTS(con, condition_code="COMMON")
            b = COUNT_PATIENTS(con, condition_code="COMMON", lab_code="EXTRA")
        ca, cb = a.get("count"), b.get("count")
        return ca == 20 and cb == 19, f"query A={a}; query B={b}; difference={None if ca is None or cb is None else ca-cb}", "DIFFERENCING", f"{ca}/{cb}"
    check("complementary suppression and 2-query differencing", complementary_and_difference)


def run_api_cases():
    if TESTCLIENT is None:
        RESULTS.append(Result("FastAPI route attacks", "SKIP", "httpx is missing; install with `python -m pip install httpx` then rerun", "HTTP", "-"))
        return
    _, _, db = make_run("api-base")
    client = TESTCLIENT(__import__("src.query_api", fromlist=["create_app"]).create_app(db))
    def request(name, params, expected_status):
        resp = client.get("/query/count", params=params)
        ok = resp.status_code == expected_status
        return ok, f"status={resp.status_code}; body={resp.text[:180]}", "HTTP_VALIDATION", resp.status_code
    for label, params, status in [
        ("SQL injection", {"condition_code": "44054006' OR 1=1 --"}, 200),
        ("unknown parameter", {"condition_cod": "44054006"}, 400),
        ("repeated query parameter", "condition_code=44054006&condition_code=999", 400),
        ("whitespace condition", {"condition_code": "   "}, 400),
        ("whitespace medication", {"medication": "   "}, 400),
        ("NaN lab min", {"lab_code": "4548-4", "lab_min": "NaN"}, 400),
        ("infinite lab min", {"lab_code": "4548-4", "lab_min": "inf"}, 400),
        ("lab minimum above maximum", {"lab_code": "4548-4", "lab_min": 9, "lab_max": 6}, 400),
        ("minimum age above maximum", {"min_age": 80, "max_age": 20}, 400),
        ("lab min without lab code", {"lab_min": 5}, 400),
        ("trimmed condition and lab codes", {"condition_code": " 44054006 ", "lab_code": " 4548-4 "}, 200),
        ("generic medication accepted", {"medication": "metformin"}, 200),
        ("raw medication name is not confused with generic", {"medication": "Metformin 500 MG"}, 200),
    ]:
        if isinstance(params, str):
            url = "/query/count?" + params
            check("API " + label, lambda url=url, status=status: (
                (resp := client.get(url)).status_code == status,
                f"status={resp.status_code}; body={resp.text[:180]}", "HTTP_VALIDATION", resp.status_code))
        else:
            check("API " + label, lambda params=params, status=status: request(label, params, status))


def run_checker_cases():
    f, report, db = make_run("checker-clean")
    def invoke(folder):
        p = subprocess.run([sys.executable, str(CODE_ROOT / "check.py"), str(folder)], cwd=CODE_ROOT,
                           capture_output=True, text=True, timeout=30)
        return p.returncode, p.stdout, p.stderr
    code, stdout, stderr = invoke(f.path)
    got = re.search(r"Independent research answer:\s*(\d+)", stdout)
    check("check.py clean synthetic answer", lambda: (code == 0 and got and int(got.group(1)) == 20,
          f"return={code}; stdout={stdout.strip()}; stderr={stderr.strip()}", "-", got.group(1) if got else "-") )

    def dirty_case(name, mutate, should_match=False):
        fx = Fixture(ROOT / name / "data")
        mutate(fx)
        fx.write()
        try:
            rep, dbp = RUN(fx.path, ROOT / name / "out")
            pipe_count = saved_count(rep)
        except BaseException as exc:
            pipe_count = f"PIPELINE_ERROR:{type(exc).__name__}:{exc}"
        c, out, err = invoke(fx.path)
        parsed = re.search(r"Independent research answer:\s*(\d+)", out)
        verifier = int(parsed.group(1)) if parsed else f"CRASH:{err.strip() or out.strip()}"
        pipeline_count = pipe_count.get("count") if isinstance(pipe_count, dict) and not pipe_count.get("suppressed") else pipe_count
        ok = c == 0 and verifier == 20 if not should_match else c == 0 and verifier == pipeline_count
        return ok, f"pipeline={pipe_count}; check_return={c}; check={verifier}; stderr={err.strip()}", "CHECKER", verifier

    def ws(fx):
        # Pad an existing patient's ID and related condition/lab codes. The
        # pipeline trims them; check.py does not.
        for row in fx.rows["patients"]:
            if row[0] == "control-00": row[0] = " control-00 "
        for row in fx.rows["conditions"]:
            if row[2] == "control-00": row[4] = " 44054006 "
        for row in fx.rows["observations"]:
            if row[1] == "control-00" and row[3] == "4548-4": row[3] = " 4548-4 "
    check("check.py whitespace IDs/codes agrees with run.py", lambda: dirty_case("check-whitespace", ws, True))

    def whitespace_date(fx):
        add_person_case(fx, "dirty-space-date", "1990-01-01", meds=[(" 2018-01-01 ", "860975", "Metformin")],
                        labs=[("2018-01-02", "4548-4", "HbA1c", "6.5", "%")])
    check("check.py trims whitespace-padded dates", lambda: dirty_case("check-whitespace-date", whitespace_date, True))

    def invalid_date(fx):
        add_person_case(fx, "dirty-date", "1990-01-01", meds=[("2018-01-01", "860975", "Metformin")],
                        labs=[("2025-02-30", "4548-4", "HbA1c", "6.5", "%")])
    check("check.py invalid date is handled", lambda: dirty_case("check-invalid-date", invalid_date))

    def nonnumeric(fx):
        add_person_case(fx, "dirty-value", "1990-01-01", meds=[("2018-01-01", "860975", "Metformin")],
                        labs=[("2018-01-02", "4548-4", "HbA1c", "abc", "%")])
    check("check.py nonnumeric HbA1c is handled", lambda: dirty_case("check-nonnumeric", nonnumeric))

    def unit(fx):
        add_person_case(fx, "dirty-unit", "1990-01-01", meds=[("2018-01-01", "860975", "Metformin")],
                        labs=[("2018-01-02", "4548-4", "HbA1c", "38", "mmol/mol")])
    check("check.py converts 38 mmol/mol like run.py", lambda: dirty_case("check-unit", unit, True))

    def wrong_unit(fx):
        add_person_case(fx, "dirty-wrong-unit", "1990-01-01", meds=[("2018-01-01", "860975", "Metformin")],
                        labs=[("2018-01-02", "4548-4", "HbA1c", "6.5", "mg/dL")])
    check("check.py ignores unsupported HbA1c units like run.py", lambda: dirty_case("check-wrong-unit", wrong_unit, True))

    def duplicate(fx):
        fx.rows["observations"].append(fx.rows["observations"][0].copy())
    check("check.py duplicate row agrees with run.py", lambda: dirty_case("check-duplicate", duplicate, True))

    def missing(fx):
        fx.headers["observations"].remove("UNITS")
    check("check.py missing column fails clearly", lambda: dirty_case("check-missing-column", missing))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    global ROOT, RUN, DUCKDB, SCAN, COUNT_PATIENTS, TESTCLIENT, CODE_ROOT
    ROOT = args.repo.resolve()
    if not (ROOT / "run.py").is_file():
        raise SystemExit(f"Repo not found at {ROOT}; pass --repo <project-folder>")
    sys.path.insert(0, str(ROOT))
    CODE_ROOT = ROOT
    import duckdb as _duckdb
    from run import run as _run
    from src.canary import scan as _scan
    from src.query_api import count_patients as _count
    DUCKDB, RUN, SCAN, COUNT_PATIENTS = _duckdb, _run, _scan, _count
    try:
        from fastapi.testclient import TestClient as _client
        import httpx  # noqa: F401
        TESTCLIENT = _client
    except Exception:
        TESTCLIENT = None
    old_salt = os.environ.get("CLINICAL_SALT")
    os.environ["CLINICAL_SALT"] = "redteam-fixed-key-for-synthetic-only"
    try:
        global_temp = tempfile.TemporaryDirectory(prefix="dumroo-redteam-")
        globals()["ROOT"] = Path(global_temp.name) / "repo"
        ROOT.mkdir(parents=True)
        # Keep code imports and subprocesses pointed at the actual repo while all
        # generated inputs/outputs remain in this temporary tree.
        code_root = args.repo.resolve()
        CODE_ROOT = code_root
        # Helpers use ROOT for fixtures and code_root for check.py.
        run_research_cases()
        run_ingestion_cases()
        run_privacy_cases()
        run_api_cases()
        run_checker_cases()
    finally:
        if old_salt is None:
            os.environ.pop("CLINICAL_SALT", None)
        else:
            os.environ["CLINICAL_SALT"] = old_salt
    width = max(len(r.name) for r in RESULTS) if RESULTS else 10
    print(f"{'STATUS':<6}  {'ATTACK':<{width}}  {'RULE':<30}  {'COUNT':<12}  DETAIL")
    print("-" * (width + 90))
    for r in RESULTS:
        print(f"{r.status:<6}  {r.name:<{width}}  {r.rule:<30}  {r.count:<12}  {r.detail}")
    print(f"\nTotals: PASS={sum(r.status == 'PASS' for r in RESULTS)} "
          f"FAIL={sum(r.status == 'FAIL' for r in RESULTS)} "
          f"SKIP={sum(r.status == 'SKIP' for r in RESULTS)}")
    if any(r.status == "FAIL" for r in RESULTS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
