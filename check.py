"""Independent check (plain Python, no pipeline code): python check.py <data folder>"""
import csv
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

folder = Path(sys.argv[1])


NEEDS = {"patients": ["Id", "BIRTHDATE"], "conditions": ["PATIENT", "CODE"],
         "medications": ["PATIENT", "CODE", "START", "DESCRIPTION"],
         "observations": ["PATIENT", "CODE", "DATE", "VALUE", "UNITS", "DESCRIPTION"]}


def rows(name):
    with open(folder / f"{name}.csv", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = set(NEEDS[name]) - set(reader.fieldnames or [])
        if missing:
            sys.exit(f"{name}.csv is missing columns: {sorted(missing)}")
        for r in reader:
            yield {k: (v or "").strip() for k, v in r.items() if k}


def day(text):
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def adult_on(born):
    try:
        return born.replace(year=born.year + 18)
    except ValueError:  # born 29 February
        return born.replace(year=born.year + 18, day=28)


born = {r["Id"]: day(r["BIRTHDATE"]) for r in rows("patients") if day(r["BIRTHDATE"])}
diabetic = {r["PATIENT"] for r in rows("conditions") if r["CODE"] == "44054006"}
first = {}
for r in rows("medications"):
    if "metformin" in r["DESCRIPTION"].lower() or r["CODE"] == "860975":
        d = day(r["START"])
        if not d:
            continue
        first[r["PATIENT"]] = min(d, first.get(r["PATIENT"], d))

hit, units, names, values = set(), defaultdict(Counter), {}, defaultdict(list)
for r in rows("observations"):
    p, code, unit = r["PATIENT"], r["CODE"], r["UNITS"].strip().lower()
    if unit:
        units[code][unit] += 1
        names[code] = r["DESCRIPTION"]
        try:
            values[code, unit].append(float(r["VALUE"]))
        except ValueError:
            pass
    if code == "4548-4" and p in first and unit in ("%", "mmol/mol"):
        try:
            v = float(r["VALUE"])
        except ValueError:
            continue
        v = 0.09148 * v + 2.152 if unit == "mmol/mol" else v
        d = day(r["DATE"])
        if d and d > first[p] and 5.7 < v <= 20:
            hit.add(p)

answer = [p for p in hit if p in diabetic and p in born and first[p] >= adult_on(born[p])]
print("Independent research answer:", len(answer))
print("\nCodes with more than one unit:")
for code, counts in units.items():
    if len(counts) > 1:
        print(code, names[code])
        for unit, n in counts.items():
            v = values[code, unit]
            print("   ", unit, n, "rows, values", min(v, default=None), "to", max(v, default=None))
