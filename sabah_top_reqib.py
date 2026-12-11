#!/usr/bin/env python3
"""
Flashscore: sabahki oyunlarda komandanin novbeti oyunlarinda liqanin ilk 3 yeri ile
oynamasini tapir -> CSV + ekran

Isletmek:
    python sabah_top_reqib.py --days 0 --top 3 --next 3
    python sabah_top_reqib.py --auto --block 4
"""
import argparse
import csv
import json
import re
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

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


def parse_dm(t: str):
    """'08.12. 18:00' -> (12, 8) ; tapilmasa None"""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.", t or "")
    return (int(m.group(2)), int(m.group(1))) if m else None


def accept_cookies(page):
    try:
        page.locator("#onetrust-accept-btn-handler").click(timeout=3000)
    except Exception:
        pass


def goto(page, url, wait_sel):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    accept_cookies(page)
    try:
        page.wait_for_selector(wait_sel, timeout=20000)
    except PWTimeout:
        return False
    page.wait_for_timeout(800)
    return True


def settle(page, max_rounds=12):
    """Lazy-load olan siyahini tam yuklemek ucun asagi surusdur, say sabitlesene qeder gozle."""
    prev, stable = -1, 0
    for _ in range(max_rounds):
        cnt = page.locator(SEL["match"]).count()
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1200)
        stable = stable + 1 if cnt == prev else 0
        if stable >= 2:
            break
        prev = cnt
    page.evaluate("window.scrollTo(0, 0)")


def expand_collapsed(page, max_rounds=4):
    """Bagli liqalarda 'Display matches (N)' duymesini bir defe bas ki oyunlar acilsin."""
    js = """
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
    total = 0
    for _ in range(max_rounds):
        n = page.evaluate(js)
        total += n
        if n == 0:
            break
        page.wait_for_timeout(1500)
    return total


# ------------------------------------------------------------------
def get_day_matches(page, days_ahead):
    """Ana sehifeden secilen gunun butun oyunlarini liqa ile birlikde cekir."""
    page.goto(BASE + "/football/", wait_until="domcontentloaded", timeout=60000)
    accept_cookies(page)
    page.wait_for_selector(SEL["match"], timeout=30000)
    c0 = page.locator(SEL["match"]).count()

    # bezen sehife yalniz LIVE oyunlari gosterir: ALL tabini sec
    try:
        page.get_by_text("ALL", exact=True).first.click(timeout=3000)
        page.wait_for_timeout(1500)
    except Exception:
        pass

    # bu gun ucun: sabah -> bu gun kecidi tam (taze) siyahi yukleyir
    if days_ahead == 0:
        try:
            page.locator("button[data-day-picker-arrow='next']").click()
            page.wait_for_timeout(2500)
            page.locator("button[data-day-picker-arrow='prev']").click()
            page.wait_for_timeout(2500)
            page.wait_for_selector(SEL["match"], timeout=30000)
        except Exception:
            pass

    for _ in range(days_ahead):
        page.locator("button[data-day-picker-arrow='next']").click()
        page.wait_for_timeout(2500)
        page.wait_for_selector(SEL["match"], timeout=30000)
    opened = expand_collapsed(page)
    c1 = page.locator(SEL["match"]).count()
    settle(page)
    opened += expand_collapsed(page)
    settle(page, 4)
    c2 = page.locator(SEL["match"]).count()
    print(f"[diaq] oyun sayi: ilk={c0}, acmadan sonra={c1}, sonda={c2}, acilan bagli liqa={opened}")

    js = """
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
    res = page.evaluate(js, SEL)
    print(f"[diaq] liqa basliqlari: {res['headers']}, linki tapilmayan: {res['nolink']}, oyun: {len(res['matches'])}")
    if res["nolink_names"]:
        print("[diaq] linki tapilmayan liqalar:", res["nolink_names"])
    for k, inf in enumerate(res["infos"], 1):
        print(f"[diaq] B{k}: {inf['name']} | {inf['url']} | oyun:{inf['count']}")
    return res["matches"]


