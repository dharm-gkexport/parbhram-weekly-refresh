"""Polite fetcher for the cross-check (step 3).

Rules it enforces (from the brief and the dev pack's KICKOFF):
- robots.txt is read first for every site; a disallowed URL is never fetched (logged as a block)
- one request every 3 to 5 seconds per site (sites run in parallel, never one site in parallel)
- no Amazon or Flipkart at all, no logins, no captcha solving
- a block (403, 429, captcha, robots) is logged to hub/logs/blocked.log and never retried or worked around
- every answer is cached in hub/crosscheck/cache, so a rerun does not hit the sites again
"""
import gzip, hashlib, json, random, re, threading, time, urllib.error, urllib.parse, urllib.request, urllib.robotparser, zlib
from datetime import datetime, timezone
from pathlib import Path

HUB = Path(__file__).resolve().parents[1]
CACHE = HUB / "crosscheck" / "cache"
BLOCK_LOG = HUB / "logs" / "blocked.log"
UA_TOKEN = "Claude-User"   # same agent token the research team used; robots.txt rules are read for it
UA = "Mozilla/5.0 (compatible; Claude-User/1.0; +https://support.anthropic.com)"
NEVER = ("amazon.", "flipkart.", "media-amazon.")   # brief: no Amazon or Flipkart
DELAY = (3.0, 5.0)

_host_locks, _host_last, _robots = {}, {}, {}
_glock = threading.Lock()
TAG = "step3 cross-check"   # the job name written in blocked.log


COOKIE = None   # e.g. Shopify's own country choice, so a server abroad sees the Indian price list


def configure(cache_dir=None, tag=None, ua=None, ua_token=None, block_log=None, cookie=None):
    """Point the fetcher at another cache folder (the refresh uses a fresh one per run, so it always
    reads the live sites, robots.txt included), another job name for blocked.log, and, for the
    unattended weekly job in the cloud, its own honest user agent (robots.txt is then read for that name)."""
    global CACHE, TAG, UA, UA_TOKEN, BLOCK_LOG, COOKIE
    if cookie:
        COOKIE = cookie
    if cache_dir is not None:
        CACHE = Path(cache_dir)
        _robots.clear()
    if tag:
        TAG = tag
    if ua:
        UA = ua
    if ua_token:
        UA_TOKEN = ua_token
        _robots.clear()
    if block_log:
        BLOCK_LOG = Path(block_log)


def host_of(url):
    return urllib.parse.urlsplit(url).netloc.lower()


def _cache_path(url):
    return CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".json.gz")


def log_block(url, reason):
    BLOCK_LOG.parent.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} | {TAG} | {host_of(url)} | {url} | {reason}\n"
    with _glock, open(BLOCK_LOG, "a", encoding="utf-8") as f:
        f.write(line)


