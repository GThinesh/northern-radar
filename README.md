# Karaikal Radar Archive 

Archives the IMD Karaikal radar loop, which IMD only keeps ~3h online, into a permanent day-wise (IST) replay gallery.

- Source: `https://mausam.imd.gov.in/Radar/animation/Converted/KKL_MAXZ.gif` (animated, ~3h history)
- Live gallery: `docs/index.html` (served via **Settings → Pages → Deploy from branch → `main` → `/docs`**)
- Covers rain over South India / Northern Sri Lanka. Times everywhere are IST.

## How it works

- `.github/workflows/kkl-cron.yml` runs hourly (`5 * * * *`) + manual `Run workflow` (`workflow_dispatch`).
  Installs `requirements.txt` + `tesseract-ocr`, runs `scripts/fetch_kkl.py`, rebuilds the index, commits `docs/archive` + `docs/data/index.json` with rebase-retry push.
- `scripts/fetch_kkl.py` downloads the GIF and decodes it **in memory** (raw `*.gif` is never committed):
  - extracts unique frames to `frames/HHMMSS_NNN.png` (original resolution, lossless PNG), filed under **each frame's own clock-derived IST date** (so 22:xx IST frames from a post-midnight snapshot land on the previous day)
  - dedupes via masked hash (timestamp box blacked out), in-GIF repeats, cross-snapshot + previous-day tail, and whole-blob sha (identical re-downloads are index-only noops unless `--force`)
  - timestamps each frame by OCR-ing the clock overlay with Tesseract (cached in `frames.json` as `ocr_v` + `t_utc`; unreadable frames are interpolated at ~10 min cadence, last resort snapshot time; future-dated misreads are clamped back whole days)
  - writes per day: `frames.json` manifest (`hashes`, `frames`, `slots` per 30-min IST slot, `stats`, `blob_shas`, `ocr` cache). Frames-only — no `daily.gif` / `strip.png` / `*_last.png`.
  - rebuilds `docs/data/index.json` (`radar`, `source`, `updated_ist`, per-day `slots`/`frames`, sorted newest-first)
- `docs/index.html` + `docs/app.js` + `docs/style.css` is the gallery: day stepper + `?date=YYYY-MM-DD` deep link, hero scope viewer, play (900 ms), scrub slider, filmstrip timeline, 24h coverage tick + needle, light/dark Scandinavian theme (persisted), keyboard (space / ←→ frame / shift+←→ day) + touch swipe, lightbox expand. Timeline runs on `frames`/`slots`.
- `docs/bg-lab.html` is a prototype-only scope-background lab (10 ideas); nothing live changes until a winner is applied to `style.css`.
- Rain table (`docs/rain.html` ← `docs/data/rain.json`): `scripts/kkl_db.py` maps dBZ onto every place in **`data/places.json` (single source of truth — add/fix a place there only)**, then `backfill` + `export` refresh `rain.json` + `data/*.csv`. `init` upserts so coordinate fixes propagate to cached DBs.
- Retention: no pruning — every day keeps `frames/` + `frames.json` indefinitely.

## Layout (all under `docs/` so Pages can serve it)

```
docs/archive/YYYY-MM-DD/frames/HHMMSS_NNN.png
docs/archive/YYYY-MM-DD/frames.json
docs/data/index.json
docs/index.html  app.js  style.css  bg-lab.html
```

`requirements.txt`: `requests`, `Pillow`, `pytesseract` (optional — needs the `tesseract-ocr` binary for clock reads; without it all frame times are estimated).

## Run locally

```
pip install -r requirements.txt
sudo apt-get install -y tesseract-ocr   # optional but recommended (frame clock OCR)
python scripts/fetch_kkl.py --test      # dry run to /tmp/opencode/kkl_test, no index rewrite
python scripts/fetch_kkl.py             # real save into docs/
python scripts/fetch_kkl.py --force     # re-ingest even if blob sha already seen
python -m http.server -d docs 8000      # view at http://localhost:8000/?date=YYYY-MM-DD
```

## Notes / limits

- IMD's `mausam.imd.gov.in` is geo-blocked outside India, and GitHub-hosted runners are US-based. `scripts/imd_fetch.py` tries the last successful route cached at `.cache/imd_last_proxy` (restored/saved via `actions/cache`), then the direct download, then the curated known-good proxies in `scripts/india_proxies.txt`, then falls back to racing free Indian proxies from public lists (`proxifly`, `proxyscrape`, `geonode`), returning the first valid GIF. The proxy lists are best-effort; if they dry up, the fallback fails and the step errors. `requirements.txt` includes `PySocks` for socks proxies.
- GitHub Actions cron can lag 5–15 min and pauses after 60 days of repo inactivity — any commit re-enables; `workflow_dispatch` stays for manual/backfill runs.
- Estimated times: frames Tesseract can't read are marked `estimated` (amber dot in the gallery) and interpolated — treat slot times as ±10 min in that case.
- Repo size: no pruning is done, so `docs/archive` grows ~10-20M/day (full-resolution PNGs). Raw GIFs are never committed — only extracted PNG frames — so growth is far slower than committing GIFs, but watch size. Git history keeps every committed blob. If the clone gets heavy, squash history, e.g.:
  ```
  git filter-repo --path docs/archive --invert-paths --path-glob '*-IST.gif' --use-base-name --force
  # or: move archives to an orphan branch
  # (frames/ + frames.json only for new days).
  ```
  If `filter-repo` is unavailable: `git filter-branch` equivalent, or start a fresh orphan `archive` branch for old days.
