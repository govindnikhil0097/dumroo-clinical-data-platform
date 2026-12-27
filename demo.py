"""Bad input demo on made-up patients: python demo.py"""
import tempfile
from pathlib import Path

import duckdb

from run import run
from src.query_api import count_patients

HEAD = {
    "patients": "Id,BIRTHDATE,DEATHDATE,SSN,DRIVERS,PASSPORT,FIRST,LAST,ADDRESS,MARITAL,RACE,ETHNICITY,GENDER",
    "conditions": "START,STOP,PATIENT,CODE,DESCRIPTION",
    "medications": "START,STOP,PATIENT,CODE,DESCRIPTION,REASONCODE",
    "observations": "DATE,PATIENT,CODE,DESCRIPTION,VALUE,UNITS",
}
BAD = [  # (title, observations row)
    ("HbA1c in the wrong unit (mg/dL)", "2012-01-01,demo-30,4548-4,HbA1c,110,mg/dL"),
    ("Impossible date (30 February)", "2025-02-30,demo-31,4548-4,HbA1c,7.0,%"),
    ("Record for an unknown patient", "2012-01-01,nobody,4548-4,HbA1c,7.0,%"),
    ("Text where a number belongs", "2012-01-01,demo-32,4548-4,HbA1c,abc,%"),
    ("Impossible value (48 %)", "2012-01-01,demo-33,4548-4,HbA1c,48,%"),
]


def make(folder, bad_rows):
    data = {name: [head] for name, head in HEAD.items()}
    for i in range(40):
        p = f"demo-{i}"
        data["patients"].append(f"{p},1970-02-03,,999-00-{i:04d},S999{i},X999{i},Zed{i},Quux{i},{i} Fake Street,M,white,nonhispanic,F")
        if i < 20:
            data["conditions"].append(f"2000-01-01,,{p},44054006,Diabetes")
            data["medications"].append(f"2010-05-01T10:00:00Z,,{p},860975,Metformin 500 MG,")
            data["observations"].append(f"2011-01-01T10:00:00Z,{p},4548-4,HbA1c,6.5,%")
    data["conditions"].append("2001-01-01,,demo-39,999,Rare condition")
    data["observations"] += bad_rows
    for name, lines in data.items():
        (folder / f"{name}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def pipeline(tmp, name, bad_rows):
    folder = tmp / name
    folder.mkdir()
    make(folder, bad_rows)
    return run(folder, folder / "out")


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    clean, _ = pipeline(tmp, "clean", [])
    print("Clean data, research answer:", clean["research_answer"]["count"])

    for number, (title, row) in enumerate(BAD, 1):
        report, db = pipeline(tmp, f"bad{number}", [row])
        with duckdb.connect(str(db), read_only=True) as con:
            rule = con.execute("SELECT rule_code FROM audit_rejections").fetchone()[0]
        print(f"\n{number}. {title}\n   Input : {row}\n   Result: rejected as {rule}")
        print("   Research answer:", report["research_answer"]["count"])

    _, db = pipeline(tmp, "queries", [])
    with duckdb.connect(str(db), read_only=True) as con:
        for title, code in [("Query that singles out one patient", "999"),
                            ("Normal query for comparison", "44054006")]:
            print(f"\n{title} (condition {code})\n   Result:", count_patients(con, condition_code=code))
