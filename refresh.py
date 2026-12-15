"""Internet refresh: fetch the competitors' live product lists and best-seller collections, store a
dated snapshot, and report what changed since the last run (the first run compares with the
research's 5 Dec 2026 catalogues).

    py -I hub\\refresh\\refresh.py                  # every Shopify store in the research
    py -I hub\\refresh\\refresh.py --brands GIVA,Zavya
    py -I hub\\refresh\\refresh.py --no-bestsellers

Rules (same as the cross-check, enforced by hub/crosscheck/fetcher.py):
- robots.txt is read first on every site, fresh each run; disallowed URLs are never fetched
- one request every 3-5 s per site (sites run in parallel)
- no Amazon or Flipkart, no logins, no captcha solving
- any block is written to hub/logs/blocked.log (job "refresh") and never retried or worked around
- public product data only (Shopify's own /products.json); no customer data

Nothing in the dev pack is changed. Output:
- hub/refresh/refresh.db: refresh_runs, refresh_sites, snap_products, snap_bestsellers, refresh_changes
- hub/refresh/runs/<run_id>/cache: the raw answers of this run (the last 3 runs are kept)
- hub/reports/refresh-<run_id>.md and hub/reports/refresh-latest.md
"""
import argparse, json, re, shutil, sqlite3, statistics, sys, threading, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

HERE = Path(__file__).resolve().parent
HUB = HERE.parent
sys.path.insert(0, str(HUB / "crosscheck"))
sys.path.insert(0, str(HERE))   # in the cloud repo, fetcher.py sits next to this file
import fetcher as F  # noqa: E402

MAIN_DB = HUB / "parbhram.db"
REF_DB = HUB / "refresh" / "refresh.db"
RUNS = HUB / "refresh" / "runs"
REPORTS = HUB / "reports"
KEEP_RAW = 3
MAX_PAGES = 80          # 80 x 250 = 20,000 products per store; The Amethyst Store has about 15,000
LENS = (1000, 4999)     # the research's price lens around our ₹1,499-4,499 range
BAND_EDGES = [(0, 999, "<1000"), (1000, 1999, "1000-1999"), (2000, 2999, "2000-2999"), (3000, 4999, "3000-4999"), (5000, 9999, "5000-9999"), (10000, 10**9, "10000+")]
NAMED_925 = re.compile(r"\b925\b|sterling|92\.5", re.I)

# Palmonas left Shopify's storefront (no /products.json). Its own site loads every list from this public
# address (no login; no robots.txt on it), 100 products a page. The lists carry no creation date and stop at
# 5,000, so single products are looked up: new ones for their date, missing ones to prove they are gone.
PAL_SITE = "https://palmonas.com"
PAL_API = "https://app-backend.palmonas.tech/api/v2"
PAL_PAGE = 100
PAL_MAX_PAGES = 60
PAL_LIST_CAP = 5000       # the longest list the site returned on 8 Dec 2026
PAL_DATE_CAP = 150        # single-product look-ups per run to date new products (newest first)
PAL_PROOF_CAP = 150       # ... and to check products missing from every list

SCHEMA = """
create table if not exists refresh_runs (
  run_id text primary key, started_at text, finished_at text, compared_with text, compared_with_date text,
  sites_ok int, sites_blocked int, sites_failed int, products int, changes int, note text);
create table if not exists refresh_sites (
  run_id text, brand text, url text, kind text, status text, pages int, products int, capped int, blocked text, note text);
create table if not exists snap_products (
  run_id text, brand text, product_id text, handle text, title text, product_type text, tags text,
  price_inr real, mrp_inr real, discount_pct real, price_band text, available int, variants_n int,
  created_at text, published_at text, updated_at text, named_925 int, is_925_peer int, is_reference int, product_url text,
  primary key (run_id, brand, product_id));
create table if not exists snap_bestsellers (
  run_id text, brand text, collection_url text, position int, product_id text, handle text, title text, price_inr real,
  primary key (run_id, brand, position));
create table if not exists refresh_changes (
  run_id text, compared_with text, brand text, change text, product_id text, handle text, title text,
  old_value text, new_value text, price_inr real, price_band text, in_lens int, is_925_peer int, is_reference int,
  product_url text, note text);
create index if not exists ix_chg on refresh_changes(run_id, change, brand);
create table if not exists silver_rates (
  rate_date text, session text, silver_999_inr_per_kg real, silver_925_inr_per_g real,
  source_url text, fetched_at text, primary key (rate_date, session));
"""


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def band(p):
    if p is None:
        return None
    for lo, hi, name in BAND_EDGES:
        if lo <= p <= hi:
            return name
    return None


def in_lens(p):
    return int(p is not None and LENS[0] <= p <= LENS[1])


def strip_html(s):
    return re.sub(r"<[^>]+>", " ", s or "")


# ---------------------------------------------------------------- what to fetch (from the research)

def extra_brands():
    """Stores the research did not read, added by us (hub/refresh/extra_brands.csv)."""
    import csv
    f = HERE / "extra_brands.csv"
    if not f.exists():
        return []
    with open(f, encoding="utf-8", newline="") as fh:
        return [r for r in csv.DictReader(fh) if (r.get("brand") or "").strip()]


