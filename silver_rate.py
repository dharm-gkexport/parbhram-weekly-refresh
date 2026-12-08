"""Silver rate: read IBJA's published silver 999 rates and keep them in hub/refresh/refresh.db.

    py -I hub\\refresh\\silver_rate.py        # one request to ibjarates.com, then reload page 10

The research's base case (unit_economics_inputs UI-01, ₹139.93/g on 4 Dec 2026) is IBJA's PM silver 999
rate per kg x 0.925 / 1000 (151,276 x 0.925 / 1000 = 139.93), without 3% GST. The same rule is used here,
so the dashboard's margins page can start from the latest rate instead of the 4 Dec one.

IBJA's home page lists the last few published days (AM and PM). Each run adds any day not seen yet.
Also run by refresh.py (the weekly refresh); a failure here never stops the refresh.
"""
import re, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "crosscheck"))
sys.path.insert(0, str(HERE))   # in the cloud repo, fetcher.py sits next to this file
import fetcher as F  # noqa: E402

URL = "https://ibjarates.com/"
PURITY = 0.925

SCHEMA = """
create table if not exists silver_rates (
  rate_date text, session text, silver_999_inr_per_kg real, silver_925_inr_per_g real,
  source_url text, fetched_at text, primary key (rate_date, session));
"""


def parse(html):
    """[(YYYY-MM-DD, 'AM'|'PM', silver 999 per kg)] from IBJA's 'previous dates' tables."""
    out = []
    for session in ("am", "pm"):
        i = html.find(f'id="tab-{session}"')
        if i < 0:
            continue
        j = html.find('id="tab-', i + 10)
        block = html[i: j if j > 0 else len(html)]
        for row in re.findall(r"<tr>(.*?)</tr>", block, re.S):
            d = re.search(r"(\d{2})/(\d{2})/(\d{4})", row)
            s = re.search(r'data-label="Silver 999"[^>]*>\s*([\d,\.]+)\s*<', row)
            if d and s:
                v = float(s.group(1).replace(",", ""))
                if 10000 < v < 1000000:   # per kg; anything else is not this table
                    out.append((f"{d.group(3)}-{d.group(2)}-{d.group(1)}", session.upper(), v))
    return out


def update(con, offline=False):
    """Fetch IBJA once and store new days. Returns (rows found, rows new, note)."""
    con.executescript(SCHEMA)
    res = F.get(URL, offline=offline)
    if res.get("status") != 200:
        return 0, 0, f"ibjarates.com: HTTP {res.get('status')} {res.get('blocked') or res.get('note') or ''}".strip()
    rows = parse(res["text"])
    if not rows:
        return 0, 0, "ibjarates.com answered but no silver rows were found (page layout changed?)"
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    have = {(d, s) for d, s in con.execute("select rate_date, session from silver_rates")}
    new = [r for r in rows if (r[0], r[1]) not in have]
    con.executemany("insert or replace into silver_rates values (?,?,?,?,?,?)",
                    [(d, s, v, round(v * PURITY / 1000, 2), URL, now) for d, s, v in rows])
    con.commit()
    return len(rows), len(new), ""


def latest(con):
    return con.execute("select rate_date, session, silver_999_inr_per_kg, silver_925_inr_per_g from silver_rates "
                       "order by rate_date desc, session desc limit 1").fetchone()


def main():
    import tempfile
    db = HERE / "refresh.db"
    with tempfile.TemporaryDirectory() as tmp:   # a fresh cache, so the page is fetched now, not reused
        F.configure(cache_dir=Path(tmp), tag="silver rate")
        con = sqlite3.connect(db)
        found, new, note = update(con)
    if note:
        sys.exit(note)
    d, s, kg, g = latest(con)
    print(f"IBJA silver: {found} rows on the page, {new} new. Latest {d} {s}: Rs {kg:,.0f}/kg (999) = Rs {g:.2f}/g for 925")
    con.close()


if __name__ == "__main__":
    main()