def _raw_get(url, timeout=40):
    hdr = {"User-Agent": UA, "Accept-Encoding": "gzip, deflate", "Accept": "*/*", "Accept-Language": "en-IN,en;q=0.9"}
    if COOKIE:
        hdr["Cookie"] = COOKIE
    req = urllib.request.Request(url, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, data, headers, final = r.status, r.read(), r.headers, r.geturl()
    except urllib.error.HTTPError as e:
        status, data, headers, final = e.code, e.read() or b"", e.headers, url
    except Exception as e:  # network error, timeout
        return {"status": 0, "text": "", "error": f"{type(e).__name__}: {e}", "final_url": url}
    enc = (headers.get("Content-Encoding") or "").lower()
    try:
        if enc == "gzip": data = gzip.decompress(data)
        elif enc == "deflate": data = zlib.decompress(data)
    except Exception:
        pass
    ctype = headers.get("Content-Type") or ""
    m = re.search(r"charset=([\w-]+)", ctype)
    text = data.decode(m.group(1) if m else "utf-8", errors="replace")
    return {"status": status, "text": text, "content_type": ctype, "final_url": final}


def _wait_turn(host):
    with _glock:
        lock = _host_locks.setdefault(host, threading.Lock())
    lock.acquire()
    gap = random.uniform(*DELAY)
    wait = _host_last.get(host, 0) + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    return lock


def _done(host, lock):
    _host_last[host] = time.time()
    lock.release()


def robots_allows(url):
    host = host_of(url)
    scheme = urllib.parse.urlsplit(url).scheme or "https"
    if host not in _robots:
        rurl = f"{scheme}://{host}/robots.txt"
        cp = _cache_path(rurl)
        if cp.exists():
            res = json.loads(gzip.decompress(cp.read_bytes()))
        else:
            lock = _wait_turn(host)
            try:
                res = _raw_get(rurl)
            finally:
                _done(host, lock)
            res.update(url=rurl, fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            CACHE.mkdir(parents=True, exist_ok=True)
            cp.write_bytes(gzip.compress(json.dumps(res).encode()))
        rp = urllib.robotparser.RobotFileParser()
        if res["status"] == 200:
            rp.parse(res["text"].splitlines())
        elif res["status"] in (401, 403):
            rp.disallow_all = True
        else:
            rp.allow_all = True
        _robots[host] = rp
    return _robots[host].can_fetch(UA_TOKEN, url)


CHALLENGE_TITLE = re.compile(r"just a moment|attention required|access denied|are you a robot|verify you are human|security check|captcha|request blocked|pardon our interruption", re.I)


def is_challenge(status, html_text):
    """A challenge page, not a page that merely carries a captcha script (Wikipedia's edit config,
    a newsletter form's reCAPTCHA): the title says so, or Cloudflare's challenge marker is there,
    or the page has almost no readable text and talks about a captcha."""
    if status not in (200, 503):
        return False
    t = html_text or ""
    m = re.search(r"<title[^>]*>(.*?)</title>", t[:5000], re.S | re.I)
    if m and CHALLENGE_TITLE.search(m.group(1)):
        return True
    low = t[:20000].lower()
    if "cf-chl" in low or "challenge-platform" in low and len(page_text(t)) < 3000:
        return True
    return len(page_text(t)) < 1500 and ("captcha" in low or "verify you are" in low)


def get(url, offline=False):
    """Return {status, text, fetched_at, final_url, blocked?, note?}. Never raises."""
    url = url.strip()
    cp = _cache_path(url)
    if cp.exists():
        res = json.loads(gzip.decompress(cp.read_bytes()))
        if "captcha/challenge" in (res.get("blocked") or "") and not is_challenge(res.get("status"), res.get("text")):
            res.pop("blocked")  # cached under the old, too-broad captcha test: it was a normal page
            res["note"] = "full page (an earlier run misread a captcha script on it as a block)"
            cp.write_bytes(gzip.compress(json.dumps(res).encode()))
        return res
    if offline:
        return {"status": None, "text": "", "note": "not in cache (offline run)"}
    host = host_of(url)
    if any(n in host for n in NEVER):
        return {"status": None, "text": "", "note": "not fetched: our rule is no Amazon or Flipkart", "url": url}
    if not robots_allows(url):
        log_block(url, "robots.txt disallows this path for " + UA_TOKEN)
        res = {"status": None, "text": "", "blocked": "robots.txt disallows", "url": url}
    else:
        lock = _wait_turn(host)
        try:
            res = _raw_get(url)
        finally:
            _done(host, lock)
        res["url"] = url
        if res["status"] in (401, 403, 429) or is_challenge(res["status"], res["text"]):
            res["blocked"] = f"HTTP {res['status']}" + (" (captcha/challenge page)" if res["status"] in (200, 503) else "")
            log_block(url, res["blocked"] + "; not retried")
    res["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if res.get("status") is not None or res.get("blocked"):
        CACHE.mkdir(parents=True, exist_ok=True)
        cp.write_bytes(gzip.compress(json.dumps(res).encode()))
    return res


def get_many(urls, offline=False, progress=None):
    """Fetch many URLs: sites in parallel, each site one at a time at 3-5 s. Returns {url: result}."""
    by_host = {}
    for u in dict.fromkeys(u.strip() for u in urls if u):
        by_host.setdefault(host_of(u), []).append(u)
    out = {}

    def run(us):
        for u in us:
            out[u] = get(u, offline)
            if progress: progress(u, out[u])

    threads = [threading.Thread(target=run, args=(us,), daemon=True) for us in by_host.values()]
    for t in threads: t.start()
    for t in threads: t.join()
    return out


def shopify_all(base_json_url, max_pages=60, offline=False):
    """All products from a Shopify /products.json (or /collections/x/products.json), paged 250 at a time."""
    base = base_json_url.split("?")[0]
    products, pages = [], []
    for p in range(1, max_pages + 1):
        url = f"{base}?limit=250&page={p}"
        res = get(url, offline)
        pages.append((url, res.get("status"), res.get("blocked")))
        if res.get("status") != 200:
            break
        try:
            batch = json.loads(res["text"]).get("products", [])
        except Exception:
            break
        products.extend(batch)
        if len(batch) < 250:
            break
    return products, pages


_TAG = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.S | re.I)


def page_text(html):
    """Visible-ish text of a page, lower case, spaces collapsed. Keeps JSON-LD and inline JSON text too,
    because many shops put prices and reviews there."""
    import html as h
    t = re.sub(r"<style[^>]*>.*?</style>", " ", html, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = h.unescape(h.unescape(t))
    t = t.replace("\\u0026", "&").replace("\\/", "/").replace("\\n", " ")
    return re.sub(r"\s+", " ", t).lower()
