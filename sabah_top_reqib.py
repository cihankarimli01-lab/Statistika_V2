line += f"\n   [diaq] tarixsiz numune: {smp}\n   "
                hits = analyse(ms, standings, pts, grp, fixtures, target, args.top, args.next, args.min_hits, args.gap)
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
    ap.add_argument("--next", type=int, default=4, help="novbeti nece oyuna baxsin (default 4)")
    ap.add_argument("--min", type=int, default=2, dest="min_hits",
                    help="en azi nece ferqli top komanda ile oynasin (default 2: 1/4 verilmir)")
    ap.add_argument("--gap", action="store_true",
                    help="test: ardicil/ilk oyundan baslama sertini sondur")
    ap.add_argument("--show", action="store_true", help="brauzeri goster")
    ap.add_argument("--any", action="store_true", help="(kohne, tesiri yoxdur)")
    args = ap.parse_args()

    offsets = plan_days(args)
    if not offsets:
        print("Skan lazim deyil: blokun butun gunleri artiq var.")
        return 0
    print(f"Skan olunacaq gun ofsetleri: {offsets}")
    asyncio.run(run(args, offsets))
    return 0


if __name__ == "__main__":
    sys.exit(main())
