"""Weekly cloud run (GitHub Actions). Runs refresh.py against the seed, compares each brand with its
last good run (kept in state/last_good.json.gz), and saves only the results:

    runs/<run_id>/run.json, sites.csv, changes.csv.gz, silver.csv (IBJA silver rates), report.md
    state/last_good.json.gz      each brand's latest good product list (what next week compares with)
    LATEST.md                    the newest report
    logs/blocked.log             any site that refused us (never retried)

Raw page answers are thrown away after the run. Standard library only.
"""
import csv, gzip, io, json, shutil, sqlite3, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import refresh as R  # noqa: E402  (for the table layout only)

TMP = ROOT / "tmp"
STATE = ROOT / "state" / "last_good.json.gz"


def load_state():
    if STATE.exists():
        return json.loads(gzip.decompress(STATE.read_bytes()))
    return {"brands": {}}


def seed_tmp_db(state):
    """A throwaway refresh.db holding each brand's last good run, so refresh.py compares with it."""
    db = TMP / "refresh.db"
    con = sqlite3.connect(db)
    con.executescript(R.SCHEMA)
    for brand, s in state["brands"].items():
        con.execute("insert or ignore into refresh_runs (run_id, started_at, finished_at) values (?,?,?)", (s["run_id"], s["started_at"], s["started_at"]))
        con.execute("insert into refresh_sites values (?,?,?,?,?,?,?,?,?,?)", (s["run_id"], brand, "", "products", "ok", 0, len(s["products"]), s["capped"], None, "from state"))
        con.executemany(f"insert or replace into snap_products values ({','.join('?' * 20)})", s["products"])
        con.executemany(f"insert or replace into snap_bestsellers values ({','.join('?' * 8)})", s["bestsellers"])
    con.commit()
    con.close()
    return db


def main():
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir()
    seed = TMP / "seed.db"
    seed.write_bytes(gzip.decompress((ROOT / "seed" / "seed.db.gz").read_bytes()))
    state = load_state()
    db = seed_tmp_db(state)
    c0 = sqlite3.connect(db)
    before = {r[0] for r in c0.execute("select run_id from refresh_runs")}
    c0.close()

    subprocess.run([sys.executable, "-I", str(ROOT / "refresh.py"), "--bot", "--main-db", str(seed), "--ref-db", str(db),
                    "--runs-dir", str(TMP / "runs"), "--reports-dir", str(TMP / "reports"), "--block-log", str(ROOT / "logs" / "blocked.log"),
                    *sys.argv[1:]],   # e.g. --brands "Storkstone" for a quick test
                   check=True)

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    run_id = [r["run_id"] for r in con.execute("select run_id from refresh_runs where finished_at is not null order by run_id")
              if r["run_id"] not in before][-1]
    out = ROOT / "runs" / run_id
    out.mkdir(parents=True, exist_ok=True)
    run = dict(con.execute("select * from refresh_runs where run_id=?", (run_id,)).fetchone())
    (out / "run.json").write_text(json.dumps(run, indent=1), encoding="utf-8")

    def write_csv(path, sql, gz=False):
        cur = con.execute(sql, (run_id,))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([d[0] for d in cur.description])
        w.writerows(cur.fetchall())
        data = buf.getvalue().encode("utf-8")
        path.write_bytes(gzip.compress(data, mtime=0) if gz else data)

    write_csv(out / "sites.csv", "select * from refresh_sites where run_id=?")
    write_csv(out / "changes.csv.gz", "select * from refresh_changes where run_id=?", gz=True)
    # IBJA silver rates read in this run (the throwaway database holds only these)
    write_csv(out / "silver.csv", "select * from silver_rates where ? is not null")
    rep = (TMP / "reports" / f"refresh-{run_id}.md").read_text(encoding="utf-8")
    (out / "report.md").write_text(rep, encoding="utf-8")
    (ROOT / "LATEST.md").write_text(rep, encoding="utf-8")

    # next week compares with this run for every brand that came back whole; the others keep their old list
    for s in con.execute("select brand, capped from refresh_sites where run_id=? and kind='products' and status='ok'", (run_id,)):
        prods = [list(r) for r in con.execute("select * from snap_products where run_id=? and brand=?", (run_id, s["brand"]))]
        for p in prods:
            p[6] = ""  # tags are not needed to compare, and are most of the size
        state["brands"][s["brand"]] = {
            "run_id": run_id, "started_at": run["started_at"], "capped": s["capped"], "products": prods,
            "bestsellers": [list(r) for r in con.execute("select * from snap_bestsellers where run_id=? and brand=?", (run_id, s["brand"]))]}
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_bytes(gzip.compress(json.dumps(state, separators=(",", ":")).encode("utf-8"), mtime=0))
    con.close()
    shutil.rmtree(TMP)
    print(f"Saved runs/{run_id} and state for {len(state['brands'])} brands")


if __name__ == "__main__":
    main()
