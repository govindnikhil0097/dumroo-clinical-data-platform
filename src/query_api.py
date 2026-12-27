"""Aggregate-only query layer. Edit RESEARCH_SQL to answer a new question."""
import math
from typing import Optional

import duckdb
from fastapi import FastAPI, HTTPException, Request

K = 10

# {p} is "n_" (unshifted, in memory) or "" (exported, shifted).
RESEARCH_SQL = """
WITH first_met AS (
  SELECT {id} AS id, min(start_date) AS first_date FROM {p}medications
  WHERE drug = 'metformin' GROUP BY 1)
SELECT count(*) FROM first_met f JOIN {p}patients p ON p.{id} = f.id
WHERE f.first_date >= p.adult_from
  AND EXISTS (SELECT 1 FROM {p}conditions c WHERE c.{id} = f.id AND c.code = '44054006')
  AND EXISTS (SELECT 1 FROM {p}observations o WHERE o.{id} = f.id AND o.code = '4548-4'
              AND o.unit = '%' AND o.value > 5.7 AND o.obs_date > f.first_date)
"""


def research_count(con, prefix=""):
    return con.execute(RESEARCH_SQL.format(p=prefix, id="pid" if prefix else "patient_id")).fetchone()[0]


FUNNEL = [("metformin", "TRUE"),
          ("and_diabetes", "EXISTS (SELECT 1 FROM conditions c WHERE c.patient_id = f.id AND c.code = '44054006')"),
          ("and_adult", "f.first_date >= p.adult_from")]


def research_funnel(con, total):
    """Cohort size after each step; a step that drops only 1-9 patients is hidden."""
    where, previous, steps = [], total, {"all_patients": guard(total, total)}
    base = RESEARCH_SQL.split(")\nSELECT")[0].format(p="", id="patient_id") + ")"
    for name, clause in FUNNEL:
        where.append(clause)
        n = con.execute(f"{base} SELECT count(*) FROM first_met f JOIN patients p ON p.patient_id = f.id "
                        f"WHERE {' AND '.join(where)}").fetchone()[0]
        steps[name] = guard(n, previous)
        previous = n
    steps["and_hba1c_above_5_7_later"] = guard(research_count(con), previous)
    return steps


def guard(count, total):
    """Refuse small counts, and counts whose complement is small (total - count)."""
    if count < K or 0 < total - count < K:
        return {"suppressed": True, "reason": f"Count below minimum privacy threshold (k={K})"}
    return {"suppressed": False, "count": count}


def count_patients(con, condition_code=None, medication=None, lab_code=None,
                   lab_min=None, lab_max=None, min_age=None, max_age=None):
    where, args = ["TRUE"], []

    def has(table, clauses, values):
        where.append(f"patient_id IN (SELECT patient_id FROM {table} WHERE {' AND '.join(clauses)})")
        args.extend(values)

    if condition_code:
        has("conditions", ["code = ?"], [condition_code])
    if medication:
        has("medications", ["drug = ?"], [medication.strip().lower()])
    if lab_code:
        clauses, values = ["code = ?"], [lab_code]
        for op, v in ((">=", lab_min), ("<=", lab_max)):
            if v is not None:
                clauses.append(f"value {op} ?")
                values.append(v)
        has("observations", clauses, values)
    for op, v in ((">=", min_age), ("<=", max_age)):
        if v is not None:
            where.append(f"age_years {op} ?")
            args.append(v)
    n = con.execute(f"SELECT count(*) FROM patients WHERE {' AND '.join(where)}", args).fetchone()[0]
    total = con.execute("SELECT count(*) FROM patients").fetchone()[0]
    return guard(n, total)


def create_app(db_path):
    app = FastAPI(title="Clinical aggregate API")
    allowed = {"condition_code", "medication", "lab_code", "lab_min", "lab_max", "min_age", "max_age"}

    def db():
        return duckdb.connect(str(db_path), read_only=True)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/summary")
    def summary():
        with db() as con:
            total = con.execute("SELECT count(*) FROM patients").fetchone()[0]
            audit = con.execute("SELECT * FROM audit_summary ORDER BY table_name, rule_code")
            names = [d[0] for d in audit.description]
            return {"patients": guard(total, total), "audit": [dict(zip(names, r)) for r in audit.fetchall()]}

    @app.get("/research-question")
    def research_question():
        with db() as con:
            total = con.execute("SELECT count(*) FROM patients").fetchone()[0]
            return guard(research_count(con), total)

    @app.get("/query/count")
    def query_count(request: Request, condition_code: Optional[str] = None, medication: Optional[str] = None,
                    lab_code: Optional[str] = None, lab_min: Optional[float] = None,
                    lab_max: Optional[float] = None, min_age: Optional[int] = None,
                    max_age: Optional[int] = None):
        unknown = set(request.query_params) - allowed
        if unknown:  # a silently ignored typo would return a misleading count
            raise HTTPException(400, "Unknown query parameter")
        if len(request.query_params.multi_items()) != len(request.query_params):
            raise HTTPException(400, "Repeated query parameter")
        if any(v is not None and not math.isfinite(v) for v in (lab_min, lab_max)):
            raise HTTPException(400, "Lab limits must be finite numbers")
        for low, high in ((lab_min, lab_max), (min_age, max_age)):
            if low is not None and high is not None and low > high:
                raise HTTPException(400, "Minimum is above maximum")
        if any(v is not None and not v.strip() for v in (condition_code, medication, lab_code)):
            raise HTTPException(400, "Blank filter value")
        condition_code, lab_code = (v.strip() if v else v for v in (condition_code, lab_code))
        if (lab_min is not None or lab_max is not None) and not lab_code:
            raise HTTPException(400, "lab_min and lab_max need lab_code")
        with db() as con:
            return count_patients(con, condition_code, medication, lab_code, lab_min, lab_max, min_age, max_age)

    return app
