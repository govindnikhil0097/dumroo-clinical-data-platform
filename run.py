"""python run.py --data-dir <folder> [--out-dir out] [--serve]"""
import argparse
import json
import os
from pathlib import Path

import duckdb

from src.canary import scan
from src.ingest import ingest
from src.normalize import normalize
from src.privacy import export, get_salt
from src.query_api import create_app, guard, research_count, research_funnel


def run(data_dir, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    db_path, report_path = out / "clinical.duckdb", out / "report.json"
    for old in (db_path, report_path, out / "clinical.duckdb.wal"):
        old.unlink(missing_ok=True)

    with duckdb.connect() as con:  # in memory: raw data is never persisted
        ingest(con, data_dir)
        normalize(con)
        export(con, db_path, get_salt())
        before = research_count(con, "n_")
        con.execute("USE safe")
        after = research_count(con)
        if before != after:
            db_path.unlink(missing_ok=True)
            raise SystemExit("Date shifting changed the research answer; output removed")
        total = con.execute("SELECT count(*) FROM patients").fetchone()[0]
        funnel = research_funnel(con, total)
        audit = con.execute("""SELECT rule_code, table_name, action, rows_affected, note FROM audit_summary
            ORDER BY table_name, rule_code""").fetchall()
        rows = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in ("patients", "conditions", "medications", "observations")}

    report = {"research_answer": guard(after, total), "same_after_date_shift": True, "funnel": funnel,
              "clean_rows": rows,
              "salt": "from CLINICAL_SALT" if os.environ.get("CLINICAL_SALT") else "random: IDs change next run",
              "audit": [dict(zip(["rule", "table", "action", "rows", "note"], r)) for r in audit]}
    report["canary"] = scan(data_dir, db_path, [json.dumps(report)])
    if report["canary"]["leaks"]:
        db_path.unlink(missing_ok=True)
        raise SystemExit(f"PII canary found {report['canary']['leaks']} leak(s); output removed")
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report, db_path


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--out-dir", default="out")
    ap.add_argument("--serve", action="store_true")
    args = ap.parse_args()
    report, db_path = run(args.data_dir, args.out_dir)
    print(json.dumps(report, indent=2))
    if args.serve:
        import uvicorn
        uvicorn.run(create_app(db_path), host="127.0.0.1", port=8000)
