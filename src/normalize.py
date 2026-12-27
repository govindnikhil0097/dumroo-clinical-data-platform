"""One date type, generic drug names, one unit per lab test."""
import re

from .ingest import date_sql, log, quarantine

FORMS = (r"\b(extended|delayed|release|oral|tablet|capsule|solution|injection|injectable|suspension|"
         r"prefilled|syringe|auto-injector|inhaler|pack|topical|cream|chewable)\b")


# (LOINC code, unit as found, standard unit, multiply value by)
UNIT_FIXES = [
    ("33914-3", "ml/min", "ml/min/{1.73_m2}", 1),  # eGFR: the test is defined per 1.73 m2
    ("6768-6", "[iu]/l", "u/l", 1),                # enzyme activity: IU/L equals U/L
    ("1742-6", "[iu]/l", "u/l", 1),
    ("1920-8", "[iu]/l", "u/l", 1),
]


def generic_name(code, description):
    """Heuristic ingredient name (not a full RxNorm lookup)."""
    text = (description or "").lower()
    if code == "860975" or "metformin" in text:
        return "metformin"
    text = re.sub(r"\[.*?\]|\bnda\d+\b|\b\d+ (hr|day) ", " ", text)
    text = re.sub(r"^\s*[\d.]+ (ml|actuat) ", "", text)
    parts = []
    for part in text.split(" / "):
        name = re.split(r"\s\d", " " + part.strip())[0]
        parts.append(" ".join(re.sub(FORMS, " ", name).split()))
    return " / ".join(p for p in parts if p) or "unknown"


def normalize(con):
    con.execute(f"""CREATE TABLE n_patients AS SELECT "Id" AS pid, {date_sql('BIRTHDATE')} AS birthdate,
        {date_sql('DEATHDATE')} AS deathdate, "GENDER" AS gender, "RACE" AS race,
        "ETHNICITY" AS ethnicity, "MARITAL" AS marital FROM ok_patients""")

    con.execute(f"""CREATE TABLE n_conditions AS SELECT "PATIENT" AS pid, {date_sql('START')} AS start_date,
        {date_sql('STOP')} AS stop_date, trim("CODE") AS code, "DESCRIPTION" AS description FROM ok_conditions""")

    con.execute("CREATE TABLE drug_map(code VARCHAR, description VARCHAR, generic VARCHAR)")
    pairs = con.execute('SELECT DISTINCT trim("CODE"), "DESCRIPTION" FROM ok_medications').fetchall()
    con.executemany("INSERT INTO drug_map VALUES (?,?,?)", [(c, d, generic_name(c, d)) for c, d in pairs] or [("", "", "")])
    con.execute(f"""CREATE TABLE n_medications AS SELECT "PATIENT" AS pid, {date_sql('START')} AS start_date,
        {date_sql('STOP')} AS stop_date, trim(m."CODE") AS code, d.generic AS drug,
        trim("REASONCODE") AS reason_code
        FROM ok_medications m JOIN drug_map d
          ON d.code = trim(m."CODE") AND d.description IS NOT DISTINCT FROM m."DESCRIPTION" """)
    n = con.execute("SELECT count(*) FROM n_medications").fetchone()[0]
    log(con, "GENERIC_DRUG_NAME", "medications", "normalized", n, "description reduced to ingredient name")
    normalize_labs(con)


