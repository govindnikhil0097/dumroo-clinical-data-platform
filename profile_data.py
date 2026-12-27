import argparse
from pathlib import Path
import duckdb

FILES = {
    "patients": "patients.csv",
    "conditions": "conditions.csv",
    "medications": "medications.csv",
    "observations": "observations.csv",
}


def qid(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def find_col(cols: list[str], target: str) -> str | None:
    t = target.lower()
    return next((c for c in cols if c.lower() == t), None)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    missing = [f for f in FILES.values() if not (data_dir / f).is_file()]
    if missing:
        raise SystemExit(f"Missing files in {data_dir}: {missing}")

    con = duckdb.connect()

    table_cols: dict[str, list[str]] = {}
    for name, fname in FILES.items():
        fp = (data_dir / fname).resolve().as_posix().replace("'", "''")
        con.execute(
            f"CREATE TEMP VIEW {name} AS "
            f"SELECT * FROM read_csv_auto('{fp}', all_varchar=true, header=true)"
        )
        cols = [r[0] for r in con.execute(f"DESCRIBE {name}").fetchall()]
        table_cols[name] = cols

        total = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        distinct = con.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM {name})"
        ).fetchone()[0]
        print(f"\n=== {name} ({fname}) ===")
        print(f"rows={total:,} | exact_duplicate_rows={total - distinct:,}")
        print(f"columns={cols}")

        exprs = [
            f"SUM(CASE WHEN {qid(c)} IS NULL OR TRIM({qid(c)}) = '' THEN 1 ELSE 0 END)"
            for c in cols
        ]
        blanks = con.execute(f"SELECT {', '.join(exprs)} FROM {name}").fetchone()
        nonzero_blanks = {c: int(b) for c, b in zip(cols, blanks) if b}
        print(f"blanks={nonzero_blanks}")

        date_cols = [
            c for c in cols if any(k in c.lower() for k in ("date", "start", "stop"))
        ]
        for c in date_cols:
            rows = con.execute(
                f"SELECT LENGTH(TRIM({qid(c)})) AS len, MIN(TRIM({qid(c)})) AS ex, COUNT(*) AS n "
                f"FROM {name} WHERE {qid(c)} IS NOT NULL AND TRIM({qid(c)}) <> '' "
                f"GROUP BY 1 ORDER BY n DESC LIMIT 5"
            ).fetchall()
            print(f"  date_formats[{c}]={rows}")

    pat_id = find_col(table_cols["patients"], "id")
    if pat_id:
        dup_ids = con.execute(
            f"SELECT COUNT(*) - COUNT(DISTINCT {qid(pat_id)}) FROM patients"
        ).fetchone()[0]
        print(f"\n=== Keys & Joins ===")
        print(f"patients duplicate {pat_id}={dup_ids:,}")

        for tbl in ("conditions", "medications", "observations"):
            fk = find_col(table_cols[tbl], "patient")
            if fk:
                orphans = con.execute(
                    f"SELECT COUNT(*) FROM {tbl} t "
                    f"LEFT JOIN patients p ON t.{qid(fk)} = p.{qid(pat_id)} "
                    f"WHERE p.{qid(pat_id)} IS NULL"
                ).fetchone()[0]
                print(f"{tbl} orphan {fk}={orphans:,}")

    c_code = find_col(table_cols["conditions"], "code")
    c_desc = find_col(table_cols["conditions"], "description")
    if c_code and c_desc:
        rows = con.execute(
            f"SELECT {qid(c_code)}, {qid(c_desc)}, COUNT(*) AS n FROM conditions "
            f"WHERE {qid(c_code)} = '44054006' OR LOWER({qid(c_desc)}) LIKE '%diabet%' "
            f"GROUP BY 1, 2 ORDER BY n DESC LIMIT 25"
        ).fetchall()
        print("\n=== Conditions: diabetes ===")
        for r in rows:
            print(" ", r)

    m_code = find_col(table_cols["medications"], "code")
    m_desc = find_col(table_cols["medications"], "description")
    if m_code and m_desc:
        rows = con.execute(
            f"SELECT {qid(m_code)}, {qid(m_desc)}, COUNT(*) AS n FROM medications "
            f"WHERE LOWER({qid(m_desc)}) LIKE '%metformin%' "
            f"GROUP BY 1, 2 ORDER BY n DESC LIMIT 25"
        ).fetchall()
        print("\n=== Medications: metformin ===")
        for r in rows:
            print(" ", r)

    o_code = find_col(table_cols["observations"], "code")
    o_desc = find_col(table_cols["observations"], "description")
    o_val = find_col(table_cols["observations"], "value")
    o_unit = find_col(table_cols["observations"], "units")
    if o_code and o_desc and o_unit:
        rows = con.execute(
            f"SELECT {qid(o_code)}, {qid(o_desc)}, {qid(o_unit)}, COUNT(*) AS n "
            f"FROM observations "
            f"WHERE {qid(o_code)} = '4548-4' OR LOWER({qid(o_desc)}) LIKE '%a1c%' "
            f"GROUP BY 1, 2, 3 ORDER BY n DESC LIMIT 25"
        ).fetchall()
        print("\n=== Observations: HbA1c ===")
        for r in rows:
            print(" ", r)

        if o_val:
            stats = con.execute(
                f"SELECT "
                f"SUM(CASE WHEN TRY_CAST({qid(o_val)} AS DOUBLE) IS NULL THEN 1 ELSE 0 END), "
                f"MIN(TRY_CAST({qid(o_val)} AS DOUBLE)), "
                f"MAX(TRY_CAST({qid(o_val)} AS DOUBLE)) "
                f"FROM observations WHERE {qid(o_code)} = '4548-4'"
            ).fetchone()
            print(f"  4548-4 non_numeric={stats[0]}, min={stats[1]}, max={stats[2]}")
            bad_samples = con.execute(
                f"SELECT {qid(o_val)}, {qid(o_unit)}, COUNT(*) "
                f"FROM observations WHERE {qid(o_code)} = '4548-4' "
                f"AND TRY_CAST({qid(o_val)} AS DOUBLE) IS NULL "
                f"GROUP BY 1, 2 LIMIT 10"
            ).fetchall()
            if bad_samples:
                print(f"  4548-4 non_numeric_samples={bad_samples}")

        mixed = con.execute(
            f"SELECT {qid(o_code)}, {qid(o_desc)}, COUNT(DISTINCT COALESCE({qid(o_unit)}, '')) AS ucnt "
            f"FROM observations GROUP BY 1, 2 HAVING ucnt > 1 ORDER BY ucnt DESC LIMIT 15"
        ).fetchall()
        print(f"\n=== Observations: codes with >1 distinct unit ===\n  {mixed}")


if __name__ == "__main__":
    main()