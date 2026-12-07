# Parbhram weekly competitor refresh (private)

Every Monday at 6:00 AM India time, GitHub Actions reads the public Shopify product lists of 17 Indian silver
jewellery stores and records what changed since the week before: new launches, removed products, price and MRP
changes, stock, and best-seller lists.

- Newest report: [LATEST.md](LATEST.md). Every week: `runs/<date>/report.md`.
- Run it now: Actions tab, "Weekly competitor refresh", "Run workflow".
- On the laptop: `py -I hub\refresh\cloud_sync.py sync` brings the results into the dashboard (page 12).

Rules the job keeps: robots.txt is read fresh on every site for its own name (ParbhramResearchBot); one request
every 3 to 5 seconds per site; no Amazon or Flipkart; no logins; a site that refuses is written to
`logs/blocked.log` and never retried or worked around. Public product data only.

What is in this repo: the refresh code, `seed/seed.db.gz` (the competitors' public product lists as of 5 Dec 2026,
used as the first point of comparison), `state/` (each store's latest list) and `runs/` (weekly changes).
The research itself, its reports and the dashboard stay on the laptop. Keep this repository private.
