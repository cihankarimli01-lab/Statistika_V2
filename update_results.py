#!/usr/bin/env python3
"""
docs/data/*.json-daki oyunlar ucun bitmis oyunlarin HT/FT hesabini ve bas vermis saati
Flashscore oyun sehifesinden oxuyub JSON-a yazir.

Isletmek:
    python update_results.py
"""
import glob
import json
import re
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BAKU = ZoneInfo("Asia/Baku")
MAX_PAGES = 200          # bir run-da en cox nece oyun sehifesi
FINISH_AFTER_MIN = 130   # oyun basladiqdan sonra bu qeder deqiqe kecmeyibse yoxlama
MAX_TRIES = 8            # bu qeder yoxlamadan sonra vaz kec (tarixi kecmis oyunlar ucun)

INFO_JS = """
() => {
  const q = (s) => { const e = document.querySelector(s); return e ? e.textContent.trim() : ''; };
  return {
    wrapper: q("[class*='detailScore__wrapper']"),
    status: q("[class*='detailScore__status']"),
    start: q("[class*='duelParticipant__startTime']"),
    body: document.body.innerText.slice(0, 20000),
    title: document.title
  };
}
"""


def parse_match(info):
    """Oyun sehifesinden oxunan xam melumati -> {start_time, status, ft, ht, done}"""
    out = {"start_time": "", "status": "", "ft": "", "ht": "", "done": False}
    body = info.get("body") or ""
    st = re.search(r"(\d{1,2})[.](\d{1,2})[.](\d{4})\s+(\d{1,2}):(\d{2})",
                   (info.get("start") or "") + " " + body)
    if st:
        out["start_time"] = f"{int(st.group(4)):02d}:{st.group(5)}"

    status = (info.get("status") or "").strip()
    if not status:
        m = re.search(r"\b(Finished|After Extra Time|After Penalties|Postponed|Cancelled|Abandoned)\b", body)
        status = m.group(1) if m else ""
    low = status.lower()
    out["status"] = status
    finished = low.startswith("finished") or low.startswith("after") or low in ("ft", "aet", "pen")
    if finished:
        nums = re.findall(r"\d+", info.get("wrapper") or "")
        if len(nums) >= 2:
            out["ft"] = f"{nums[0]}-{nums[1]}"
        else:
            t = re.search(r"(\d+)\s*[:-]\s*(\d+)", info.get("title") or "")
            if t:
                out["ft"] = f"{t.group(1)}-{t.group(2)}"
        h = re.search(r"1st\s*half\s*(\d+)\s*[-:]\s*(\d+)", body, re.I)
        if h:
            out["ht"] = f"{h.group(1)}-{h.group(2)}"
        out["done"] = bool(out["ft"])
    return out


def due(row, now):
    """Bu setrin neticesini indi yoxlamaq lazimdirmi?"""
    if row.get("ft") or str(row.get("status", "")).lower() in ("postponed", "cancelled", "abandoned"):
        return False
    if not row.get("link"):
        return False
    try:
        day = date.fromisoformat(row.get("tarix", ""))
    except ValueError:
        return False
    today = now.date()
    if day > today:
        return False
    if day < today:
        return int(row.get("yoxla") or 0) < MAX_TRIES
    m = re.match(r"(\d{1,2}):(\d{2})", row.get("vaxt") or "")
    if not m:
        return True  # bu gun, saat yoxdur -> artiq baslayib
    start = datetime(day.year, day.month, day.day, int(m.group(1)), int(m.group(2)), tzinfo=BAKU)
    return now >= start + timedelta(minutes=FINISH_AFTER_MIN)


def apply(row, info, today):
    if row.get("tarix", "") < today.isoformat():
        row["yoxla"] = int(row.get("yoxla") or 0) + 1
    if info["start_time"] and not row.get("vaxt"):
        row["vaxt"] = info["start_time"]
    low = info["status"].lower()
    if low in ("postponed", "cancelled", "abandoned"):
        row["status"] = info["status"]
    elif info["done"]:
        row["status"] = "FT"
        row["ft"] = info["ft"]
        if info["ht"]:
            row["ht"] = info["ht"]


def main():
    now = datetime.now(BAKU)
    files = sorted(glob.glob("docs/data/2*.json"))[-8:]
    data, todo = {}, []
    for fn in files:
        try:
            with open(fn, encoding="utf-8") as f:
                rows = json.load(f)
        except Exception:
            continue
        data[fn] = rows
        todo += [(fn, r) for r in rows if due(r, now)]
    if not todo:
        print("Yenilenecek netice yoxdur.")
        return 0
    print(f"Yoxlanacaq setir: {len(todo)}")

    from playwright.sync_api import sync_playwright
    cache, changed, shown = {}, set(), 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="en-GB", timezone_id="Asia/Baku", viewport={"width": 1200, "height": 900})
        ctx.route("**/*.{png,jpg,jpeg,gif,svg,webp,woff,woff2}", lambda r: r.abort())
        page = ctx.new_page()
        for fn, row in todo:
            link = row["link"]
            if link not in cache:
                if len(cache) >= MAX_PAGES:
                    continue
                try:
                    page.goto(link, wait_until="domcontentloaded", timeout=60000)
                    try:
                        page.locator("#onetrust-accept-btn-handler").click(timeout=2000)
                    except Exception:
                        pass
                    try:
                        page.wait_for_selector("[class*='detailScore__wrapper']", timeout=15000)
                    except Exception:
                        pass
                    page.wait_for_timeout(1000)
                    raw = page.evaluate(INFO_JS)
                    cache[link] = parse_match(raw)
                    if shown < 3:
                        shown += 1
                        print(f"[diaq] {link}\n   wrapper={raw['wrapper']!r} status={raw['status']!r} "
                              f"start={raw['start']!r}\n   -> {cache[link]}")
                except Exception as e:
                    print(f"xeta {link}: {e}")
                    cache[link] = None
            info = cache.get(link)
            if info:
                before = (row.get("ft"), row.get("vaxt"), row.get("status"), row.get("yoxla"))
                apply(row, info, now.date())
                if before != (row.get("ft"), row.get("vaxt"), row.get("status"), row.get("yoxla")):
                    changed.add(fn)
        browser.close()

    for fn in changed:
        with open(fn, "w", encoding="utf-8") as f:
            json.dump(data[fn], f, ensure_ascii=False)
    done = sum(1 for v in cache.values() if v and v["done"])
    print(f"Bitmis oyun neticesi tapildi: {done} / {len(cache)} sehife. Yenilenen fayl: {len(changed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
