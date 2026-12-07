# Refresh 2026-12-07T1242

> **Corrected 7 Dec 2026:** this first cloud run ran from a server in the US, and The Amethyst Store (+15%) and Zavya (+30% on MRPs) showed their international price list. Their rows are not counted. From the next run the job asks for Indian prices, and a store whose prices all move by one percentage at once is set aside the same way.

Run 2026-12-07T12:42:10+00:00 to 2026-12-07T12:48:09+00:00. Compared with: **2026-12-07T1742** (2026-12-07).

- Product lists fetched: 15 sites OK, 0 blocked, 0 failed; 52,954 products now.
- Changes found: 9.

Not refreshed:

- Palmonas: not a Shopify product list; not refreshed

## Changes by type

| Change | All brands | 925 peer products | In ₹1,000-4,999 (925 peer) |
|---|---:|---:|---:|
| back in stock | 3 | 0 | 0 |
| newly seen | 3 | 3 | 2 |
| removed | 3 | 3 | 2 |

'New launch' = not in the previous list and created after it (the creation date, because some stores republish old products daily). 'Newly seen' = not in the previous list but older (for The Amethyst Store mostly the products past the 10,000 rows the research kept). 'Nudged (<2%)' = small moves, usually gold and lab-diamond pieces following the metal rate.

## Per brand

| Brand | Products now | Before | New launches | Removed | Price down | Price up | Best-seller changes |
|---|---:|---:|---:|---:|---:|---:|---:|
| GIVA | 6,077 | – | 0 | 3 | 0 | 0 | 0 |
| House of Diana | 235 | – | 0 | 0 | 0 | 0 | 0 |
| Kicky and Perky | 1,219 | – | 0 | 0 | 0 | 0 | 0 |
| Mooneye | 1,135 | – | 0 | 0 | 0 | 0 | 0 |
| Ornate Jewels | 2,273 | – | 0 | 0 | 0 | 0 | 0 |
| Paksha | 1,542 | – | 0 | 0 | 0 | 0 | 0 |
| Sangeeta Boochra | 5,939 | – | 0 | 0 | 0 | 0 | 0 |
| Shyle | 3,691 | – | 0 | 0 | 0 | 0 | 0 |
| Storkstone | 74 | – | 0 | 0 | 0 | 0 | 0 |
| Taraash | 3,938 | – | 0 | 0 | 0 | 0 | 0 |
| The Amethyst Store | 0 | – | 0 | 0 | 0 | 0 | 0 |
| Touch925 | 2,006 | – | 0 | 0 | 0 | 0 | 0 |
| Trisu | 744 | – | 0 | 0 | 0 | 0 | 0 |
| Unniyarcha | 541 | – | 0 | 0 | 0 | 0 | 0 |
| Zavya | 0 | – | 0 | 0 | 0 | 0 | 0 |
| Zeraki | 927 | – | 0 | 0 | 0 | 0 | 0 |
| thefinebox | 198 | – | 0 | 0 | 0 | 0 | 0 |

## New 925 launches in ₹1,000-4,999 (0)

None.

## Price changes on 925 peer products

None.

## Sites

| Brand | List | Status | Pages | Products | Note |
|---|---|---|---:|---:|---|
| GIVA | products | ok | 25 | 6,077 |  |
| House of Diana | products | ok | 1 | 235 |  |
| Kicky and Perky | products | ok | 5 | 1,219 |  |
| Mooneye | products | ok | 5 | 1,135 |  |
| Ornate Jewels | products | ok | 10 | 2,273 |  |
| Paksha | products | ok | 7 | 1,542 |  |
| Sangeeta Boochra | products | ok | 24 | 5,939 |  |
| Shyle | products | ok | 15 | 3,691 |  |
| Storkstone | products | ok | 1 | 74 |  |
| Taraash | products | ok | 16 | 3,938 |  |
| The Amethyst Store | products | wrong market | 71 | 17,579 | prices +15% on almost every product: the international price list shown to a server abroad; not counted |
| Touch925 | products | ok | 9 | 2,006 |  |
| Trisu | products | ok | 3 | 744 |  |
| Unniyarcha | products | ok | 3 | 541 |  |
| Zavya | products | wrong market | 20 | 4,836 | prices +30% on MRPs on almost every product: the international price list shown to a server abroad; not counted |
| Zeraki | products | ok | 4 | 927 |  |
| thefinebox | products | ok | 1 | 198 |  |
| GIVA | bestsellers | ok | 1 | 250 |  |
| House of Diana | bestsellers | ok | 1 | 31 |  |
| Kicky and Perky | bestsellers | ok | 1 | 92 |  |
| Ornate Jewels | bestsellers | ok | 1 | 75 |  |
| Paksha | bestsellers | ok | 1 | 213 |  |
| Sangeeta Boochra | bestsellers | ok | 1 | 93 |  |
| Shyle | bestsellers | ok | 1 | 43 |  |
| The Amethyst Store | bestsellers | ok | 1 | 99 |  |
| Touch925 | bestsellers | ok | 1 | 250 |  |
| Trisu | bestsellers | ok | 1 | 78 |  |
| Unniyarcha | bestsellers | ok | 1 | 43 |  |
| Zavya | bestsellers | ok | 1 | 250 |  |
| Zeraki | bestsellers | ok | 1 | 7 |  |
| thefinebox | bestsellers | ok | 1 | 33 |  |

Rules kept: robots.txt read fresh for every site; one request every 3-5 s per site; no Amazon or Flipkart; no logins; blocks logged to hub/logs/blocked.log (job 'refresh') and never retried. The dev pack is unchanged.
