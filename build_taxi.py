#!/usr/bin/env python3
"""Builds taxiway labels (and outlines where the FAA has mapped them) for Latest Touchdown Quick Calc.

Usage:  python build_taxi.py <output_dir> [--force]

Two sources, best first:
  1. FAA airport-mapping taxiways (FAA Open Data, AM_Taxiway layer): surveyed outlines with names.
     One label per stretch of each named taxiway, plus the outlines.
  2. FAA airport diagrams already fitted by build_apd.py (apd.json "geo"): the taxiway letters printed
     on the chart, placed on the ground with the fit. Labels in insets, note boxes and away from any
     drawn pavement are left out. Used only where source 1 has nothing.

Writes <output_dir>/taxi/<ID>.json per airport and <output_dir>/taxi/index.json. The app downloads an
airport's file when it is first shown and keeps it for offline use. Needs PyMuPDF and numpy for source 2.
Rebuilds when apd.json's cycle differs from the one recorded in taxi/index.json.
"""
import concurrent.futures as cf, datetime, json, math, os, re, sys, urllib.parse, urllib.request

AMDB = "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services/AM_Taxiway/FeatureServer/0/query"
UA = {"User-Agent": "ltdp-data/1.0"}
STOP = {"HS", "FBO", "TWR", "ILS", "RWY", "N", "S", "E", "W", "X", "P", "D", "UP", "TO", "OF", "IS", "AT", "ON",
        "NO", "IN", "SC", "PDC", "ATIS", "VOR", "NDB", "GS", "LOC", "RVR", "MALSR", "PAPI", "VASI", "OR", "AND",
        "FT", "BE", "BY", "IF", "AS", "AM", "PM", "US", "CL", "CTAF", "UNICOM", "AWOS", "ASOS", "NE", "NW", "SE",
        "SW", "ELEV", "VAR", "DME", "TACAN", "RCO", "GCO", "ASR", "ARP", "LAHSO", "EMAS", "HELI", "DE", "ICE"}


def get_json(url, tries=4):
    import time
    for i in range(tries):
        try:
            d = json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=90))
            if "error" in d and i < tries - 1:
                time.sleep(5 * (i + 1)); continue
            return d
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))


def clean_name(d):
    return bool(d) and "_" not in d and "UNK" not in d.upper() and re.fullmatch(r"[A-Z]{1,3}[0-9]{0,3}", d.strip().upper())


# ---------- source 1: FAA airport-mapping taxiways ----------

def fetch_amdb():
    """All mapped taxiway polygons, grouped by airport key (ICAO_ID or FAA_ID)."""
    out, off = {}, 0
    while True:
        q = urllib.parse.urlencode({"where": "1=1", "outFields": "FAA_ID,ICAO_ID,DESIGNATOR", "outSR": 4326,
                                    "f": "geojson", "resultOffset": off, "resultRecordCount": 2000,
                                    "orderByFields": "OBJECTID"})
        d = get_json(AMDB + "?" + q)
        if "error" in d or "features" not in d:
            raise RuntimeError(f"FAA mapping service error at record {off}: {str(d)[:200]}")
        feats = d["features"]
        for f in feats:
            p = f["properties"]
            key = (p.get("ICAO_ID") or p.get("FAA_ID") or "").strip().upper()
            if key:
                out.setdefault(key, []).append(f)
        more = (d.get("properties") or {}).get("exceededTransferLimit") or d.get("exceededTransferLimit")
        if not feats or not more:
            break
        off += len(feats)
    return out