def normalize_labs(con):
    con.execute(f"""CREATE TABLE lab AS SELECT row_num, "PATIENT" AS pid, {date_sql('DATE')} AS obs_date,
        trim("CODE") AS code, "DESCRIPTION" AS description, TRY_CAST("VALUE" AS DOUBLE) AS num,
        lower(trim("UNITS")) AS unit FROM ok_observations""")
    for code, found, standard, factor in UNIT_FIXES:
        n = con.execute("SELECT count(*) FROM lab WHERE code = ? AND unit = ?", [code, found]).fetchone()[0]
        con.execute("UPDATE lab SET num = num * ?, unit = ? WHERE code = ? AND unit = ?",
                    [factor, standard, code, found])
        log(con, f"UNIT_STANDARDIZED_{code}", "observations", "converted", n, f"{found} -> {standard} (x{factor})")
    # Globulin is about 2-4 g/dL (20-40 g/L), so the number shows which unit a "g/l" row really uses.
    for low, high, factor, rule, note in [
            (1, 6, 1, "RELABELLED", "label g/l, value 1-6 is g/dL: relabelled"),
            (10.5, 60, 0.1, "CONVERTED", "true g/L (10.5-60) divided by 10")]:
        where = f"code = '10834-0' AND unit = 'g/l' AND num BETWEEN {low} AND {high}"
        n = con.execute(f"SELECT count(*) FROM lab WHERE {where}").fetchone()[0]
        con.execute(f"UPDATE lab SET num = num * {factor}, unit = 'g/dl' WHERE {where}")
        log(con, f"UNIT_STANDARDIZED_10834-0_{rule}", "observations", "converted", n, note)
    # HbA1c is always %. Other codes use their most common unit; rows in any other unit are rejected.
    con.execute("""CREATE TABLE main_unit AS SELECT code, unit FROM lab
        WHERE unit IS NOT NULL AND code <> '4548-4' GROUP BY code, unit
        QUALIFY row_number() OVER (PARTITION BY code ORDER BY count(*) DESC, unit) = 1""")
    con.execute("""CREATE TABLE lab_rules AS
        SELECT l.*, CASE
          WHEN l.code = '4548-4' AND (num IS NULL OR NOT isfinite(num)) THEN 'NON_NUMERIC_HBA1C'
          WHEN l.code = '4548-4' AND coalesce(l.unit, '') NOT IN ('%', 'mmol/mol') THEN 'UNSUPPORTED_HBA1C_UNIT'
          WHEN l.code = '4548-4' AND (CASE WHEN l.unit = 'mmol/mol' THEN 0.09148 * num + 2.152 ELSE num END)
               NOT BETWEEN 2 AND 20 THEN 'IMPLAUSIBLE_HBA1C'
          WHEN l.code = '10834-0' AND l.unit = 'g/l' THEN 'AMBIGUOUS_GLOBULIN_UNIT'
          WHEN num IS NOT NULL AND u.unit IS NOT NULL AND l.unit IS DISTINCT FROM u.unit THEN 'MIXED_UNIT'
        END AS rule
        FROM lab l LEFT JOIN main_unit u USING (code)""")
    quarantine(con, "observations", "lab_rules")
    n = con.execute("SELECT count(*) FROM lab_rules WHERE rule IS NULL AND code='4548-4' AND unit='mmol/mol'").fetchone()[0]
    log(con, "HBA1C_MMOL_MOL_CONVERTED", "observations", "converted", n, "% = 0.09148 * mmol/mol + 2.152")
    # Free-text values are deliberately not carried forward: they could hold identifying text.
    con.execute("""CREATE TABLE n_observations AS SELECT pid, obs_date, code, description,
        CASE WHEN code = '4548-4' AND unit = 'mmol/mol' THEN 0.09148 * num + 2.152
             WHEN isfinite(num) THEN num END AS value,
        CASE WHEN code = '4548-4' THEN '%' ELSE unit END AS unit
        FROM lab_rules WHERE rule IS NULL""")
    n = con.execute("SELECT count(*) FROM lab_rules WHERE rule IS NULL AND (num IS NULL OR NOT isfinite(num))").fetchone()[0]
    log(con, "NON_NUMERIC_VALUE_NOT_EXPORTED", "observations", "blanked", n, "row kept; text or blank value not carried forward")
    for table, test, rule in [("patients", "deathdate < birthdate", "DEATH_BEFORE_BIRTH"),
                              ("conditions", "stop_date < start_date", "STOP_BEFORE_START"),
                              ("medications", "stop_date < start_date", "STOP_BEFORE_START")]:
        n = con.execute(f"SELECT count(*) FROM n_{table} WHERE {test}").fetchone()[0]
        log(con, rule, table, "flagged", n, "kept; review")
    # adult_from = exact 18th birthday. age_years is as of death or the latest observation.
    con.execute("""CREATE OR REPLACE TABLE n_patients AS
        WITH ref AS (SELECT max(obs_date) AS d FROM n_observations)
        SELECT p.*, CAST(birthdate + INTERVAL 18 YEAR AS DATE) AS adult_from,
          CASE WHEN deathdate < birthdate THEN NULL ELSE
            least(date_sub('year', birthdate, coalesce(deathdate, ref.d, current_date)), 90) END AS age_years
        FROM n_patients p, ref""")
    # Flag (do not drop) events dated before the patient was born.
    for table, col in [("conditions", "start_date"), ("medications", "start_date"), ("observations", "obs_date")]:
        n = con.execute(f"""SELECT count(*) FROM n_{table} t JOIN n_patients p USING (pid)
            WHERE t.{col} < p.birthdate""").fetchone()[0]
        log(con, "EVENT_BEFORE_BIRTH", table, "flagged", n, "kept; review")
