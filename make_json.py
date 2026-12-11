import csv, glob, json, os, re

KEEP = ("ht", "ft", "status", "yoxla")
os.makedirs("docs/data", exist_ok=True)
for fn in glob.glob("top_reqib_*.csv"):
    d = re.search(r"(\d{4}-\d{2}-\d{2})", fn).group(1)
    path = f"docs/data/{d}.json"
    with open(fn, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    old = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                old = {(r.get("komanda"), r.get("oyun")): r for r in json.load(f)}
        except Exception:
            old = {}
    for r in rows:
        try:
            r["detal"] = json.loads(r.get("detal") or "[]")
        except Exception:
            r["detal"] = []
        o = old.get((r.get("komanda"), r.get("oyun")))
        if o:
            for k in KEEP:
                if o.get(k):
                    r[k] = o[k]
            if o.get("vaxt") and not r.get("vaxt"):
                r["vaxt"] = o["vaxt"]
    with open(path, "w", encoding="utf-8") as o:
        json.dump(rows, o, ensure_ascii=False)
dates = sorted(re.search(r"(\d{4}-\d{2}-\d{2})", p).group(1) for p in glob.glob("docs/data/2*.json"))
with open("docs/data/index.json", "w") as o:
    json.dump(dates, o)
