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
from datetime import datetime, timedelta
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


# ------------------------------------------------------------------
def date_part(t: str) -> str:
    m = re.search(r"\d{1,2}\.\d{1,2}\.", t or "")
    return m.group(0) if m else ""


def analyse(day_matches, standings, pts, grp, fixtures, target_date, top_n, next_n, min_hits=1, allow_gap=False, core_n=3):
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
                hits.append({
                    "liqa": m["league"],
                    "vaxt": m["time"],
                    "oyun": f"{m['home']} - {m['away']}",
                    "komanda": team,
                    "komandanin_yeri": standings.get(norm(team), ""),
                    "reqib": opp_today,
                    "reqib_yeri": rk(opp_today, tkey) or "",
                    "reqib_xal": pts.get(norm(opp_today), ""),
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


ARROW_SEL = {
    "next": ["button[data-day-picker-arrow='next']", "[data-testid*='dayPicker'] [data-testid*='next']",
             ".calendar__navigation--tomorrow", "button[aria-label*='ext day']"],
    "prev": ["button[data-day-picker-arrow='prev']", "[data-testid*='dayPicker'] [data-testid*='prev']",
             ".calendar__navigation--yesterday", "button[aria-label*='revious day']"],
}


async def click_day_arrow(page, direction):
    """Gun oxunu bas (bir nece mumkun selektor yoxlanir). Ugurlusuzluqda xeta atir."""
    for sel in ARROW_SEL[direction]:
        loc = page.locator(sel)
        if await loc.count():
            await loc.first.click(timeout=5000)
            return
    raise RuntimeError(f"gun oxu ({direction}) tapilmadi")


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
            await click_day_arrow(page, "next")
            await page.wait_for_timeout(2500)
            await click_day_arrow(page, "prev")
            await page.wait_for_timeout(2500)
            await