def amdb_airport(feats, spacing_m=350):
    labels, outlines = [], []
    pts = []
    for f in feats:
        g = f.get("geometry") or {}
        polys = [g["coordinates"]] if g.get("type") == "Polygon" else g.get("coordinates", []) if g.get("type") == "MultiPolygon" else []
        for poly in polys:
            if not poly:
                continue
            ring = poly[0]
            outlines.append([[round(la, 6), round(lo, 6)] for lo, la in ring])
            d = (f["properties"].get("DESIGNATOR") or "").strip().upper()
            if not clean_name(d):
                continue
            # A point inside the element, near its middle: the centroid, pulled toward the nearest edge
            # point when the centroid falls outside (curved elements).
            cx = sum(p[0] for p in ring) / len(ring); cy = sum(p[1] for p in ring) / len(ring)
            if not inside(cx, cy, ring):
                best = min(ring, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
                cx, cy = best
            size = len(ring)
            pts.append((d, cy, cx, size))
    keep = []
    for d, la, lo, _ in sorted(pts, key=lambda p: -p[3]):
        if all(not (k[0] == d and dist_m(k[1], k[2], la, lo) < spacing_m) for k in keep):
            keep.append((d, round(la, 6), round(lo, 6)))
    return {"src": "faa-mapping", "labels": [list(k) for k in keep], "outlines": outlines}


def inside(x, y, ring):
    c = False
    for i in range(len(ring) - 1):
        (x1, y1), (x2, y2) = ring[i], ring[i + 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-15) + x1:
            c = not c
    return c


def dist_m(la1, lo1, la2, lo2):
    return math.hypot((la1 - la2) * 111000, (lo1 - lo2) * 111000 * math.cos(math.radians(la1)))


# ---------- source 2: labels printed on fitted FAA diagrams ----------

def seg_dist_m(la, lo, a, b):
    """Distance in metres from a point to the runway segment a-b ((lat, lon) pairs)."""
    k = 111000 * math.cos(math.radians(la))
    px, py = (lo - a[1]) * k, (la - a[0]) * 111000
    bx, by = (b[1] - a[1]) * k, (b[0] - a[0]) * 111000
    t = max(0.0, min(1.0, (px * bx + py * by) / (bx * bx + by * by + 1e-9)))
    return math.hypot(px - t * bx, py - t * by)


def drop_far_duplicates(labels, runways):
    """A connector name like A5 marks one place. If the chart yields it in two places far apart, keep the
    one nearest a runway (connectors join runways) and drop the others."""
    out, by = [], {}
    for l in labels:
        by.setdefault(l[0], []).append(l)
    for name, ls in by.items():
        if not any(c.isdigit() for c in name) or len(ls) == 1 or not runways:
            out += ls
            continue
        best = min(ls, key=lambda l: min(seg_dist_m(l[1], l[2], a, b) for a, b in runways))
        out += [l for l in ls if dist_m(l[1], l[2], best[1], best[2]) < 400]
    return out


def diagram_airport(base, geo, runway_idents, runways=()):
    import pymupdf, numpy as np
    data = urllib.request.urlopen(urllib.request.Request(base + geo["pdf"], headers=UA), timeout=60).read()
    page = pymupdf.open(stream=data, filetype="pdf")[0]
    W, H = page.rect.width, page.rect.height
    # Boxed areas (insets drawn at another scale, note boxes): labels inside them are not on the map's scale.
    boxes = []
    for d in page.get_drawings():
        r = d["rect"]
        if d["type"] in ("s", "fs") and r.width > 25 and r.height > 25 and r.width * r.height < 0.45 * W * H:
            boxes.append((r.x0, r.y0, r.x1, r.y1))
    # Pavement: the diagram's gray taxiway and apron fills, rendered as a mask.
    scale = 2
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    gray = (img > 185) & (img < 225)                      # FAA taxiway fill is about 81% gray
    words = page.get_text("words")
    lines = {}
    for w in words:
        lines.setdefault((w[5], w[6]), []).append(w)
    labels = []
    for w in words:
        t = w[4].strip().upper()
        if len(lines[(w[5], w[6])]) > 1 or not re.fullmatch(r"[A-Z]{1,2}[0-9]{0,2}", t):
            continue
        if t in STOP or t.lstrip("0") in runway_idents:
            continue
        x, y = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        if any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes):
            continue
        # keep only labels on or within ~8 pt of drawn taxiway pavement
        r = int(8 * scale)
        X, Y = int(x * scale), int(y * scale)
        win = gray[max(0, Y - r):Y + r, max(0, X - r):X + r]
        if win.size == 0 or win.mean() < 0.03:
            continue
        lat = geo["lat"][0] + geo["lat"][1] * x + geo["lat"][2] * y
        lon = geo["lon"][0] + geo["lon"][1] * x + geo["lon"][2] * y
        labels.append([t, round(lat, 6), round(lon, 6)])
    return {"src": "faa-diagram", "labels": drop_far_duplicates(labels, runways)}


