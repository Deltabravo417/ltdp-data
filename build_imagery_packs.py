#!/usr/bin/env python3
"""Builds offline imagery packs for Latest Touchdown Quick Calc, one per state.

For every airport in the runway file it downloads USDA NAIP aerial imagery (public domain,
served by USGS The National Map), stitches one image covering the runways plus a margin,
records its exact position, and writes one pack file per state plus a manifest.

Run on a Mac:
    python3 -m pip install --user pillow
    python3 build_imagery_packs.py --data ../docs/rwy.json --out packs
Options:
    --states CO,UT       only these states (default: all)
    --include-private    also private-use airports (default: public-use only, when the data says)
    --margin-m 600       metres of imagery around the runways (default 600)
    --max-px 4096        largest image side in pixels; big airports drop a zoom level to fit
    --workers 4          parallel downloads (please keep this small; it is a free public server)
    --quality 70         JPEG quality
    --tile-url URL       tile address template with {z} {y} {x} (default: USGS imagery)

Tiles are cached in <out>/tile-cache, so you can stop with Control-C and run again to resume.
Output: <out>/<STATE>.ltdpimg for each state, and <out>/imagery.json listing them.
"""
import argparse, concurrent.futures as cf, datetime, io, json, math, os, ssl, struct, sys, threading, time, urllib.error, urllib.request

try:
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CTX = ssl.create_default_context()

try:
    from PIL import Image
except ImportError:
    sys.exit("This script needs Pillow. Install it with:  python3 -m pip install --user pillow")

USGS = "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}"
MAGIC = b"LTDPIMG1"
TILE = 256
MAX_Z = 16                      # sharpest level USGS serves for this imagery

# ---------- Web Mercator helpers (the same projection MapKit uses) ----------
def lonlat_to_px(lon, lat, z):
    n = TILE * 2 ** z
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y

def px_to_lonlat(x, y, z):
    n = TILE * 2 ** z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat

# ---------- polite tile fetching with an on-disk cache ----------
_lock = threading.Lock()
_stats = {"fetched": 0, "cached": 0, "missing": 0, "failed": 0}

def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "LTDP-imagery-builder/1.0 (offline airport imagery)"})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
        return r.read()

def fetch_tile(url_tpl, cache, z, x, y):
    path = os.path.join(cache, str(z), str(x), f"{y}.jpg")
    if os.path.exists(path):
        with _lock: _stats["cached"] += 1
        return path if os.path.getsize(path) > 0 else None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    url = url_tpl.format(z=z, x=x, y=y)
    no_imagery = False
    for attempt in range(4):
        try:
            data = get(url)
            if not data:
                no_imagery = True
                break
            with open(path, "wb") as f: f.write(data)
            with _lock: _stats["fetched"] += 1
            time.sleep(0.05)
            return path
        except urllib.error.HTTPError as e:
            if e.code == 404:
                no_imagery = True
                break
            time.sleep(2 ** attempt)
        except Exception:
            time.sleep(2 ** attempt)
    if no_imagery:
        open(path, "wb").close()      # the server has no imagery here; don't ask again
        with _lock: _stats["missing"] += 1
    else:
        with _lock: _stats["failed"] += 1   # network trouble; retried on the next run
    return None

def preflight(url_tpl):
    """Download one known tile (KAPA) before starting, and explain any problem plainly."""
    url = url_tpl.format(z=16, x=13626, y=24999)
    try:
        data = get(url, timeout=20)
        if not data:
            raise RuntimeError("the server sent an empty answer")
    except Exception as e:
        reason = getattr(e, "reason", e)
        print("\nCould not download a test image from the imagery server.\n  Error: %s\n" % reason)
        if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(e):
            print("Python on this Mac is missing its security certificates. Fix it with ONE of these, then run again:\n"
                  "  1. In Finder open Applications > Python 3.x and double-click 'Install Certificates.command'\n"
                  "  2. Or type:  python3 -m pip install --user certifi\n")
        else:
            print("Check the internet connection (a VPN or work network can block it) and run again.\n")
        sys.exit(1)
    print("Imagery server check: OK")

# ---------- one image per airport ----------
def airport_box(apt):
    pts = []
    for r in apt["r"]:
        for e in (r[3], r[4]):
            if e[1] is not None and e[2] is not None:
                pts.append((e[2], e[1]))
    if not pts:
        return None
    lons, lats = [p[0] for p in pts], [p[1] for p in pts]
    return min(lons), min(lats), max(lons), max(lats)

