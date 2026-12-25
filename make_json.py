import csv, glob, json, os, re, unicodedata

KEEP = ("ht", "ft", "status", "yoxla")


def fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s.casefold()).strip()


def load_excludes(path="exclude.txt"):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                t = line.strip()
                if t and not t.startswith("#"):
                    out.append(fold(t))
    except Exception:
        pass
    return out


EXCL = load_excludes()


def excluded(row):
    n = fold(row.get("liqa", ""))
    return any(e in n for e in EXCL)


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

# exclude.txt-deki liqalari artiq yazilmis butun gunlerden de sil
if EXCL:
    for p in glob.glob("docs/data/2*.json"):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        kept = [r for r in data if not excluded(r)]
        if len(kept) != len(data):
            with open(p, "w", encoding="utf-8") as f:
                json.dump(kept, f, ensure_ascii=False)
            print(f"{p}: {len(data) - len(kept)} setir exclude.txt ile silindi")

dates = sorted(re.search(r"(\d{4}-\d{2}-\d{2})", p).group(1) for p in glob.glob("docs/data/2*.json"))
with open("docs/data/index.json", "w") as o:
    json.dump(dates, o)