def main():
    args = sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    outdir = args[0]
    force = "--force" in args
    apd = json.load(open(os.path.join(outdir, "apd.json")))
    tdir = os.path.join(outdir, "taxi")
    ipath = os.path.join(tdir, "index.json")
    if not force and os.path.exists(ipath):
        try:
            if json.load(open(ipath)).get("cycle") == apd.get("cycle"):
                print(f"Already current: taxiway labels for cycle {apd.get('cycle')}.")
                return
        except Exception:
            pass
    os.makedirs(tdir, exist_ok=True)
    rwy = json.load(open(os.path.join(outdir, "rwy.json")))["apts"]

    amdb = fetch_amdb()
    if len(amdb) < 100:
        raise SystemExit(f"FAA mapping returned only {len(amdb)} airports; expected about 270. Not publishing.")
    result = {}
    for key, feats in amdb.items():
        a = amdb_airport(feats)
        if a["labels"]:
            result[key] = a
    print(f"FAA mapping: {len(result)} airports with named taxiways.")

    def one(key):
        if key in result:
            return key, None
        a = rwy.get(key) or rwy.get(key[1:] if len(key) == 4 and key[0] == "K" else "K" + key) or {"r": []}
        idents = {e[0].lstrip("0") for r in a["r"] for e in (r[3], r[4])}
        runways = [((r[3][1], r[3][2]), (r[4][1], r[4][2])) for r in a["r"]
                   if None not in (r[3][1], r[3][2], r[4][1], r[4][2])]
        try:
            d = diagram_airport(apd["base"], apd["geo"][key], idents, runways)
            return key, d if d["labels"] else None
        except Exception as e:
            print(f"{key}: {e}")
            return key, None

    try:
        import pymupdf, numpy  # noqa: F401
        with cf.ThreadPoolExecutor(max_workers=6) as pool:
            for key, d in pool.map(one, sorted(apd.get("geo", {}))):
                if d:
                    result[key] = d
    except ImportError as e:
        print(f"Skipping diagram labels: {e}")

    # Sanity: never publish an empty set over a good one.
    if len(result) < 150:
        raise SystemExit(f"Only {len(result)} airports with taxiway labels; expected several hundred. Not publishing.")

    old = set(f[:-5] for f in os.listdir(tdir) if f.endswith(".json") and f != "index.json")
    for key, d in result.items():
        with open(os.path.join(tdir, key + ".json"), "w") as f:
            json.dump(d, f, separators=(",", ":"))
    for gone in old - set(result):
        os.remove(os.path.join(tdir, gone + ".json"))
    index = {"cycle": apd.get("cycle"), "built": datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
             "src": "FAA airport mapping data and FAA airport diagrams (public domain)",
             "apts": {k: v["src"] for k, v in sorted(result.items())}}
    with open(ipath, "w") as f:
        json.dump(index, f, separators=(",", ":"))
    n1 = sum(1 for v in result.values() if v["src"] == "faa-mapping")
    print(f"Wrote {len(result)} airports to {tdir}: {n1} from FAA mapping, {len(result) - n1} from FAA diagrams.")


if __name__ == "__main__":
    main()
