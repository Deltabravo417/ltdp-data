#!/usr/bin/env python3
"""Builds the FAA airport diagram index for Latest Touchdown Quick Calc.

Usage:  python build_apd.py <output_dir> [--cycle YYYY-MM-DD] [--xml path/to/d-tpp_Metafile.xml] [--force]

Reads the FAA d-TPP metafile for the current 28-day cycle and writes <output_dir>/apd.json, which lists
the airport diagram PDF(s) for every airport that has one. The app downloads each PDF straight from the
FAA when a pilot opens it, so only this small index is stored here. FAA charts are public domain.

With PyMuPDF installed (pip install pymupdf) and <output_dir>/rwy.json present, it also downloads each
diagram and fits it to the FAA's surveyed runway ends, so the app can draw the LTDP on the FAA diagram.
Only fits that pass every check (apd_georef.acceptable) are published; other airports keep the
app-drawn diagram.

Exits without changes if apd.json already holds the current cycle in the current format.
"""
import concurrent.futures as cf, datetime, json, os, re, sys, urllib.request

FORMAT = 2

REF = datetime.date(2026, 1, 22)          # an AIRAC effective date; cycles repeat every 28 days
CHART_BASE = "https://aeronav.faa.gov/d-tpp/{code}/"
XML_URLS = ["https://aeronav.faa.gov/d-tpp/{code}/xml_data/d-tpp_Metafile.xml",
            "https://aeronav.faa.gov/d-tpp/{code}/xml_data/d-TPP_Metafile.xml"]