def brand_rules(main):
    """Per brand: is it a 925 peer, is it reference only (Palmonas, Zeraki)."""
    out = {}
    for b, peer, ref in main.execute("select brand, max(is_925_peer), max(is_reference) from products group by brand"):
        out[b] = {"peer": int(peer or 0), "ref": int(ref or 0)}
    # our added brands: silver pieces count as 925 when the brand says all its silver is 925
    for e in extra_brands():
        out[e["brand"]] = {"peer": int(bool(e.get("peer_pattern"))), "ref": int(e.get("is_reference") or 0),
                           "named": re.compile(e["peer_pattern"], re.I) if e.get("peer_pattern") else None,
                           "exclude": re.compile(e["exclude_pattern"], re.I) if e.get("exclude_pattern") else None}
    return out


def moved_sites():
    """Stores that moved to a new address since the research (hub/refresh/moved_sites.csv): old host -> new host.
    The research files keep the old address (they are never edited); only the fetch goes to the new one."""
    import csv
    f = HERE / "moved_sites.csv"
    if not f.exists():
        return {}
    with open(f, encoding="utf-8", newline="") as fh:
        return {r["old_host"].strip().lower(): r["new_host"].strip().lower()
                for r in csv.DictReader(fh) if (r.get("old_host") or "").strip() and (r.get("new_host") or "").strip()}


def moved(url, hosts):
    """The same URL on the store's new host, if the store moved."""
    if not hosts or not url:
        return url
    p = urlsplit(url)
    new = hosts.get(p.netloc.lower())
    return urlunsplit(p._replace(netloc=new)) if new else url


def sources(main, only=None):
    """Shopify product lists and best-seller collections the research used, by brand."""
    shops, skipped = {}, {}
    tabs = [t for (t,) in main.execute("select name from sqlite_master where type='table' and name like 'catalogue_%' and name != 'catalogue_summary'")]
    for t in tabs:
        brand, urls = main.execute(f'select brand, group_concat(distinct source_url) from "{t}"').fetchone()
        if only and brand not in only:
            continue
        js = sorted({u.split("?")[0] for u in (urls or "").split(",") if u.endswith("products.json")})
        pal = sorted({u.split("/collections/")[1].split("?")[0].strip("/") for u in (urls or "").split(",")
                      if u.startswith(PAL_SITE + "/collections/")})
        if js:
            shops[brand] = {"table": t, "url": js[0]}
        elif pal:
            # the research read these collection pages; the site's own list for /collections/all is "all-products"
            shops[brand] = {"table": t, "url": PAL_SITE, "api": "palmonas",
                            "lists": sorted({"all-products" if c == "all" else c for c in pal})}
        else:
            skipped[brand] = "not a Shopify product list (the research read its collection and product pages); not refreshed"
    # only real best-seller collections: the research topped short lists up from /collections/all
    # (default order), which says nothing about selling, so those positions are not tracked
    best = defaultdict(set)
    for brand, su, sig in main.execute("select brand, source_url, proxy_signal from bestsellers_brandsites"):
        if (only and brand not in only) or not str(sig or "").startswith("bestseller collection"):
            continue
        for u in (su or "").split(" ; "):
            u = u.strip().split("?")[0].rstrip("/")
            if "/collections/" in u and not u.endswith("/collections/all"):
                best[brand].add(u)
    depth = dict(main.execute("select brand, max(brand_rank) from bestsellers_brandsites "
                              "where proxy_signal like 'bestseller collection%' group by brand").fetchall())
    for e in extra_brands():   # added by us; the first run only takes a snapshot (nothing earlier to compare)
        if only and e["brand"] not in only:
            continue
        shops[e["brand"]] = {"table": None, "url": e["products_json"], "extra": True}
        if e.get("bestseller_collection"):
            best[e["brand"]].add(e["bestseller_collection"].rstrip("/"))
    hosts = moved_sites()   # e.g. GIVA: www.giva.co -> web.giva.co (Dec 2026)
    for s in shops.values():
        if s.get("api") != "palmonas":
            s["url"] = moved(s["url"], hosts)
    best = {b: {moved(u, hosts) for u in v} for b, v in best.items()}
    return shops, skipped, {b: sorted(v) for b, v in best.items()}, depth


# ---------------------------------------------------------------- snapshot rows

def product_row(run_id, brand, base, p, rules, ids_seen):
    vs = p.get("variants") or []
    priced = [v for v in vs if v.get("price") not in (None, "")]
    cheapest = min(priced, key=lambda v: float(v["price"])) if priced else None
    price = float(cheapest["price"]) if cheapest else None
    # MRP of the same variant as the price (as the research did), not the highest MRP of any size
    ca = cheapest.get("compare_at_price") if cheapest else None
    mrp = float(ca) if ca not in (None, "", "0", "0.00") else None
    if mrp is not None and price is not None and mrp <= price:
        mrp = None
    disc = round(100 * (1 - price / mrp)) if mrp and price else None
    avail = int(any(v.get("available") for v in vs)) if vs and "available" in vs[0] else None
    tags = p.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    blob = " ".join([p.get("title") or "", strip_html(p.get("body_html")), " ".join(tags), p.get("product_type") or ""])
    r = rules.get(brand, {"peer": 0, "ref": 0})
    title = p.get("title") or ""
    if r.get("named"):   # an added brand: its own rule, read from the title, type and tags (descriptions mention other metals)
        short = " ".join([title, " ".join(tags), p.get("product_type") or ""])
        named = int(bool(r["named"].search(short)) and not (r.get("exclude") and r["exclude"].search(short)))
    else:
        named = int(bool(NAMED_925.search(blob)))
    peer = int(r["peer"] and named and not (brand == "GIVA" and title.upper().startswith("IXIA")))
    host = urlsplit(base).netloc
    pid = str(p.get("id"))
    ids_seen.add(pid)
    return (run_id, brand, pid, p.get("handle"), title, p.get("product_type"), ", ".join(tags)[:500],
            price, mrp, disc, band(price), avail, len(vs), (p.get("created_at") or "")[:19], (p.get("published_at") or "")[:19],
            (p.get("updated_at") or "")[:19], named, peer, r["ref"], f"https://{host}/products/{p.get('handle')}")