def build_table(rows):
    """rows: [[rank_text, team, pts_text, vals], ...] -> (yerler, xallar)"""
    table, pts = {}, {}
    for rank, team, ptxt, vals in rows:
        m = re.match(r"(\d+)", rank)
        key = norm(team)
        if not m or key in table:  # yalniz ilk (overall) cedvel
            continue
        table[key] = int(m.group(1))
        p = None
        if re.fullmatch(r"-?\d+", (ptxt or "").strip()):
            p = int(ptxt.strip())
        else:
            nums = [v.strip() for v in (vals or []) if re.fullmatch(r"-?\d+", v.strip())]
            if nums:
                p = int(nums[-1])
        if p is not None:
            pts[key] = p
    return table, pts


def place_if_win(pts, team_key):
    """Komanda 3 xal qazansa cedvelde nece-ci yere gelecek (beraber xalda araliq)."""
    p = pts.get(team_key)
    if p is None:
        return ""
    new = p + 3
    others = [v for k, v in pts.items() if k != team_key]
    best = 1 + sum(1 for v in others if v > new)
    worst = best + sum(1 for v in others if v == new)
    return str(best) if best == worst else f"{best}-{worst}"


def get_standings(page, league_url):
    url = BASE + league_url.rstrip("/") + "/standings/"
    if not goto(page, url, SEL["row"]):
        return {}, {}
    rows = page.evaluate(
        """(sel) => [...document.querySelectorAll(sel.row)].map(r => {
              const a = r.querySelector(sel.rank), b = r.querySelector(sel.team);
              if (!(a && b)) return null;
              const p = r.querySelector("[class*='table__cell--points']");
              const vals = [...r.querySelectorAll("[class*='table__cell--value']")].map(x => x.textContent.trim());
              return [a.textContent.trim(), b.textContent.trim(), p ? p.textContent.trim() : '', vals];
           }).filter(Boolean)""",
        SEL,
    )
    return build_table(rows)


def get_fixtures(page, league_url):
    url = BASE + league_url.rstrip("/") + "/fixtures/"
    if not goto(page, url, SEL["match"]):
        return []
    # bir az daha oyun yukle
    for _ in range(2):
        try:
            page.locator("a:has-text('Show more matches'), [data-testid*='more']").first.click(timeout=2000)
            page.wait_for_timeout(1200)
        except Exception:
            break
    settle(page, 6)
    return page.evaluate(
        """(sel) => [...document.querySelectorAll(sel.match)].map(n => {
              const h = n.querySelector(sel.home), w = n.querySelector(sel.away),
                    t = n.querySelector(sel.time);
              return h && w ? {home: h.textContent.trim(), away: w.textContent.trim(),
                               raw: n.textContent.trim().replace(/\\s+/g, ' ').slice(0, 90),
                               time: (t && t.textContent.trim()) || ((n.textContent.match(/[0-9]{1,2}[.][0-9]{1,2}[.]/) || [''])[0])} : null;
           }).filter(Boolean)""",
        SEL,
    )


# ------------------------------------------------------------------
def date_part(t: str) -> str:
    m = re.search(r"\d{1,2}\.\d{1,2}\.", t or "")
    return m.group(0) if m else ""


def analyse(day_matches, standings, pts, fixtures, target_date, top_n, next_n, min_hits=1, allow_gap=False):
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
            detal = [{"opp": o, "rank": standings.get(norm(o)), "ha": h2, "date": date_part(w2) or "?"}
                     for w2, h2, o in nxt]
            for when, ha, opp in nxt:
                rank = standings.get(norm(opp))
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
            if count >= min_hits:
                hits.append({
                    "liqa": m["league"],
                    "vaxt": m["time"],
                    "oyun": f"{m['home']} - {m['away']}",
                    "komanda": team,
                    "komandanin_yeri": standings.get(norm(team), ""),
                    "tarix": target_date.strftime("%Y-%m-%d"),
                    "link": (BASE + m.get("link", "")) if m.get("link", "").startswith("/") else m.get("link", ""),
                    "xal": pts.get(norm(team), ""),
                    "qalib_yer": place_if_win(pts, norm(team)),
                    "uygunluq": f"{count} / {next_n}",
                    "say": count,
                    "novbeti_oyunlarin_yeri": ",".join(seq),
                    "novbeti_top_reqib": " | ".join(tops),
                    "detal": json.dumps(detal, ensure_ascii=False),
                })
    return hits


def read_last_date():
    """docs/data/index.json-daki en son tarix (yoxdursa None)."""
    try:
        with open("docs/data/index.json", encoding="utf-8") as f:
            d = json.load(f)
        return max(d) if d else None
    except Exception:
        return None


