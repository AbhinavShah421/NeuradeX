"""Download NSE CM bhavcopies (EQ series) to /data/bhav/YYYY-MM-DD.json.gz.

Same parsing and filters as backend/app/research/open_movers.py. Re-uses the
backend's Redis cache when a day is already there; skips days already on disk.
Usage: python -m research.bhav_dl 2024-07-01 2026-12-15
"""
import asyncio, csv, gzip, io, json, os, sys, zipfile
from datetime import date, timedelta

import httpx
import redis.asyncio as aioredis

URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
HEAD = {"User-Agent": "Mozilla/5.0", "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
OUT = os.getenv("BHAV_DIR", "/data/bhav")


def parse_rows(rows):
    out = {}
    for row in rows:
        if row.get("SctySrs") != "EQ":
            continue
        try:
            out[row["TckrSymb"].upper()] = {
                "open": float(row["OpnPric"]), "prev_close": float(row["PrvsClsgPric"]),
                "high": float(row["HghPric"]), "low": float(row["LwPric"]),
                "close": float(row["ClsPric"]), "volume": float(row["TtlTradgVol"])}
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def main(a: str, b: str):
    os.makedirs(OUT, exist_ok=True)
    rc = aioredis.Redis(host="redis", decode_responses=True)
    got = miss = cached = fail = 0
    async with httpx.AsyncClient(timeout=30, headers=HEAD, follow_redirects=True) as c:
        d = date.fromisoformat(a)
        while d <= date.fromisoformat(b):
            path = f"{OUT}/{d}.json.gz"
            if d.weekday() < 5 and not os.path.exists(path) and not os.path.exists(path + ".none"):
                data, failed = None, False
                raw = await rc.get(f"research:bhavcopy:v2:{d}")
                if raw:
                    data = json.loads(raw) or None
                    cached += 1 if data else 0
                if data is None:
                    for attempt in range(3):
                        try:
                            r = await c.get(URL.format(ymd=d.strftime("%Y%m%d")))
                            if r.status_code == 200 and r.content.startswith(b"PK"):
                                z = zipfile.ZipFile(io.BytesIO(r.content))
                                data = parse_rows(csv.DictReader(io.TextIOWrapper(
                                    z.open(z.namelist()[0]), encoding="utf-8")))
                            break
                        except Exception as e:
                            if attempt == 2:
                                print(d, "FAIL", type(e).__name__, flush=True); fail += 1; failed = True
                            await asyncio.sleep(3 * (attempt + 1))
                    await asyncio.sleep(0.4)
                if data:
                    with gzip.open(path, "wt") as f:
                        json.dump(data, f)
                    got += 1
                elif not failed:
                    open(path + ".none", "w").close(); miss += 1   # holiday / no file
            d += timedelta(days=1)
    print(f"DONE saved={got} (from redis {cached}) holidays={miss} failed={fail}", flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