def fetch_shop(brand, url, run_id, rules, out, sites):
    t0 = time.time()
    prods, pages = F.shopify_all(url, max_pages=MAX_PAGES)
    last = pages[-1] if pages else (url, None, None)
    blocked = next((b for _, _, b in pages if b), None)
    ok = bool(prods)
    capped = int(len(pages) == MAX_PAGES and len(prods) == MAX_PAGES * 250)
    seen = set()
    rows = [product_row(run_id, brand, url, p, rules, seen) for p in prods]
    out[brand] = rows
    status = "ok" if ok and not blocked else ("blocked" if blocked else "failed")
    if ok and blocked:
        status = "partial"
    sites.append((run_id, brand, url, "products", status, len(pages), len(rows), capped, blocked,
                  f"last page HTTP {last[1]}" if status != "ok" else ""))
    print(f"  {brand:20s} {len(rows):6,d} products, {len(pages)} pages, {time.time() - t0:4.0f}s  {status}" + (" (page cap hit)" if capped else ""), flush=True)


def fetch_bestsellers(brand, colls, depth, run_id, out, sites):
    pages_needed = max(1, -(-int(depth or 100) // 250))
    rows = []
    for coll in colls:
        prods, pages = F.shopify_all(coll + "/products.json", max_pages=pages_needed)
        blocked = next((b for _, _, b in pages if b), None)
        status = "ok" if prods else ("blocked" if blocked else "failed")
        sites.append((run_id, brand, coll, "bestsellers", status, len(pages), len(prods), 0, blocked,
                      "" if prods else f"HTTP {pages[-1][1] if pages else None}"))
        if prods:
            for i, p in enumerate(prods[: int(depth or 100)], 1):
                vs = p.get("variants") or []
                pr = min((float(v["price"]) for v in vs if v.get("price")), default=None)
                rows.append((run_id, brand, coll, i, str(p.get("id")), p.get("handle"), p.get("title"), pr))
            break  # one working collection per brand is enough (the research used one per brand)
    out[brand] = rows


# ---------------------------------------------------------------- Palmonas (its own site's lists)

def _gid(v):
    return str(v or "").rsplit("/", 1)[-1]


def pal_list(handle):
    """One Palmonas collection, all pages. Returns (products, pages, cut_short)."""
    base = f"{PAL_API}/shopify/collections/{quote(handle)}/products?page_size={PAL_PAGE}"
    url, prods, pages, more = base, [], [], False
    for _ in range(PAL_MAX_PAGES):
        res = F.get(url)
        pages.append((url, res.get("status"), res.get("blocked")))
        if res.get("status") != 200:
            break
        try:
            d = json.loads(res["text"])["data"]
        except Exception:
            pages[-1] = (url, "not json", res.get("blocked"))
            break
        prods += d.get("products") or []
        more = bool(d.get("has_next") and d.get("next_cursor"))
        if not more:
            break
        url = base + "&cursor=" + quote(d["next_cursor"])
    return prods, pages, more or len(prods) >= PAL_LIST_CAP


def pal_as_shopify(p):
    """A list card in the shape product_row() reads."""
    return {"id": _gid(p.get("id")), "handle": p.get("handle"), "title": p.get("name"), "product_type": p.get("product_type"),
            "tags": [x for x in (p.get("metal_type"), p.get("product_category")) if x], "body_html": "",
            "variants": [{"price": v.get("price"), "compare_at_price": v.get("compareAtPrice"), "available": v.get("availableForSale")}
                         for v in p.get("variants") or []]}


def pal_detail(handle):
    """('ok', product) / ('gone', None) on 404 / ('failed', note)."""
    res = F.get(f"{PAL_API}/product/handle/{quote(handle)}")
    if res.get("status") == 404:
        return "gone", None
    if res.get("status") != 200:
        return "failed", res.get("blocked") or f"HTTP {res.get('status')}"
    try:
        d = json.loads(res["text"])["data"]
        pr = d["product"]
    except Exception:
        return "failed", "not json"
    amt = lambda x: (x or {}).get("amount") if isinstance(x, dict) else x
    return "ok", {"id": _gid(pr.get("id")), "handle": pr.get("handle") or handle, "title": pr.get("title"),
                  "product_type": pr.get("productType"), "tags": [x for x in (pr.get("product_category"),) if x], "body_html": "",
                  "created_at": pr.get("createdAt") or "", "updated_at": pr.get("updatedAt") or "",
                  "variants": [{"price": amt(v.get("price")), "compare_at_price": amt(v.get("compareAtPrice")), "available": v.get("availableForSale")}
                               for v in d.get("variants") or []]}


PAL_SKIP = {}   # brand -> handles missing from the lists that could not be checked this run (never called 'removed')


def fetch_palmonas(brand, s, run_id, rules, out, sites, bests, old, against_date, depth, want_best):
    t0 = time.time()
    by_h, order_best, pages_all, notes, cut = {}, [], [], [], False
    for h in s["lists"]:
        prods, pages, short = pal_list(h)
        pages_all += pages
        if pages and pages[-1][1] == 404 and not prods:
            notes.append(f"list '{h}' no longer exists")
            continue
        cut |= short
        for p in prods:
            if p.get("handle"):
                by_h.setdefault(p["handle"], pal_as_shopify(p))
        if h == "best-sellers":
            order_best = [p for p in prods if p.get("handle")]
    blocked = next((b for _, _, b in pages_all if b), None)
    failed = [u for u, st, _ in pages_all if st not in (200, 404)]
    lookups = 0

    # products in the last list but in none of today's: gone only if their own page says so (the lists stop at 5,000)
    old = old or {}
    old_handles = {v["handle"] for v in old.values() if v.get("handle")}
    missing = sorted(h for h in old_handles if h not in by_h)
    skip, gone = set(), 0
    for i, h in enumerate(missing):
        if i >= PAL_PROOF_CAP or blocked:
            skip.update(missing[i:])
            break
        st, p = pal_detail(h)
        lookups += 1
        if st == "ok":
            by_h[h] = p          # still on sale, just not in the lists the site shows
        elif st == "gone":
            gone += 1
        else:
            skip.add(h)
    PAL_SKIP[brand] = skip

    # new to us: look up the newest first for the creation date (Shopify product numbers only go up)
    new = sorted((h for h in by_h if h not in old_handles and not by_h[h].get("created_at")),
                 key=lambda h: -int(by_h[h]["id"]) if str(by_h[h]["id"]).isdigit() else 0)
    dated, last_old = 0, False
    for h in new[:PAL_DATE_CAP if not blocked else 0]:
        st, p = pal_detail(h)
        lookups += 1
        if st == "ok" and p.get("created_at"):
            by_h[h]["created_at"] = p["created_at"]
            dated += 1
            last_old = p["created_at"][:10] < against_date
            if last_old:
                break        # this one is older than the last list, so every lower number is too
    if new:
        notes.append(f"{len(new):,} new to us: dated the newest {dated:,}" + (" (the rest are older, by product number)" if last_old or dated == len(new) else
                                                                           f"; {len(new) - dated:,} left undated (more than {PAL_DATE_CAP} look-ups)"))
    if missing:
        notes.append(f"{len(missing):,} missing from every list: {gone:,} gone (404), {len(missing) - gone - len(skip):,} still on sale"
                     + (f", {len(skip):,} not checked" if skip else ""))
    if cut:
        notes.append(f"a list stopped at {PAL_LIST_CAP:,}")
    seen = set()
    rows = [product_row(run_id, brand, PAL_SITE, p, rules, seen) for p in by_h.values()]
    out[brand] = rows
    ok = bool(rows) and not failed and not blocked
    status = "ok" if ok else ("blocked" if blocked and not rows else "partial" if rows else "failed")
    sites.append((run_id, brand, PAL_API + "/shopify/collections/<list>/products", "products", status,
                  len(pages_all) + lookups, len(rows), 0, blocked, "; ".join(notes + ([f"{len(failed)} pages failed"] if failed else []))))
    if want_best and order_best:
        brows = []
        for i, p in enumerate(order_best[: int(depth or 100)], 1):
            pr = min((float(v["price"]) for v in p.get("variants") or [] if v.get("price") not in (None, "")), default=None)
            brows.append((run_id, brand, PAL_SITE + "/collections/best-sellers", i, _gid(p.get("id")), p["handle"], p.get("name"), pr))
        bests[brand] = brows
        sites.append((run_id, brand, PAL_SITE + "/collections/best-sellers", "bestsellers", "ok", 0, len(brows), 0, None, "from the products' list pages"))
    print(f"  {brand:20s} {len(rows):6,d} products, {len(pages_all)} list pages + {lookups} look-ups, {time.time() - t0:4.0f}s  {status}", flush=True)


# ---------------------------------------------------------------- what to compare with

def baseline_from_research(main, shops):
    """The research's catalogues (fetched 5 Dec 2026) as the 'previous snapshot'."""
    prev, prev_capped = {}, {}
    for brand, s in shops.items():
        if not s.get("table"):   # an added brand: the research has no list for it
            continue
        cols = [r[1] for r in main.execute(f'pragma table_info("{s["table"]}")')]
        get = lambda c: c if c in cols else "null"
        flags = {rid: (p, rf) for rid, p, rf in main.execute("select row_id, is_925_peer, is_reference from products where src_table=?", (s["table"],))}
        q = (f'select product_id, handle, title, price_inr, mrp_inr, {get("available")}, {get("product_url")}, row_id from "{s["table"]}"')
        d = {}
        for pid, h, t, pr, mrp, av, pu, rid in main.execute(q):
            if pid is None:
                continue
            a = None if av is None else int(str(av).lower() in ("1", "true", "yes", "1.0"))
            p, rf = flags.get(rid, (None, None))
            d[str(pid).split(".")[0]] = {"handle": h, "title": t, "price": pr, "mrp": mrp, "available": a, "url": pu, "peer": p, "ref": rf}
        prev[brand] = d
        prev_capped[brand] = len(d) >= 10000   # the research stopped at 10,000 rows (The Amethyst Store)
    bs = defaultdict(dict)
    for brand, rank, pid_row, h, t in main.execute("select brand, brand_rank, catalogue_row_id, handle, title from bestsellers_brandsites "
                                                    "where brand_rank is not null and proxy_signal like 'bestseller collection%'"):
        bs[brand][int(rank)] = {"handle": h, "title": t}
    date = main.execute("select max(fetch_date) from catalogue_giva").fetchone()[0] or "2026-12-05"
    return prev, prev_capped, dict(bs), date


def last_run_for(ref, brand):
    """The latest finished run in which this brand's product list came back whole."""
    # by start time, not by run name: the first cloud runs were named in UTC, laptop runs in India time
    r = ref.execute("""select s.run_id, substr(r.started_at,1,10) from refresh_sites s join refresh_runs r using (run_id)
                       where s.brand=? and s.kind='products' and s.status='ok' and r.finished_at is not null
                       order by datetime(r.started_at) desc limit 1""", (brand,)).fetchone()
    return r


def baseline_from_run(ref, run_id, brands):
    prev, prev_capped = {}, {}
    for brand in brands:
        d = {}
        for pid, h, t, pr, mrp, av, pu, p, rf in ref.execute(
                "select product_id, handle, title, price_inr, mrp_inr, available, product_url, is_925_peer, is_reference from snap_products where run_id=? and brand=?", (run_id, brand)):
            d[pid] = {"handle": h, "title": t, "price": pr, "mrp": mrp, "available": av, "url": pu, "peer": p, "ref": rf}
        prev[brand] = d
        cap = ref.execute("select max(capped) from refresh_sites where run_id=? and brand=? and kind='products'", (run_id, brand)).fetchone()[0]
        prev_capped[brand] = bool(cap)
    bs = defaultdict(dict)
    for brand, pos, h, t in ref.execute("select brand, position, handle, title from snap_bestsellers where run_id=?", (run_id,)):
        bs[brand][pos] = {"handle": h, "title": t}
    date = ref.execute("select started_at from refresh_runs where run_id=?", (run_id,)).fetchone()[0][:10]
    return prev, prev_capped, dict(bs), date


# ---------------------------------------------------------------- changes

def market_shift(rows, old):
    """If most of a store's products changed price by the same ratio, we were shown another country's
    price list (Shopify Markets), not a real repricing. Returns a note, or None."""
    if not old:
        return None
    ratios = []
    by_handle = {v.get("handle"): v for v in old.values() if v.get("handle")}
    for r in rows:
        o = old.get(r[2]) or by_handle.get(r[3])
        if o and o.get("price") and r[7]:
            ratios.append(r[7] / float(o["price"]))
    if len(ratios) < 20:
        return None
    moved = [x for x in ratios if abs(x - 1) >= 0.02]
    if len(moved) < 0.6 * len(ratios):
        return None
    mid = statistics.median(moved)
    same = sum(1 for x in moved if abs(x - mid) <= 0.01 * mid)
    if same >= 0.8 * len(moved):
        return (f"{len(moved):,} of {len(ratios):,} prices moved by the same {100 * (mid - 1):+.0f}%: most likely another country's "
                f"price list (or a store-wide repricing); not counted, check the store's site")
    return None

def diff_products(run_id, against, against_date, brand, rows, prev, prev_capped, live_capped, live_ok):
    out = []
    now_by = {r[2]: r for r in rows}
    old = prev.get(brand)
    if old is None or not live_ok:
        return out
    old_by_handle = {v["handle"]: k for k, v in old.items() if v.get("handle")}

    def add(change, r, old_v, new_v, note=""):
        out.append((run_id, against, brand, change, r[2], r[3], r[4], None if old_v is None else str(old_v), None if new_v is None else str(new_v),
                    r[7], r[10], in_lens(r[7]), r[17], r[18], r[19], note))

    for pid, r in now_by.items():
        o = old.get(pid)
        if o is None and r[3] in old_by_handle:
            o = old[old_by_handle[r[3]]]
        if o is None:
            # created_at, not published_at: some stores (GIVA) republish old products every day
            created = (r[13] or r[14] or "")[:10]
            if created and created >= against_date:
                add("new launch", r, None, r[7], f"created {created}")
            else:
                add("newly seen", r, None, r[7], f"created {created or 'date not given'}; older product "
                    + ("beyond the 10,000 rows the research kept" if prev_capped.get(brand) else "not in the previous list (republished or unhidden)"))
            continue
        if o["price"] is not None and r[7] is not None and abs(float(o["price"]) - r[7]) >= 1:
            pct = 100 * (r[7] / float(o["price"]) - 1)
            if abs(pct) < 2:   # gold and lab-diamond pieces follow the metal rate daily
                add("price nudged (<2%)", r, o["price"], r[7], f"{pct:+.1f}%, usually the metal rate")
            else:
                add("price down" if pct < 0 else "price up", r, o["price"], r[7], f"{pct:+.0f}%")
        om = float(o["mrp"]) if o["mrp"] not in (None, "") else None
        if om is not None and o["price"] is not None and om <= float(o["price"]):
            om = None  # the research wrote MRP = price when nothing was struck through
        if (om or 0) != (r[8] or 0) and abs((om or 0) - (r[8] or 0)) >= 1:
            small = om and r[8] and abs(r[8] / om - 1) < 0.02
            add("MRP nudged (<2%)" if small else "MRP changed", r, om, r[8], "struck-through price")
        if o["available"] is not None and r[11] is not None and int(o["available"]) != r[11]:
            add("back in stock" if r[11] else "sold out", r, o["available"], r[11])
    if not live_capped:  # a capped list cannot prove a product is gone
        live_handles = {r[3] for r in rows}
        unchecked = PAL_SKIP.get(brand, set())
        for pid, o in old.items():
            if pid not in now_by and o.get("handle") not in live_handles and o.get("handle") not in unchecked:
                out.append((run_id, against, brand, "removed", pid, o.get("handle"), o.get("title"), str(o.get("price")), None,
                            o.get("price"), band(o.get("price")), in_lens(o.get("price")), o.get("peer"), o.get("ref"), o.get("url"), "no longer in the store's product list"))
    return out


def diff_bestsellers(run_id, against, brand, rows, prev_bs, products_now):
    out = []
    old = prev_bs.get(brand)
    if not old or not rows:
        return out
    depth = max(old)
    now_rank = {r[5]: r[3] for r in rows if r[3] <= depth}
    old_rank = {v["handle"]: k for k, v in old.items()}
    info = {r[3]: r for r in products_now}  # by handle

    def add(change, h, title, o, n, note=""):
        p = info.get(h)
        out.append((run_id, against, brand, change, p[2] if p else None, h, title, None if o is None else str(o), None if n is None else str(n),
                    p[7] if p else None, p[10] if p else None, in_lens(p[7]) if p else None, p[17] if p else None, p[18] if p else None,
                    p[19] if p else None, note))
    for h, n in now_rank.items():
        if h not in old_rank:
            title = next((r[6] for r in rows if r[5] == h), None)
            add("best-seller entered", h, title, None, n, f"now #{n} of the top {depth}")
        elif abs(old_rank[h] - n) >= 10 and min(old_rank[h], n) <= 20:
            title = old[old_rank[h]]["title"]
            add("best-seller moved", h, title, old_rank[h], n, f"#{old_rank[h]} -> #{n}")
    for h, o in old_rank.items():
        if h not in now_rank:
            add("best-seller left", h, old[o]["title"], o, None, f"was #{o}; not in the top {depth} now")
    return out


# ---------------------------------------------------------------- report

def write_report(ref, run_id, against, against_date, skipped):
    q = lambda s, *a: ref.execute(s, a).fetchall()
    run = q("select started_at, finished_at, sites_ok, sites_blocked, sites_failed, products, changes from refresh_runs where run_id=?", run_id)[0]
    sites = q("select brand, kind, status, pages, products, capped, blocked, note from refresh_sites where run_id=? order by kind desc, brand", run_id)
    chg = Counter(dict(q("select change, count(*) from refresh_changes where run_id=? group by change", run_id)))
    peer = lambda extra="": q(f"select brand, title, price_inr, note, product_url from refresh_changes where run_id=? and is_925_peer=1 {extra}", run_id)
    L = [f"# Refresh {run_id}", "",
         f"Run {run[0]} to {run[1]}. Compared with: **{against}** ({against_date}).", "",
         f"- Product lists fetched: {run[2]} sites OK, {run[3]} blocked, {run[4]} failed; {run[5]:,} products now.",
         f"- Changes found: {run[6]:,}.", ""]
    if skipped:
        L += ["Not refreshed:", ""] + [f"- {b}: {why}" for b, why in sorted(skipped.items())] + [""]
    L += ["## Changes by type", "", "| Change | All brands | 925 peer products | In ₹1,000-4,999 (925 peer) |", "|---|---:|---:|---:|"]
    for c, n in chg.most_common():
        p = q("select count(*), sum(in_lens) from refresh_changes where run_id=? and change=? and is_925_peer=1", run_id, c)[0]
        L.append(f"| {c} | {n:,} | {p[0]:,} | {p[1] or 0:,} |")
    L += ["", "'New launch' = not in the previous list and created after it (the creation date, because some stores republish "
          "old products daily). 'Newly seen' = not in the previous list but older (for The Amethyst Store mostly the products "
          "past the 10,000 rows the research kept). 'Nudged (<2%)' = small moves, usually gold and lab-diamond pieces "
          "following the metal rate.", ""]
    L += ["## Per brand", "", "| Brand | Products now | Before | New launches | Removed | Price down | Price up | Best-seller changes |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    brands = [b for (b,) in q("select distinct brand from refresh_sites where run_id=? and kind='products' order by brand", run_id)]
    for b in brands:
        now_n = q("select count(*) from snap_products where run_id=? and brand=?", run_id, b)[0][0]
        c = Counter(dict(q("select change, count(*) from refresh_changes where run_id=? and brand=? group by change", run_id, b)))
        bs = c["best-seller entered"] + c["best-seller left"] + c["best-seller moved"]
        before = BEFORE.get(b)
        before = f"{before:,}" if isinstance(before, int) else "–"
        L.append(f"| {b} | {now_n:,} | {before} | {c['new launch']:,} | {c['removed']:,} | {c['price down']:,} | {c['price up']:,} | {bs:,} |")
    nl = peer("and change='new launch' and in_lens=1 order by brand, price_inr")
    L += ["", f"## New 925 launches in ₹1,000-4,999 ({len(nl)})", ""]
    if nl:
        L += ["| Brand | Product | Price | Published |", "|---|---|---:|---|"] + [f"| {b} | [{t}]({u}) | ₹{p:,.0f} | {n.replace('published ', '')} |" for b, t, p, n, u in nl[:150]]
        if len(nl) > 150:
            L.append(f"\n…and {len(nl) - 150} more in refresh.db (refresh_changes).")
    else:
        L.append("None.")
    pd = q("select brand, count(*), round(avg(cast(substr(note,1,length(note)-1) as real)),1) from refresh_changes "
           "where run_id=? and change in ('price down','price up') and is_925_peer=1 group by brand order by 2 desc", run_id)
    L += ["", "## Price changes on 925 peer products", ""]
    L += (["| Brand | Price changes | Average change |", "|---|---:|---:|"] + [f"| {b} | {n:,} | {a:+.1f}% |" for b, n, a in pd]) if pd else ["None."]
    L += ["", "## Sites", "", "| Brand | List | Status | Pages | Products | Note |", "|---|---|---|---:|---:|---|"]
    for b, k, s, pg, n, cap, bl, note in sites:
        L.append(f"| {b} | {k} | {s} | {pg} | {n:,} | {'; '.join(x for x in [('page cap hit' if cap else ''), bl or '', note or ''] if x)} |")
    L += ["", "Rules kept: robots.txt read fresh for every site; one request every 3-5 s per site; no Amazon or Flipkart; "
          "no logins; blocks logged to hub/logs/blocked.log (job 'refresh') and never retried. The dev pack is unchanged."]
    text = "\n".join(L) + "\n"
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / f"refresh-{run_id}.md").write_text(text, encoding="utf-8")
    (REPORTS / "refresh-latest.md").write_text(text, encoding="utf-8")
    return REPORTS / f"refresh-{run_id}.md"


BEFORE = {}


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--brands", help="comma list of brand names (default: all)")
    ap.add_argument("--no-bestsellers", action="store_true")
    ap.add_argument("--from-cache", metavar="RUN_ID", help="rebuild that run from its saved raw answers (no new requests), e.g. after a fix to the comparison")
    # used by the weekly cloud job (cloud-refresh/cloud_run.py); defaults are the laptop's hub folders
    ap.add_argument("--main-db", help="research database or the cloud seed (default hub/parbhram.db)")
    ap.add_argument("--ref-db", help="refresh database (default hub/refresh/refresh.db)")
    ap.add_argument("--runs-dir", help="where raw answers go (default hub/refresh/runs)")
    ap.add_argument("--reports-dir", help="where reports go (default hub/reports)")
    ap.add_argument("--block-log", help="block log (default hub/logs/blocked.log)")
    ap.add_argument("--bot", action="store_true", help="unattended run: identify as ParbhramResearchBot, not Claude-User")
    a = ap.parse_args()
    only = set(x.strip() for x in a.brands.split(",")) if a.brands else None
    global MAIN_DB, REF_DB, RUNS, REPORTS
    MAIN_DB = Path(a.main_db) if a.main_db else MAIN_DB
    REF_DB = Path(a.ref_db) if a.ref_db else REF_DB
    RUNS = Path(a.runs_dir) if a.runs_dir else RUNS
    REPORTS = Path(a.reports_dir) if a.reports_dir else REPORTS
    if a.block_log:
        F.configure(block_log=a.block_log)
    if a.bot:
        F.configure(ua="Mozilla/5.0 (compatible; ParbhramResearchBot/1.0; weekly competitor price check, 1 request per 3-5 s)",
                    ua_token="ParbhramResearchBot")

    # India time, also on the cloud runner (UTC), so run names sort in the order the runs happened
    run_id = a.from_cache or datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%dT%H%M")
    cache = RUNS / run_id / "cache"
    if a.from_cache:
        if not cache.exists():
            sys.exit(f"No saved answers for run {run_id} in {cache}")
        with sqlite3.connect(REF_DB) as old:
            for t in ("refresh_runs", "refresh_sites", "snap_products", "snap_bestsellers", "refresh_changes"):
                old.execute(f"delete from {t} where run_id=?", (run_id,))
    # Shopify stores price by the visitor's country; a server abroad (the weekly cloud job) would get the
    # international list (+15-30% at some stores). These are the stores' own country-selector settings.
    F.configure(cache_dir=cache, tag="refresh", cookie="localization=IN; cart_currency=INR")
    started = now()
    print(f"Refresh {run_id}", flush=True)

    main_db = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    rules = brand_rules(main_db)
    shops, skipped, best, depth = sources(main_db, only)
    REF_DB.parent.mkdir(parents=True, exist_ok=True)
    ref = sqlite3.connect(REF_DB)
    ref.executescript(SCHEMA)

    # each brand is compared with its own last good run; a brand never refreshed is compared with the research
    r_prev, r_cap, r_bs, r_date = baseline_from_research(main_db, shops)
    prev, prev_capped, prev_bs, against_by, date_by = {}, {}, {}, {}, {}
    for b in shops:
        lr = last_run_for(ref, b)
        if lr:
            p, c, bsx, _ = baseline_from_run(ref, lr[0], [b])
            prev[b], prev_capped[b], prev_bs[b], against_by[b], date_by[b] = p[b], c[b], bsx.get(b, {}), lr[0], lr[1]
        elif shops[b].get("extra"):   # added by us: nothing earlier to compare with, this run is its first list
            prev[b], prev_capped[b], prev_bs[b], against_by[b], date_by[b] = None, False, {}, "first read (added brand)", r_date
        else:
            prev[b], prev_capped[b], prev_bs[b], against_by[b], date_by[b] = r_prev.get(b), r_cap.get(b), r_bs.get(b, {}), "research 5 Dec 2026", r_date
        BEFORE[b] = len(prev[b]) if prev[b] is not None else "–"
    labels = sorted(set(against_by.values()))
    against = labels[0] if len(labels) == 1 else "each brand's last good run (" + ", ".join(labels) + ")"
    against_date = min(date_by.values()) if date_by else r_date
    print(f"Comparing with {against}; {len(shops)} stores, {len(best) if not a.no_bestsellers else 0} best-seller lists", flush=True)

    prods, bests, sites = {}, {}, []
    ths = [threading.Thread(target=fetch_shop, args=(b, s["url"], run_id, rules, prods, sites), daemon=True)
           for b, s in shops.items() if not s.get("api")]
    ths += [threading.Thread(target=fetch_palmonas, args=(b, s, run_id, rules, prods, sites, bests, prev.get(b), date_by[b],
                                                          depth.get(b), not a.no_bestsellers and b in best), daemon=True)
            for b, s in shops.items() if s.get("api") == "palmonas"]
    if not a.no_bestsellers:
        # best-seller lists run in the same per-site queue, so a site still sees one request at a time
        ths += [threading.Thread(target=fetch_bestsellers, args=(b, colls, depth.get(b), run_id, bests, sites), daemon=True)
                for b, colls in best.items() if b in shops and not shops[b].get("api")]
    for t in ths: t.start()
    for t in ths: t.join()

    ref.executemany(f"insert or replace into snap_products values ({','.join('?' * 20)})", [r for rows in prods.values() for r in rows])
    ref.executemany(f"insert or replace into snap_bestsellers values ({','.join('?' * 8)})", [r for rows in bests.values() for r in rows])
    ref.executemany(f"insert into refresh_sites values ({','.join('?' * 10)})", sites)

    # a whole store moving by one percentage at once is the wrong country's price list, not a repricing:
    # count no changes for it and keep its last good list for next time
    for i, s in enumerate(sites):
        if s[3] == "products" and s[4] == "ok":
            why = market_shift(prods.get(s[1], []), prev.get(s[1]))
            if why:
                sites[i] = s[:4] + ("wrong market",) + s[5:9] + (why,)
                print(f"  {s[1]}: {why}; no changes counted", flush=True)
    ref.execute("delete from refresh_sites where run_id=?", (run_id,))
    ref.executemany(f"insert into refresh_sites values ({','.join('?' * 10)})", sites)

    changes = []
    st = {(s[1], s[3]): s for s in sites}
    for b, rows in prods.items():
        s = st.get((b, "products"))
        live_ok = bool(rows) and s and s[4] == "ok"
        changes += diff_products(run_id, against_by[b], date_by[b], b, rows, prev, prev_capped, bool(s and s[7]), live_ok)
        changes += diff_bestsellers(run_id, against_by[b], b, bests.get(b, []), prev_bs, rows)
    ref.executemany(f"insert into refresh_changes values ({','.join('?' * 16)})", changes)

    # the day's silver rate for the margins page (one request to IBJA); never stops the refresh
    try:
        import silver_rate
        found, new_rates, why = silver_rate.update(ref)
        print(f"Silver rate: {why}" if why else f"Silver rate: {found} IBJA rows, {new_rates} new", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"Silver rate: not updated ({e})", flush=True)

    kinds = Counter(s[4] for s in sites if s[3] == "products")
    ref.execute("insert or replace into refresh_runs values (?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, started, now(), against, against_date, kinds["ok"] + kinds["partial"], kinds["blocked"], kinds["failed"],
                 sum(len(r) for r in prods.values()), len(changes), "; ".join(f"{b}: {w}" for b, w in skipped.items())))
    ref.commit()

    rep = write_report(ref, run_id, against, against_date, skipped)
    ref.close()
    main_db.close()

    # keep the raw answers of the last few runs only (the parsed snapshot stays in refresh.db)
    old_runs = sorted(p for p in RUNS.iterdir() if p.is_dir())[:-KEEP_RAW]
    for p in old_runs:
        shutil.rmtree(p, ignore_errors=True)

    c = Counter(x[3] for x in changes)
    print("Changes: " + ", ".join(f"{k} {v:,}" for k, v in c.most_common()), flush=True)
    print(f"Report: {rep}", flush=True)


if __name__ == "__main__":
    main()