def plan_days(args):
    """--auto: son tarix bitibse yeni 4 gunluk blok (bu gun + 3), yoxsa bos."""
    if not args.auto:
        return [args.days]
    today = datetime.now(ZoneInfo("Asia/Baku")).date()
    last = read_last_date()
    if last and today.isoformat() <= last:
        return []
    return list(range(args.block))


def league_data(page, lurl, cache):
    if lurl not in cache:
        standings, pts = get_standings(page, lurl)
        fixtures = get_fixtures(page, lurl) if standings else []
        cache[lurl] = (standings, pts, fixtures)
    return cache[lurl]


FIELDS = ["tarix", "uygunluq", "liqa", "vaxt", "oyun", "komanda", "komandanin_yeri", "xal", "qalib_yer",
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1, help="0=bu gun, 1=sabah")
    ap.add_argument("--auto", action="store_true",
                    help="son tarix bitibse yeni blok (bu gun + sonraki gunler) skan et, yoxsa hec ne etme")
    ap.add_argument("--block", type=int, default=4, help="--auto zamani blokun gun sayi (default 4)")
    ap.add_argument("--top", type=int, default=3, help="ilk nece yer (default 3)")
    ap.add_argument("--next", type=int, default=3, help="novbeti nece oyuna baxsin (default 3)")
    ap.add_argument("--min", type=int, default=1, dest="min_hits",
                    help="en azi nece ferqli top komanda ile oynasin (default 1)")
    ap.add_argument("--gap", action="store_true",
                    help="test: ardicil/ilk oyundan baslama sertini sondur")
    ap.add_argument("--show", action="store_true", help="brauzeri goster")
    ap.add_argument("--any", action="store_true", help="(kohne, tesiri yoxdur)")
    args = ap.parse_args()

    offsets = plan_days(args)
    if not offsets:
        print(f"Skan lazim deyil: son tarix {read_last_date()} hele bitmeyib.")
        return 0
    print(f"Skan olunacaq gun ofsetleri: {offsets}")

    cache = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        ctx = browser.new_context(
            locale="en-GB",
            timezone_id="Asia/Baku",
            viewport={"width": 1400, "height": 900},
        )
        ctx.route("**/*.{png,jpg,jpeg,gif,svg,webp,woff,woff2}", lambda r: r.abort())
        page = ctx.new_page()

        for off in offsets:
            target = datetime.now(ZoneInfo("Asia/Baku")) + timedelta(days=off)
            print(f"\n########## {target:%Y-%m-%d} (ofset {off}) ##########")
            all_hits = []
            matches = get_day_matches(page, off)
            print(f"{target:%d.%m.%Y}: {len(matches)} oyun tapildi")

            leagues = {}
            dropped = 0
            for m in matches:
                if m["league_url"]:
                    leagues.setdefault(m["league_url"], []).append(m)
                else:
                    dropped += 1
            print(f"{len(leagues)} liqa (linki olmadigi ucun atilan oyun: {dropped})")

            undated_shown = 0
            for i, (lurl, ms) in enumerate(leagues.items(), 1):
                name = ms[0]["league"]
                print(f"[{i}/{len(leagues)}] {name}", end=" ... ")
                try:
                    standings, pts, fixtures = league_data(page, lurl, cache)
                    if not standings:
                        print("cedvel yoxdur (kubok/turnir?) - kecildi")
                        continue
                    dated = sum(1 for f in fixtures if parse_dm(f["time"]))
                    print(f"[cedvel:{len(standings)} komanda, xal:{len(pts)}, fixtures:{len(fixtures)}, tarixli:{dated}]", end=" ")
                    if dated < len(fixtures) and undated_shown < 2:
                        undated_shown += 1
                        smp = [f.get("raw", "") for f in fixtures if not parse_dm(f["time"])][:3]
                        print(f"\n   [diaq] tarixsiz numune: {smp}\n   ", end="")
                    hits = analyse(ms, standings, pts, fixtures, target, args.top, args.next, args.min_hits, args.gap)
                    all_hits += hits
                    print(f"{len(hits)} uygun")
                except Exception as e:
                    print(f"xeta: {e}")
            write_and_print(target, all_hits)

        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
