"""Made-up data with deliberate bad rows. Run: python tests/test_pipeline.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import run  # noqa: E402
from src.query_api import count_patients  # noqa: E402
import duckdb  # noqa: E402

PAT = "Id,BIRTHDATE,DEATHDATE,SSN,DRIVERS,PASSPORT,FIRST,LAST,ADDRESS,MARITAL,RACE,ETHNICITY,GENDER"
CON = "START,STOP,PATIENT,ENCOUNTER,CODE,DESCRIPTION"
MED = "START,STOP,PATIENT,ENCOUNTER,CODE,DESCRIPTION,REASONCODE"
OBS = "DATE,PATIENT,ENCOUNTER,CODE,DESCRIPTION,VALUE,UNITS,TYPE"


def make(folder):
    p, c, m, o = [PAT], [CON], [MED], [OBS]
    for i in range(40):
        pid = f"raw-id-{i}"
        p.append(f"{pid},1970-02-03,,999-00-{i:04d},S999{i},X999{i},Zed{i},Quux{i},{i} Fake Street,M,white,nonhispanic,F")
        if i < 25:
            c.append(f"2000-01-01,,{pid},e,44054006,Diabetes")
            m.append(f"2010-05-01T23:30:00Z,,{pid},e,860975,24 HR Metformin hydrochloride 500 MG,")
        if i < 20:  # 20 patients qualify (some via mmol/mol)
            val, unit = ("48", "mmol/mol") if i < 5 else ("6.5", "%")
            o.append(f"2010-05-02T00:10:00Z,{pid},e,4548-4,HbA1c,{val},{unit},numeric")
        elif i < 25:  # same day does not count
            o.append(f"2010-05-01T23:59:00Z,{pid},e,4548-4,HbA1c,9.0,%,numeric")
    bad = [("raw-id-30", "2012-01-01", "110", "mg/dL"), ("raw-id-31", "2025-02-30", "7", "%"),
           ("nobody", "2012-01-01", "7", "%"), ("raw-id-32", "2012-01-01", "abc", "%"),
           ("raw-id-33", "2012-01-01", "48", "%")]
    o += [f"{d},{pid},e,4548-4,HbA1c,{v},{u},numeric" for pid, d, v, u in bad]
    o += [f"2012-01-01,raw-id-{i},e,10834-0,Globulin,{v},{u},numeric"
          for i, v, u in [(34, "2.6", "g/L"), (35, "27", "g/L"), (36, "2.5", "g/dL")]]
    o.append(o[1])  # exact duplicate
    for name, lines in [("patients", p), ("conditions", c), ("medications", m), ("observations", o)]:
        (folder / f"{name}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    make(tmp)
    report, db = run(tmp, tmp / "out")
    print(json.dumps(report, indent=2))
    assert report["research_answer"] == {"suppressed": False, "count": 20}
    assert report["canary"]["leaks"] == 0
    rules = {a["rule"] for a in report["audit"]}
    for rule in ["UNSUPPORTED_HBA1C_UNIT", "INVALID_DATE", "UNKNOWN_PATIENT", "NON_NUMERIC_HBA1C",
                 "IMPLAUSIBLE_HBA1C", "EXACT_DUPLICATE", "HBA1C_MMOL_MOL_CONVERTED"]:
        assert rule in rules, rule
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT count(*), min(value), max(unit) FROM observations WHERE code='10834-0'").fetchone() == (3, 2.5, "g/dl")
        assert count_patients(con, medication="metformin")["count"] == 25
        assert count_patients(con, lab_code="4548-4", lab_min=8)["suppressed"]
        assert count_patients(con, condition_code="nope")["suppressed"]
    from fastapi.testclient import TestClient
    from src.canary import scan
    from src.privacy import shift_days
    from src.query_api import create_app
    client = TestClient(create_app(db))
    for url, status in [("/health", 200), ("/summary", 200), ("/research-question", 200),
                        ("/query/count?medication=metformin", 200), ("/query/count?typo=1", 400),
                        ("/query/count?medication=%20", 400), ("/query/count?min_age=9&max_age=1", 400)]:
        assert client.get(url).status_code == status, url
    assert all(shift_days("salt", str(i)) != 0 for i in range(5000))
    assert scan(tmp, db, ['{"x": "Zed7"}'])["leaks"] == 1  # canary must catch a planted name
    from src.canary import tokens_of
    assert "smith" in tokens_of("smith123")

    # Boundaries: day before / on 18th birthday, leap-day birth, exactly 5.7, prediabetes only
    edge = tmp / "edge"
    edge.mkdir()
    cases = [("1992-05-02", "44054006", "6"), ("1992-05-01", "44054006", "6"),
             ("1992-02-29", "44054006", "6"), ("1970-01-01", "44054006", "5.7"),
             ("1970-01-01", "15777000", "6")]
    files = {"patients": [PAT], "conditions": [CON], "medications": [MED], "observations": [OBS]}
    for group, (dob, code, value) in enumerate(cases):
        for i in range(10 + group):  # group sizes 10..14 show which groups were counted
            p = f"edge-{group}-{i}"
            files["patients"].append(f"{p},{dob},,1,2,3,Ab{group}x{i},Cd{group}x{i},{group} {i} Road,M,white,nonhispanic,F")
            files["conditions"].append(f"2000-01-01,,{p},e,{code},x")
            files["medications"].append(f"2010-05-01,,{p},e,860975,Metformin,")
            files["observations"].append(f"2011-01-01,{p},e,4548-4,HbA1c,{value},%,numeric")
    for name, lines in files.items():
        (edge / f"{name}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert run(edge, edge / "out")[0]["research_answer"]["count"] == 11 + 12

    # Broken lines, BOM and Windows line endings must not crash the loader
    broken = tmp / "broken"
    broken.mkdir()
    make(broken)
    obs = broken / "observations.csv"
    text = obs.read_text(encoding="utf-8") + 'too,few\n2012-01-01,raw-id-1,e,c,"open quote,1,%,numeric\n'
    obs.write_text(text, encoding="utf-8-sig", newline="\r\n")
    result = run(broken, broken / "out")[0]
    assert result["research_answer"]["count"] == 20
    assert "MALFORMED_LINE" in {a["rule"] for a in result["audit"]}
    print("ALL TESTS PASSED")
