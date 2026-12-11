# Ward 81 Civic Platform (pilot)

Flask + SQLite. One backend and one database serve residents (phone) and the ward team (laptop).

## What you need to get the HTTPS pilot link
1. A hosting account that runs a Docker or Python web service **with a persistent disk** (free tiers that wipe the disk will lose data).
   `render.yaml` is ready for Render (Starter plan + 1 GB disk). Railway, Fly.io or any VPS also work; see the Dockerfile.
2. Push this folder to a private GitHub repo, then create a Render "Blueprint" from it.
3. Set these environment variables:
   - `BASE_URL`  the final https URL, no trailing slash (used in check-in message links and Channel updates)
   - `PILOT_CODE`  a secret access code. Testers open `https://YOUR-URL/?k=CODE` once (it sets a cookie). Without it the site shows a gate.
   - `STAFF_PASSWORD`  password for the first staff user. `STAFF_USER` defaults to `councillor`.
   - `SECRET_KEY`  random string (Render can generate it)
4. Keep to **one worker** (the Procfile/Dockerfile already do): the check-in scheduler runs inside the app and ticks once a minute.
   Optional: also set `CRON_KEY` and call `GET /internal/tick?key=...` from any scheduler as a backup.

Sign in at `/staff/login`. Rename the four placeholder WhatsApp groups at Staff > Groups and add your own test number there (test recipients).

## Map
The supplied PDF is georeferenced (EPSG:32736). `tools/make_tiles.py` warped it into web tiles (static/tiles) and `tools/trace_boundary.py` traced the red ward outline into `static/ward81_boundary.geojson`. Re-run both if you supply a new PDF. `Ward81_Map.tif` / `Ward81_Boundary.gpkg` were never received; if you send them, the boundary can come from the .gpkg exactly instead of from the image.

## Tests
`python3 tests/test_pilot.py` runs the pilot scenarios A, B, C (data side), D, E against a throwaway database.

## Not connected / simulated
- WhatsApp check-ins are SIMULATED and labelled so (no provider connected). Real sending needs a WhatsApp Business API account/provider; see `provider_send` in core.py.
- Entity escalations and Channel updates are copy-and-paste by design; nothing is sent to your groups or Channel.
