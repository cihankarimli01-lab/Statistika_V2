#!/usr/bin/env python3
"""
Flashscore: sabahki oyunlarda komandanin novbeti oyunlarinda liqanin ilk yerleri ile
ardicil oynamasini tapir -> CSV + ekran

Isletmek:
    python sabah_top_reqib.py --days 0 --top 4 --next 4 --core 3
"""
import argparse
import asyncio
import csv
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright, TimeoutError as PWTimeout

BASE = "https://www.flashscore.com"

# ---- selektorlar (deyiserse burdan duzelt) ----
SEL = {
    "match": "div.event__match",
    "league_header": "div[class*='headerLeague__wrapper'], div.event__header",
    "league_link": "a[class*='headerLeague__title'], a.event__title",
    "league_cat": "[class*='headerLeague__category-text'], .event__title--type",
    "league_name": "[class*='headerLeague__title-text'], .event__title--name",
    "home": "[class*='event__homeParticipant'], .event__participant--home",
    "away": "[class*='event__awayParticipant'], .event__participant--away",
    "time": ".event__time",
    "row": ".ui-table__row",
    "rank": "[class*='tableCellRank']",
    "team": "[class*='tableCellParticipant__name']",
}


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def fold(s: str) -> str:
    """Boyuk/kicik herf ve aksent (i, I, i-noqte) ferqini aradan qaldirir."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s.casefold()).strip()


def load_excludes(path="exclude.txt"):
    """exclude.txt: her setir bir soz; '#' ile baslayanlar serhdir."""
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


def is_excluded(name, url, excludes):
    n, u = fold(name), fold(url or "")
    return any(e in n or e in u for e in excludes)


def parse_dm(t: str):
    """'08.12. 18:00' -> (12, 8) ; tapilmasa None"""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.", t or "")
    return (int(m.group(2)), int(m.group(1))) if m else None


def build_table(rows):
    """rows: [[rank_text, team, pts_text, vals, tablo_indeksi], ...] -> (yerler, xallar, qruplar)
    Bir sehifede bir nece cedvel (qrup/merhele) ola biler: yer sirasi yeniden 1-den baslayanda
    yeni qrup sayilir. Her komanda yalniz ILK rastlandigi cedvelde (esas cedvel) qeyd olunur."""
    table, pts, grp = {}, {}, {}
    g, prev_rank, prev_ti = 0, None, None
    for row in rows:
        rank, team, ptxt, vals = row[0], row[1], row[2], row[3]
        ti = row[4] if len(row) > 4 else 0
        m = re.match(r"(\d+)", rank)
        if not m:
            continue
        r = int(m.group(1))
        if prev_rank is not None and (ti != prev_ti or r < prev_rank):
            g += 1
        prev_rank, prev_ti = r, ti
        key = norm(team)
        if key in table:  # komanda artiq esas cedvelde var
            continue
        table[key] = r
        grp[key] = g
        p = None
        if re.fullmatch(r"-?\d+", (ptxt or "").strip()):
            p = int(ptxt.strip())
        else:
            nums = [v.strip() for v in (vals or []) if re.fullmatch(r"-?\d+", v.strip())]
            if nums:
                p = int(nums[-1])
        if p is not None:
            pts[key] = p
    return table, pts, grp


def place_if_win(pts, team_key, grp=None):
    """Komanda 3 xal qazansa oz cedvelinde (qrupunda) nece-ci yere gelecek (beraber xalda araliq)."""
    p = pts.get(team_key)
    if p is None:
        return ""
    new = p + 3
    g = (grp or {}).get(team_key)
    others = [v for k, v in pts.items()
              if k != team_key and (grp is None or grp.get(k) == g)]
    best = 1 + sum(1 for v in others if v > new)
    worst = best + sum(1 for v in others if v == new)
    size = len(others) + 1
    best, worst = min(best, size), min(worst, size)
    return str(best) if best == worst else f"{best}-{worst}"


def parse_htft(res):
    """HT/FT cedvelinden {komanda: (W/L sayi, L/W sayi, oyun sayi)} ve diaqnostika metni.
    W/L = fasilede onde olub oyunu uduzub; L/W = fasilede geride olub oyunu qazanib."""
    hdr = [re.sub(r"\s+", "", (h or "")).upper().replace("\\", "/") for h in res.get("hdr", [])]
    hdr = [h.replace("1", "W").replace("X", "D").replace("2", "L") if re.fullmatch(r"[1X2]/[1X2]", h) else h
           for h in hdr]
    cols = []
    first = next((i for i, h in enumerate(hdr) if re.fullmatch(r"[WDL]/[WDL]", h)), None)
    if first is not None:
        cols = [h for h in hdr[first:] if re.fullmatch(r"[WDL]/[WDL]", h)]
    out = {}
    for row in res.get("rows", []):
        key = norm(row[0])
        vals = [v for v in row[1] if re.fullmatch(r"\d+", v.strip())]
        if key in out or not vals:
            continue
        nums = [int(v) for v in vals]
        if cols and len(nums) >= len(cols):
            base = len(nums) - len(cols)
            wl = nums[base + cols.index("W/L")] if "W/L" in cols else None
            lw = nums[base + cols.index("L/W")] if "L/W" in cols else None
            mp = nums[0] if base > 0 else None
        elif len(nums) >= 9:  # basliq oxunmadi: son 9 xana WW WD WL DW DD DL LW LD LL
            wl, lw = nums[-7], nums[-3]
            mp = nums[-10] if len(nums) >= 10 else None
        else:
            continue
        if wl is not None and lw is not None:
            out[key] = (wl, lw, mp)
    sample = next(iter(out.items()), None)
    dbg = f"basliq={res.get('hdr', [])[:14]} sutunlar={cols} komanda={len(out)} numune={sample}"
    return out, dbg


# ------------------------------------------------------------------
def date_part(t: str) -> str:
    m = re.search(r"\d{1,2}\.\d{1,2}\.", t or "")
    return m.group(0) if m else ""


def analyse(day_matches, standings, pts, grp, htft, fixtures, target_date, top_n, next_n, min_hits=1, allow_gap=False, core_n=3):
    """Her sabahki oyun ucun her iki komandanin sonraki next_n oyununa baxir."""
    def is_after(dm):
        # ili tap: tarix bugunden evveldirse, gelecek ile aiddir
        try:
            d = datetime(target_date.year, dm[0], dm[1]).date()
        except ValueError:
            return True
        if d < target_date.date():
            return True
        return d > target_date.date()

    # Siyahi xronoloji sirayadadir. Evvelindeki bugunku (ve evvelki) tarixli oyunlari at;
    # qalan HER SEY (tarixsiz olanlar da) novbeti oyunlardir.
    start = 0
    while start < len(fixtures):
        dm = parse_dm(fixtures[start]["time"])
        if dm is not None and not is_after(dm):
            start += 1
        else:
            break
    rest = fixtures[start:]

    def rk(opp, team_key):
        """Reqibin yeri; yalniz komanda ile eyni cedvel/qrupdadirsa."""
        r = standings.get(norm(opp))
        if r is None:
            return None
        gt, go = grp.get(team_key), grp.get(norm(opp))
        return r if (gt is None or go is None or gt == go) else None

    def upcoming(team, cur):
        res = []
        for f in rest:
            # bugunku oyunun ozunu say(ma)
            if norm(f["home"]) == norm(cur["home"]) and norm(f["away"]) == norm(cur["away"]):
                continue
            if norm(f["home"]) == team:
                res.append((f["time"], "ev", f["away"]))
            elif norm(f["away"]) == team:
                res.append((f["time"], "qonaq", f["home"]))
            if len(res) == next_n:
                break
        return res

    hits = []
    for m in day_matches:
        for side in ("home", "away"):
            team = m[side]
            nxt = upcoming(norm(team), m)
            tops = []
            ranks = set()
            seq = []
            tkey = norm(team)
            opp_today = m["away"] if side == "home" else m["home"]
            detal = [{"opp": o, "rank": rk(o, tkey), "ha": h2, "date": date_part(w2) or "?"}
                     for w2, h2, o in nxt]
            for when, ha, opp in nxt:
                rank = rk(opp, tkey)
                if rank and rank <= top_n:
                    tops.append(f"{opp} ({rank}-ci yer, {ha}, {when})")
                    ranks.add(rank)
                    seq.append(str(rank))
                else:
                    seq.append("-")
            count = len(ranks)  # nece ferqli top komanda ile oynayacaq (rankin sirasi vacib deyil)
            # top oyunlar bugunku oyundan SONRAKI ILK oyundan baslamali ve ardicil olmalidir
            # (1,2,3 / 1,2,- / 1,-,-  olar; -,2,3 / -,-,3 / 1,-,3  olmaz)
            pos = [k for k, x in enumerate(seq) if x != "-"]
            prefix_ok = pos == list(range(len(pos)))
            if not allow_gap and not prefix_ok:
                continue
            # en azi bir reqib ilk core_n yerden olmalidir (yalniz 4-cu yerle oynayan komanda verilmir)
            if ranks and min(ranks) > core_n:
                continue
            if count >= min_hits:
                hf_t, hf_o = htft.get(tkey), htft.get(norm(opp_today))
                hits.append({
                    "liqa": m["league"],
                    "vaxt": m["time"],
                    "oyun": f"{m['home']} - {m['away']}",
                    "komanda": team,
                    "komandanin_yeri": standings.get(norm(team), ""),
                    "reqib": opp_today,
                    "reqib_yeri": rk(opp_today, tkey) or "",
                    "reqib_xal": pts.get(norm(opp_today), ""),
                    "wl": hf_t[0] if hf_t else "",
                    "lw": hf_t[1] if hf_t else "",
                    "reqib_wl": hf_o[0] if hf_o else "",
                    "reqib_lw": hf_o[1] if hf_o else "",
                    "tarix": target_date.strftime("%Y-%m-%d"),
                    "link": (BASE + m.get("link", "")) if m.get("link", "").startswith("/") else m.get("link", ""),
                    "xal": pts.get(norm(team), ""),
                    "qalib_yer": place_if_win(pts, norm(team), grp),
                    "uygunluq": f"{count} / {next_n}",
                    "say": count,
                    "novbeti_oyunlarin_yeri": ",".join(seq),
                    "novbeti_top_reqib": " | ".join(tops),
                    "detal": json.dumps(detal, ensure_ascii=False),
                })
    return hits


BLOCK_ADS = ("googletag", "doubleclick", "google-analytics", "googlesyndication", "adservice",
             "amazon-adsystem", "criteo", "taboola", "outbrain", "facebook.net", "hotjar", "scorecardresearch")


async def accept_cookies(page):
    try:
        loc = page.locator("#onetrust-accept-btn-handler")
        if await loc.count():
            await loc.first.click(timeout=2000)
    except Exception:
        pass


async def goto(page, url, wait_sel):
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await accept_cookies(page)
    try:
        await page.wait_for_selector(wait_sel, timeout=15000)
    except PWTimeout:
        return False
    await page.wait_for_timeout(300)
    return True


async def settle(page, max_rounds=12, pause=1200):
    """Lazy-load olan siyahini tam yuklemek ucun asagi surusdur, say sabitlesene qeder gozle."""
    prev, stable = -1, 0
    for _ in range(max_rounds):
        cnt = await page.locator(SEL["match"]).count()
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(pause)
        stable = stable + 1 if cnt == prev else 0
        if stable >= 2:
            break
        prev = cnt
    await page.evaluate("window.scrollTo(0, 0)")


EXPAND_JS = """
() => {
  let n = 0;
  document.querySelectorAll('button, a, span, div, p').forEach(el => {
    if (el.childElementCount === 0 && /^\\s*display\\s+matches/i.test(el.textContent || '')) {
      if (el.dataset.dmClicked) return;
      el.dataset.dmClicked = '1';
      el.click();
      n++;
    }
  });
  return n;
}
"""


async def expand_collapsed(page, max_rounds=4):
    """Bagli liqalarda 'Display matches (N)' duymesini bir defe bas ki oyunlar acilsin."""
    total = 0
    for _ in range(max_rounds):
        n = await page.evaluate(EXPAND_JS)
        total += n
        if n == 0:
            break
        await page.wait_for_timeout(1500)
    return total


DAY_JS = """
(sel) => {
  const out = [];
  const seen = new Set();
  let league = null, curInfo = null, nHeaders = 0, nNoLink = 0;
  const noLinkNames = [];
  const infos = [];
  const pickLink = (el) => {
    const as = el.querySelectorAll("a[href^='/football/']");
    for (const a of as) {
      const segs = a.getAttribute('href').split('/').filter(Boolean);
      if (segs.length >= 3) return a;
    }
    const old = el.querySelector(sel.league_link);
    return old;
  };
  const nodes = document.body.querySelectorAll(sel.league_header + ', ' + sel.match);
  nodes.forEach(n => {
    if (n.matches(sel.league_header)) {
      nHeaders++;
      const a = pickLink(n);
      const cat = n.querySelector(sel.league_cat);
      const nm = n.querySelector(sel.league_name);
      let name = ((cat ? cat.textContent : '') + ' ' + (nm ? nm.textContent : '')).trim();
      if (!name) name = (a ? a.textContent : n.textContent).trim().slice(0, 60);
      league = { url: a ? a.getAttribute('href') : null, name: name };
      curInfo = { name: name, url: league.url, count: 0 };
      infos.push(curInfo);
      if (!league.url) { nNoLink++; if (noLinkNames.length < 15) noLinkNames.push(name); }
    } else if (league) {
      const h = n.querySelector(sel.home), w = n.querySelector(sel.away),
            t = n.querySelector(sel.time), lk = n.querySelector("a[href*='/match/']");
      if (h && w) {
        const key = (n.id || '') + '|' + h.textContent.trim() + '|' + w.textContent.trim();
        if (!seen.has(key)) {
          seen.add(key);
          if (curInfo) curInfo.count++;
          out.push({
            league_url: league.url, league: league.name,
            home: h.textContent.trim(), away: w.textContent.trim(),
            time: (t && t.textContent.trim()) || ((n.textContent.match(/[0-9]{1,2}:[0-9]{2}/) || [''])[0]), id: n.id || '',
            link: lk ? lk.getAttribute('href') : ''
          });
        }
      }
    }
  });
  return { matches: out, headers: nHeaders, nolink: nNoLink, nolink_names: noLinkNames, infos: infos };
}
"""


async def get_day_matches(page, days_ahead):
    """Ana sehifeden secilen gunun butun oyunlarini liqa ile birlikde cekir."""
    await page.goto(BASE + "/football/", wait_until="domcontentloaded", timeout=60000)
    await accept_cookies(page)
    await page.wait_for_selector(SEL["match"], timeout=30000)
    c0 = await page.locator(SEL["match"]).count()

    # bezen sehife yalniz LIVE oyunlari gosterir: ALL tabini sec
    try:
        await page.get_by_text("ALL", exact=True).first.click(timeout=3000)
        await page.wait_for_timeout(1500)
    except Exception:
        pass

    # bu gun ucun: sabah -> bu gun kecidi tam (taze) siyahi yukleyir
    if days_ahead == 0:
        try:
            await page.locator("button[data-day-picker-arrow='next']").click()
            await page.wait_for_timeout(2500)
            await page.locator("button[data-day-picker-arrow='prev']").click()
            await page.wait_for_timeout(2500)
            await page.wait_for_selector(SEL["match"], timeout=30000)
        except Exception:
            pass

    for _ in range(days_ahead):
        await page.locator("button[data-day-picker-arrow='next']").click()
        await page.wait_for_timeout(2500)
        await page.wait_for_selector(SEL["match"], timeout=30000)
    opened = await expand_collapsed(page)
    c1 = await page.locator(SEL["match"]).count()
    await settle(page)
    opened += await expand_collapsed(page)
    await settle(page, 4)
    c2 = await page.locator(SEL["match"]).count()
    print(f"[diaq] oyun sayi: ilk={c0}, acmadan sonra={c1}, sonda={c2}, acilan bagli liqa={opened}")

    res = await page.evaluate(DAY_JS, SEL)
    print(f"[diaq] liqa basliqlari: {res['headers']}, linki tapilmayan: {res['nolink']}, oyun: {len(res['matches'])}")
    if res["nolink_names"]:
        print("[diaq] linki tapilmayan liqalar:", res["nolink_names"])
    for k, inf in enumerate(res["infos"], 1):
        print(f"[diaq] B{k}: {inf['name']} | {inf['url']} | oyun:{inf['count']}")
    return res["matches"]


STAND_JS = """(sel) => {
   const tables = [...document.querySelectorAll('.ui-table')];
   return [...document.querySelectorAll(sel.row)].map(r => {
      const a = r.querySelector(sel.rank), b = r.querySelector(sel.team);
      if (!(a && b)) return null;
      const p = r.querySelector("[class*='table__cell--points']");
      const vals = [...r.querySelectorAll("[class*='table__cell--value']")].map(x => x.textContent.trim());
      const t = r.closest('.ui-table');
      return [a.textContent.trim(), b.textContent.trim(), p ? p.textContent.trim() : '', vals, t ? tables.indexOf(t) : 0];
   }).filter(Boolean);
}"""

FIX_JS = """(sel) => [...document.querySelectorAll(sel.match)].map(n => {
      const h = n.querySelector(sel.home), w = n.querySelector(sel.away),
            t = n.querySelector(sel.time);
      return h && w ? {home: h.textContent.trim(), away: w.textContent.trim(),
                       raw: n.textContent.trim().replace(/\\s+/g, ' ').slice(0, 90),
                       time: (t && t.textContent.trim()) || ((n.textContent.match(/[0-9]{1,2}[.][0-9]{1,2}[.]/) || [''])[0])} : null;
   }).filter(Boolean)"""


HTFT_JS = """(sel) => {
   const hdr = [...document.querySelectorAll('.ui-table__header *')]
      .filter(e => e.childElementCount === 0).map(e => e.textContent.trim()).filter(Boolean);
   const rows = [...document.querySelectorAll(sel.row)].map(r => {
      const b = r.querySelector(sel.team);
      if (!b) return null;
      const vals = [...r.querySelectorAll("[class*='table__cell--value']")].map(x => x.textContent.trim());
      return [b.textContent.trim(), vals];
   }).filter(Boolean);
   return {hdr: hdr, rows: rows};
}"""


async def get_htft(page):
    """Cedvel sehifesinde 'HT/FT' tabina kecib W/L ve L/W saylarini oxuyur."""
    try:
        tab = page.get_by_text("HT/FT", exact=True)
        if not await tab.count():
            return {}, "HT/FT tabi tapilmadi"
        await tab.first.click(timeout=3000)
        await page.wait_for_timeout(1200)
        res = await page.evaluate(HTFT_JS, SEL)
        return parse_htft(res)
    except Exception as e:
        return {}, f"xeta: {e}"


async def get_standings(page, league_url):
    url = BASE + league_url.rstrip("/") + "/standings/"
    if not await goto(page, url, SEL["row"]):
        return {}, {}, {}, {}, ""
    rows = await page.evaluate(STAND_JS, SEL)
    table, pts, grp = build_table(rows)
    htft, dbg = await get_htft(page) if table else ({}, "")
    return table, pts, grp, htft, dbg


async def more_fixtures(page, want=90, clicks=3):
    """Siyahi qisadirsa (4 oyun ireli baxmaq ucun) 'Show more matches' duymesini bas."""
    for _ in range(clicks):
        n = await page.locator(SEL["match"]).count()
        if n >= want:
            break
        btn = page.locator("a:has-text('Show more matches'), button:has-text('Show more matches')")
        if not await btn.count():
            break
        try:
            await btn.first.click(timeout=2000)
        except Exception:
            break
        await page.wait_for_timeout(700)


async def get_fixtures(page, league_url):
    url = BASE + league_url.rstrip("/") + "/fixtures/"
    if not await goto(page, url, SEL["match"]):
        return []
    await more_fixtures(page)
    await settle(page, 3, 500)
    return await page.evaluate(FIX_JS, SEL)


async def fetch_league(pool, lurl, deadline):
    """Bir liqanin cedvel + fixtures melumatini ceker (paralel isleyen sehifelerden biri ile)."""
    if time.monotonic() > deadline:
        return None
    page = await pool.get()
    try:
        standings, pts, grp, htft, dbg = await get_standings(page, lurl)
        fixtures = await get_fixtures(page, lurl) if standings else []
        return standings, pts, grp, htft, fixtures, dbg
    except Exception as e:
        return ("ERR", str(e))
    finally:
        pool.put_nowait(page)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def plan_days(args):
    """--auto: blok (bu gun + sonraki gunler) bitene qeder yalniz catismayan gunleri skan et;
    blok bitibse yeni blok baslat."""
    if not args.auto:
        return [args.days]
    today = datetime.now(ZoneInfo("Asia/Baku")).date()
    have = set(load_json("docs/data/index.json", []))
    meta = load_json("docs/data/block.json", None)
    if meta and meta.get("end") and today.isoformat() <= meta["end"]:
        start = date.fromisoformat(meta["start"])
        end = date.fromisoformat(meta["end"])
    else:
        start = today
        end = today + timedelta(days=args.block - 1)
        os.makedirs("docs/data", exist_ok=True)
        with open("docs/data/block.json", "w", encoding="utf-8") as f:
            json.dump({"start": start.isoformat(), "end": end.isoformat()}, f)
    offsets = []
    d = max(start, today)
    while d <= end:
        if d.isoformat() not in have:
            offsets.append((d - today).days)
        d += timedelta(days=1)
    return offsets


FIELDS = ["tarix", "uygunluq", "liqa", "vaxt", "oyun", "komanda", "komandanin_yeri", "xal", "qalib_yer",
          "reqib", "reqib_yeri", "reqib_xal", "wl", "lw", "reqib_wl", "reqib_lw",
          "novbeti_oyunlarin_yeri", "novbeti_top_reqib", "detal", "link"]


def write_and_print(target, all_hits):
    all_hits.sort(key=lambda h: (-h["say"], h["liqa"], h["vaxt"]))
    fn = f"top_reqib_{target:%Y-%m-%d}.csv"
    with open(fn, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(all_hits)
    print("\n=== NETICE ===")
    last = None
    for h in all_hits:
        if h["uygunluq"] != last:
            last = h["uygunluq"]
            print(f"\n--- {last} top komanda ile ({target:%Y-%m-%d}) ---")
        print(f"{h['tarix']} | {h['liqa']} | {h['vaxt']} | {h['oyun']}\n   -> {h['komanda']} "
              f"({h['komandanin_yeri']}, xal {h['xal']}, qalib olsa {h['qalib_yer']}): "
              f"yerler [{h['novbeti_oyunlarin_yeri']}] {h['novbeti_top_reqib']}")
    print(f"\nCemi {len(all_hits)} uygun. Fayl: {fn}")


async def run(args, offsets):
    t0 = time.monotonic()
    deadline = t0 + args.max_minutes * 60
    cache = {}
    excludes = load_excludes()
    if excludes:
        print(f"exclude.txt: {len(excludes)} soz: {excludes}")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not args.show)
        ctx = await browser.new_context(
            locale="en-GB",
            timezone_id="Asia/Baku",
            viewport={"width": 1400, "height": 900},
        )

        async def route(r):
            u = r.request.url
            if r.request.resource_type in ("image", "media", "font") or any(b in u for b in BLOCK_ADS):
                await r.abort()
            else:
                await r.continue_()

        await ctx.route("**/*", route)
        main_page = await ctx.new_page()
        pool = asyncio.Queue()
        for _ in range(max(1, args.workers)):
            pool.put_nowait(await ctx.new_page())

        for off in offsets:
            if time.monotonic() > deadline:
                print("[vaxt limiti] qalan gunler novbeti run-a qaldi.")
                break
            target = datetime.now(ZoneInfo("Asia/Baku")) + timedelta(days=off)
            print(f"\n########## {target:%Y-%m-%d} (ofset {off}) | kecen vaxt: {(time.monotonic() - t0) / 60:.1f} dq ##########")
            try:
                matches = await get_day_matches(main_page, off)
            except Exception as e:
                print(f"[xeta] gun siyahisi oxunmadi: {e}")
                continue
            print(f"{target:%d.%m.%Y}: {len(matches)} oyun tapildi")

            leagues, dropped = {}, 0
            for m in matches:
                if m["league_url"]:
                    leagues.setdefault(m["league_url"], []).append(m)
                else:
                    dropped += 1
            skipped = [u for u, ms_ in leagues.items() if is_excluded(ms_[0]["league"], u, excludes)]
            for u in skipped:
                del leagues[u]
            print(f"{len(leagues)} liqa (linki olmadigi ucun atilan oyun: {dropped}; exclude.txt ile cixarilan liqa: {len(skipped)})")

            for lurl in leagues:
                if lurl not in cache:
                    cache[lurl] = asyncio.create_task(fetch_league(pool, lurl, deadline))
            results = {lurl: await cache[lurl] for lurl in leagues}
            if any(r is None for r in results.values()):
                print("[vaxt limiti] bu gun tam deyil, yazilmadi (novbeti run davam edecek).")
                break

            all_hits, undated_shown, htft_shown = [], 0, 0
            for i, (lurl, ms) in enumerate(leagues.items(), 1):
                name = ms[0]["league"]
                r = results[lurl]
                if r and r[0] == "ERR":
                    print(f"[{i}/{len(leagues)}] {name} ... xeta: {r[1]}")
                    continue
                standings, pts, grp, htft, fixtures, hdbg = r
                if not standings:
                    print(f"[{i}/{len(leagues)}] {name} ... cedvel yoxdur (kubok/turnir?) - kecildi")
                    continue
                dated = sum(1 for f in fixtures if parse_dm(f["time"]))
                ngrp = len(set(grp.values()))
                line = (f"[{i}/{len(leagues)}] {name} ... [cedvel:{len(standings)} komanda, qrup:{ngrp}, xal:{len(pts)}, "
                        f"fixtures:{len(fixtures)}, tarixli:{dated}, htft:{len(htft)}] ")
                if hdbg and htft_shown < 3:
                    htft_shown += 1
                    line += f"\n   [diaq] HT/FT: {hdbg}\n   "
                if dated < len(fixtures) and undated_shown < 2:
                    undated_shown += 1
                    smp = [f.get("raw", "") for f in fixtures if not parse_dm(f["time"])][:3]
                    line += f"\n   [diaq] tarixsiz numune: {smp}\n   "
                hits = analyse(ms, standings, pts, grp, htft, fixtures, target, args.top, args.next, args.min_hits, args.gap, args.core)
                all_hits += hits
                print(line + f"{len(hits)} uygun")
            write_and_print(target, all_hits)

        await browser.close()
    print(f"\nCemi vaxt: {(time.monotonic() - t0) / 60:.1f} deqiqe")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1, help="0=bu gun, 1=sabah")
    ap.add_argument("--auto", action="store_true",
                    help="blok (bu gun + sonraki gunler) bitene qeder yalniz catismayan gunleri skan et")
    ap.add_argument("--block", type=int, default=3, help="--auto zamani blokun gun sayi (default 3)")
    ap.add_argument("--workers", type=int, default=4, help="paralel sehife sayi (default 4)")
    ap.add_argument("--max-minutes", type=float, default=110, dest="max_minutes",
                    help="bu vaxtdan sonra yeni gune/liqaya baslama (default 110)")
    ap.add_argument("--top", type=int, default=4, help="ilk nece yer (default 4)")
    ap.add_argument("--next", type=int, default=4,