def current_cycle(today=None):
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    return REF + datetime.timedelta(days=28 * ((today - REF).days // 28))


def cycle_code(eff):
    """d-TPP cycle folder name, YYNN: the year and the cycle's number within it (11 Jun 2026 = 2606)."""
    first = eff
    while (first - datetime.timedelta(days=28)).year == eff.year:
        first -= datetime.timedelta(days=28)
    return f"{eff.year % 100:02d}{(eff - first).days // 28 + 1:02d}"


def fetch_xml(code):
    last = None
    for url in XML_URLS:
        try:
            req = urllib.request.Request(url.format(code=code), headers={"User-Agent": "ltdp-data/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
    raise SystemExit(f"Could not download the d-TPP metafile for cycle {code}: {last}")


ATTR = re.compile(r'([A-Za-z_]+)\s*=\s*"([^"]*)"')


def parse(xml):
    """Tolerant reader: the FAA has published metafiles with tag quirks, so this scans the text
    rather than requiring well-formed XML. Returns {key: [pdf, ...]} and the cycle attributes."""
    head = re.search(r"<digital_tpp\b([^>]*)>", xml, re.I)
    info = {k.lower(): v for k, v in ATTR.findall(head.group(1))} if head else {}
    out = {}
    starts = [m for m in re.finditer(r"<airport_name\b([^>]*)>", xml, re.I)]
    for i, m in enumerate(starts):
        attrs = {k.lower(): v.strip() for k, v in ATTR.findall(m.group(1))}
        if attrs.get("military", "N").upper() == "Y":
            continue
        end = starts[i + 1].start() if i + 1 < len(starts) else len(xml)
        block = xml[m.end():end]
        pdfs = []
        for rec in re.split(r"<record\b", block, flags=re.I)[1:]:
            code = re.search(r"<chart_code>\s*([^<\s]+)", rec, re.I)
            name = re.search(r"<pdf_name>\s*([^<\s]+)", rec, re.I)
            action = re.search(r"<useraction>\s*([^<\s]*)", rec, re.I)
            if code and name and code.group(1).upper() == "APD":
                if action and action.group(1).upper() == "D":     # deleted this cycle
                    continue
                if name.group(1).upper() not in [p.upper() for p in pdfs]:
                    pdfs.append(name.group(1))
        if not pdfs:
            continue
        icao, faa = attrs.get("icao_ident", ""), attrs.get("apt_ident", "")
        key = icao or faa
        if key:
            out[key.upper()] = pdfs
    return out, info


def georeference(apd, code, outdir):
    """Fit each airport's diagram to its surveyed runway ends. Returns ({key: geo}, report lines)."""
    try:
        import pymupdf, apd_georef as G
    except ImportError:
        print("PyMuPDF not installed: skipping the LTDP overlay fits.")
        return {}, []
    rpath = os.path.join(outdir, "rwy.json")
    if not os.path.exists(rpath):
        print("No rwy.json beside apd.json: skipping the LTDP overlay fits.")
        return {}, []
    apts = json.load(open(rpath))["apts"]
    base = CHART_BASE.format(code=code)

    def one(key):
        a = apts.get(key) or apts.get(key[1:] if len(key) == 4 and key[0] == "K" else "K" + key)
        if not a:
            return key, None, "not in the runway data"
        ends, widths = [], []
        for r in a["r"]:
            le, he = r[3], r[4]
            if None in (le[1], le[2], he[1], he[2]) or (r[0] or 0) < 1000:
                continue
            ends += [(le[0], le[1], le[2]), (he[0], he[1], he[2])]
            widths.append(r[1] or 75)
        if not ends:
            return key, None, "no surveyed runways"
        try:
            req = urllib.request.Request(base + apd[key][0], headers={"User-Agent": "ltdp-data/1.0"})
            data = urllib.request.urlopen(req, timeout=60).read()
            page = pymupdf.open(stream=data, filetype="pdf")[0]
            res = G.fit(ends, G.runway_segments(page), widths, G.label_points(page))
            ok, why = G.acceptable(res)
            if not ok:
                return key, None, why
            g = res["geo"]
            return key, {"pdf": apd[key][0], "page": [round(page.rect.width, 2), round(page.rect.height, 2)],
                         "lat": [round(v, 10) for v in g["lat"]], "lon": [round(v, 10) for v in g["lon"]],
                         "maxErrFt": round(max(res["err"])), "ftPerPt": res["ftPerPt"]}, "ok"
        except Exception as e:
            return key, None, f"error: {e}"

    geo, report = {}, []
    with cf.ThreadPoolExecutor(max_workers=6) as pool:
        for key, g, why in pool.map(one, sorted(apd)):
            if g:
                geo[key] = g
            report.append(f"{key}\t{'fitted' if g else 'not used'}\t{why}")
    return geo, report


def main():
    args = sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    outdir = args[0]
    force = "--force" in args
    eff = current_cycle()
    if "--cycle" in args:
        eff = datetime.date.fromisoformat(args[args.index("--cycle") + 1])
    code = cycle_code(eff)
    path = os.path.join(outdir, "apd.json")
    if not force and os.path.exists(path):
        try:
            old = json.load(open(path))
            try:
                import pymupdf  # noqa: F401
                can_fit = os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "apd_georef.py"))
            except ImportError:
                can_fit = False
            # Rebuild if this cycle was published without the LTDP fits but they can be made now.
            if old.get("cycle") == code and old.get("fmt") == FORMAT and (old.get("geo") or not can_fit):
                print(f"Already current: diagram index for cycle {code}.")
                return
        except Exception:
            pass
    if "--xml" in args:
        xml = open(args[args.index("--xml") + 1], encoding="utf-8", errors="replace").read()
    else:
        xml = fetch_xml(code)
    apd, info = parse(xml)

    # Sanity checks before publishing.
    if len(apd) < 400:
        raise SystemExit(f"Only {len(apd)} airport diagrams found; expected several hundred. Not publishing.")
    for must in ("KDEN", "KCOS", "KAPA"):
        if must not in apd:
            raise SystemExit(f"{must} has no airport diagram in this file; something is wrong. Not publishing.")
    if os.path.exists(path):
        try:
            old = len(json.load(open(path)).get("apd", {}))
            if old and abs(len(apd) - old) > old * 0.05:
                raise SystemExit(f"Diagram count changed from {old} to {len(apd)} (more than 5%). Not publishing; rerun with --force if right.")
        except (ValueError, KeyError):
            pass

    geo, report = georeference(apd, code, outdir)

    to = eff + datetime.timedelta(days=28)
    doc = {"fmt": FORMAT, "cycle": code, "from": eff.isoformat(), "to": to.isoformat(),
           "built": datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
           "src": "FAA d-TPP airport diagrams (public domain)",
           "base": CHART_BASE.format(code=code), "apd": dict(sorted(apd.items())),
           "geo": dict(sorted(geo.items()))}
    os.makedirs(outdir, exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(doc, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)
    print(f"Wrote {path}: {len(apd)} airports with diagrams, {len(geo)} fitted for the LTDP overlay, cycle {code} ({eff} to {to}).")
    if report:
        with open(os.path.join(outdir, "apd_report.txt"), "w") as f:
            f.write("\n".join(report) + "\n")


if __name__ == "__main__":
    main()