def build_airport(apt, args, pool):
    box = airport_box(apt)
    if not box:
        return None
    w, s, e, n = box
    lat_mid = (s + n) / 2
    dlat = args.margin_m / 111320.0
    dlon = args.margin_m / (111320.0 * max(0.2, math.cos(math.radians(lat_mid))))
    w, e, s, n = w - dlon, e + dlon, s - dlat, n + dlat
    z = MAX_Z
    while True:
        x0, y0 = lonlat_to_px(w, n, z)
        x1, y1 = lonlat_to_px(e, s, z)
        if (x1 - x0) <= args.max_px and (y1 - y0) <= args.max_px or z <= 12:
            break
        z -= 1
    tx0, ty0, tx1, ty1 = int(x0 // TILE), int(y0 // TILE), int(x1 // TILE), int(y1 // TILE)
    jobs = {(tx, ty): pool.submit(fetch_tile, args.tile_url, args.cache, z, tx, ty)
            for tx in range(tx0, tx1 + 1) for ty in range(ty0, ty1 + 1)}
    canvas = Image.new("RGB", ((tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE), (60, 64, 70))
    got = 0
    for (tx, ty), fut in jobs.items():
        path = fut.result()
        if not path:
            continue
        try:
            with Image.open(path) as im:
                canvas.paste(im.convert("RGB").resize((TILE, TILE)), ((tx - tx0) * TILE, (ty - ty0) * TILE))
            got += 1
        except Exception:
            pass
    if got < len(jobs) / 2:
        if _stats["failed"]:
            return "retry"                            # downloads failed; leave it for the next run
        return None                                   # mostly no imagery here: skip this airport
    # Crop to the requested box and work out the exact corners of the cropped image.
    cx0, cy0 = int(math.floor(x0)), int(math.floor(y0))
    cx1, cy1 = int(math.ceil(x1)), int(math.ceil(y1))
    img = canvas.crop((cx0 - tx0 * TILE, cy0 - ty0 * TILE, cx1 - tx0 * TILE, cy1 - ty0 * TILE))
    west, north = px_to_lonlat(cx0, cy0, z)
    east, south = px_to_lonlat(cx1, cy1, z)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=args.quality, optimize=True, progressive=True)
    return buf.getvalue(), {"N": round(north, 7), "S": round(south, 7), "W": round(west, 7), "E": round(east, 7),
                            "w": img.width, "h": img.height, "z": z}

# ---------- packs ----------
def write_pack(path, state, items):
    index, blobs, off = {}, [], 0
    for code, (jpg, geo) in sorted(items.items()):
        index[code] = dict(geo, o=off, n=len(jpg))
        blobs.append(jpg)
        off += len(jpg)
    header = json.dumps({"state": state, "built": datetime.date.today().isoformat(),
                         "source": "USDA NAIP via USGS The National Map (public domain)",
                         "airports": index}, separators=(",", ":")).encode()
    with open(path + ".part", "wb") as f:
        f.write(MAGIC)
        f.write(struct.pack("<I", len(header)))
        f.write(header)
        for b in blobs:
            f.write(b)
    os.replace(path + ".part", path)
    return os.path.getsize(path)

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="runway file (rwy.json from the ltdp-data feed)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--states", default="")
    ap.add_argument("--include-private", action="store_true")
    ap.add_argument("--margin-m", type=float, default=600)
    ap.add_argument("--max-px", type=int, default=4096)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--quality", type=int, default=70)
    ap.add_argument("--tile-url", default=USGS)
    args = ap.parse_args()
    args.cache = os.path.join(args.out, "tile-cache")
    os.makedirs(args.cache, exist_ok=True)

    apts = json.load(open(args.data))["apts"]
    wanted = {s.strip().upper() for s in args.states.split(",") if s.strip()}
    by_state = {}
    for code, a in apts.items():
        st = (a.get("s") or "").upper()
        if not st or (wanted and st not in wanted):
            continue
        if not args.include_private and a.get("u") and a["u"] != "PU":
            continue
        by_state.setdefault(st, []).append(code)

    manifest_path = os.path.join(args.out, "imagery.json")
    manifest = json.load(open(manifest_path)) if os.path.exists(manifest_path) else {"states": {}}
    total = sum(len(v) for v in by_state.values())
    print(f"{total} airports in {len(by_state)} state{'s' if len(by_state) != 1 else ''}. "
          "Downloads are kept, so you can press Control-C and run the same command again to resume.")
    preflight(args.tile_url)
    retry_states = []
    done = 0
    started = time.time()
    with cf.ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as pool:
        for st in sorted(by_state):
            items = {}
            for code in sorted(by_state[st]):
                res = build_airport(apts[code], args, pool)
                if res == "retry":
                    if st not in retry_states: retry_states.append(st)
                elif res:
                    items[code] = res
                done += 1
                if done % 5 == 0 or done == total or done == 1:
                    rate = done / max(1, time.time() - started)
                    left = (total - done) / max(rate, 0.01) / 60
                    print(f"  {done}/{total} airports · {st} · tiles fetched {_stats['fetched']}, cached {_stats['cached']}, "
                          f"no imagery {_stats['missing']}, failed {_stats['failed']} · about {left:.0f} min left", flush=True)
            if not items:
                print(f"{st}: no imagery, skipped")
                continue
            size = write_pack(os.path.join(args.out, f"{st}.ltdpimg"), st, items)
            manifest["states"][st] = {"file": f"{st}.ltdpimg", "bytes": size, "airports": len(items),
                                      "built": datetime.date.today().isoformat()}
            manifest["built"] = datetime.date.today().isoformat()
            with open(manifest_path, "w") as f:
                json.dump(manifest, f, indent=1, sort_keys=True)
            print(f"{st}: {len(items)} airports, {size / 1e6:.1f} MB")
    if _stats["failed"]:
        print(f"\n{_stats['failed']} downloads failed ({', '.join(retry_states) or 'some states'}). "
              "Run the same command again to fill them in before uploading.")
    else:
        print("Done. Upload the .ltdpimg files to a GitHub release and imagery.json to docs/ (see README).")

if __name__ == "__main__":
    main()
