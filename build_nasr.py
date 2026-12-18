#!/usr/bin/env python3
"""Builds the Latest Touchdown Quick Calc runway file from the FAA's 28-day NASR airport data.

Usage:  python build_nasr.py <output_dir> [--cycle YYYY-MM-DD] [--zip path/to/APT_CSV.zip] [--force]

Downloads APT_CSV.zip for the current FAA cycle from nfdc.faa.gov, reads APT_BASE.csv,
APT_RWY.csv and APT_RWY_END.csv, and writes <output_dir>/rwy.json and <output_dir>/meta.json.
Exits without changes if <output_dir>/meta.json already holds the current cycle.
Uses only the Python standard library.
"""
import csv, datetime, io, json, os, sys, urllib.request, zipfile

REF = datetime.date(2026, 1, 22)          # an AIRAC effective date; cycles repeat every 28 days
BASE = "https://nfdc.faa.gov/webContent/28DaySub/extra/"


def current_cycle(today=None):
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    return REF + datetime.timedelta(days=28 * ((today - REF).days // 28))


def zip_names(cycle):
    mon = cycle.strftime("%b")
    return [f"{cycle.day:02d}_{mon}_{cycle.year}_APT_CSV.zip", f"{cycle.day}_{mon}_{cycle.year}_APT_CSV.zip"]


def download(cycle):
    last = None
    for name in zip_names(cycle):
        req = urllib.request.Request(BASE + name, headers={"User-Agent": "LTDP-data-builder/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
            if data[:2] == b"PK":
                print("Downloaded", name, len(data), "bytes")
                return data
            last = f"{name}: not a zip file"
        except Exception as e:  # try the next spelling
            last = f"{name}: {e}"
    raise SystemExit(f"Could not download FAA airport data for cycle {cycle}: {last}")


def read_csv(z, name):
    match = [n for n in z.namelist() if n.upper().endswith(name.upper())]
    if not match:
        raise SystemExit(f"{name} not found in the FAA zip (found: {z.namelist()[:20]})")
    with z.open(match[0]) as f:
        text = io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace")
        return list(csv.DictReader(text))


def num(v):
    v = (v or "").strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def require(rows, cols, name):
    missing = [c for c in cols if rows and c not in rows[0]]
    if missing:
        raise SystemExit(f"{name} format changed; missing columns: {missing}")


def build(zip_bytes, cycle):
    z = zipfile.ZipFile(io.BytesIO(zip_bytes))
    base = read_csv(z, "APT_BASE.csv")
    rwys = read_csv(z, "APT_RWY.csv")
    ends = read_csv(z, "APT_RWY_END.csv")
    require(base, ["SITE_NO", "ARPT_ID", "ICAO_ID", "ARPT_NAME", "CITY", "STATE_CODE", "ELEV",
                   "SITE_TYPE_CODE", "FACILITY_USE_CODE", "ARPT_STATUS"], "APT_BASE.csv")
    require(rwys, ["SITE_NO", "RWY_ID", "RWY_LEN", "RWY_WIDTH", "SURFACE_TYPE_CODE"], "APT_RWY.csv")
    require(ends, ["SITE_NO", "RWY_ID", "RWY_END_ID", "LAT_DECIMAL", "LONG_DECIMAL", "RWY_END_ELEV",
                   "TRUE_ALIGNMENT", "DISPLACED_THR_LEN", "LNDG_DIST_AVBL"], "APT_RWY_END.csv")

    # Open airports only (no heliports, seaplane bases, gliderports, balloonports or closed fields).
    apts = {}
    for a in base:
        if a["SITE_TYPE_CODE"].strip() != "A" or a["ARPT_STATUS"].strip() != "O":
            continue
        apts[a["SITE_NO"].strip()] = a

    end_map = {}
    for e in ends:
        end_map.setdefault((e["SITE_NO"].strip(), e["RWY_ID"].strip()), []).append(e)

    def end_rec(e):
        lat, lon = num(e["LAT_DECIMAL"]), num(e["LONG_DECIMAL"])
        lda = num(e["LNDG_DIST_AVBL"])
        return [e["RWY_END_ID"].strip(),
                round(lat, 7) if lat is not None else None,
                round(lon, 7) if lon is not None else None,
                int(num(e["DISPLACED_THR_LEN"]) or 0),
                num(e["RWY_END_ELEV"]),
                num(e["TRUE_ALIGNMENT"]),
                int(lda) if lda else None]

    out, n_rwy, n_declared = {}, 0, 0
    for r in rwys:
        site, rid = r["SITE_NO"].strip(), r["RWY_ID"].strip()
        a = apts.get(site)
        if not a or rid.upper().startswith("H"):
            continue
        length = num(r["RWY_LEN"])
        if not length or length < 500:
            continue
        pair = end_map.get((site, rid), [])
        if not pair:
            continue
        e1 = end_rec(pair[0])
        e2 = end_rec(pair[1]) if len(pair) > 1 else ["", None, None, 0, None, None, None]
        icao, lid = a["ICAO_ID"].strip(), a["ARPT_ID"].strip()
        key = icao or lid
        if key not in out:
            out[key] = {"n": a["ARPT_NAME"].strip().title(), "c": a["CITY"].strip().title(),
                        "s": a["STATE_CODE"].strip(), "e": num(a["ELEV"]),
                        "u": a["FACILITY_USE_CODE"].strip(),
                        "k": sorted({x for x in (icao, lid) if x}), "r": []}
        out[key]["r"].append([int(length), int(num(r["RWY_WIDTH"]) or 0), r["SURFACE_TYPE_CODE"].strip(), e1, e2])
        n_rwy += 1
        n_declared += (e1[6] is not None) + (e2[6] is not None)

    # Sanity checks: refuse to publish anything that looks wrong.
    problems = []
    if len(out) < 10000: problems.append(f"only {len(out)} airports")
    if n_rwy < 12000: problems.append(f"only {n_rwy} runways")
    for k in ("KCOS", "KDEN", "KAPA"):
        if k not in out: problems.append(f"{k} missing")
    den = out.get("KDEN", {}).get("r", [])
    if den and den[0][3][2] is not None and den[0][3][2] > 0:
        problems.append("longitudes look unsigned (KDEN east of Greenwich)")
    if problems:
        raise SystemExit("Sanity check failed: " + "; ".join(problems))

    meta = {"cycle": cycle.isoformat(), "built": datetime.date.today().isoformat(),
            "src": "FAA NASR 28-day subscription", "airports": len(out), "runways": n_rwy,
            "declaredLDA": n_declared, "format": 2}
    return {"meta": meta, "apts": out}


def main():
    args = sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    out_dir = args[0]
    cycle = current_cycle()
    zip_path = None
    if "--cycle" in args:
        cycle = datetime.date.fromisoformat(args[args.index("--cycle") + 1])
    if "--zip" in args:
        zip_path = args[args.index("--zip") + 1]
    os.makedirs(out_dir, exist_ok=True)
    meta_path = os.path.join(out_dir, "meta.json")
    if "--force" not in args and os.path.exists(meta_path):
        old = json.load(open(meta_path))
        if old.get("cycle") == cycle.isoformat() and old.get("src", "").startswith("FAA"):
            print("Already current for cycle", cycle)
            return
    else:
        old = None
    data = open(zip_path, "rb").read() if zip_path else download(cycle)
    db = build(data, cycle)
    if old and old.get("runways") and old.get("src", "").startswith("FAA"):
        change = abs(db["meta"]["runways"] - old["runways"]) / old["runways"]
        if change > 0.05:
            raise SystemExit(f"Runway count changed from {old['runways']} to {db['meta']['runways']}; not publishing.")
    with open(os.path.join(out_dir, "rwy.json"), "w") as f:
        json.dump(db, f, separators=(",", ":"), ensure_ascii=False)
    with open(meta_path, "w") as f:
        json.dump(db["meta"], f, indent=1)
    print("Published", json.dumps(db["meta"]))


if __name__ == "__main__":
    main()
