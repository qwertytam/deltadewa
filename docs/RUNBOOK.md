# RUNBOOK

One page, copy-pasteable. Written for a fresh clone six months from now with
nothing memorised. Scope: the M2.3 skeleton — a single Dash container on a
DigitalOcean droplet, reachable only over Tailscale. Provisioning (clicking
in DigitalOcean) is manual; everything below the click is a command.

**M2.6 note:** cron, the offsite backup push, and the weekly digest email
are now live — see §9–§13 below.

**Ownership note (#220, #237):** the container runs as a fixed-UID
non-root user (`docker-entrypoint.sh`), not root — see §1's
`docker compose build` step and §2's sanity check below. §10 has the
full exports/.git ownership invariant #237 fixed.

**Continuity note (#311):** this page is about the **droplet** dying —
§7 covers that recovery. A different scenario, the **operator** being
gone, is covered by
[`docs/continuity-annex.md`](continuity-annex.md) (what the dashboard
and the weekly digest can actually be trusted for once nobody is running
them) and the handbook's [Continuity
Planning](https://qwertytam.github.io/deltadewa-handbook/part-7/continuity-planning/)
page (the decision and the concrete steps — wind down, run off, or
maintain). Neither of those two documents carries this program's actual
broker, accountant, or credentials; that stays in the private ops doc.

---

## 1. First-time setup — provision the droplet

**Size:** one Dash app + QuantLib is CPU-light (analytic pricing, no
lattice/PDE) but the dependency set is heavy on disk and the image build
wants real memory headroom: a small host has failed `docker compose build`
from OOM during the QuantLib wheel install. Provision a droplet of the size
in the private ops doc, running Ubuntu 24.04 LTS, and do not go smaller.

```bash
# (root — droplet console / first SSH as root, right after first boot)

adduser deploy
usermod -aG sudo deploy
su - deploy
```

Everything below this point runs as `deploy` (the `su -` above already
switched you). The Docker and Tailscale installers below are still run as
`deploy`, not root — each script detects it isn't running as root and
re-invokes itself via `sudo` internally, which works because `deploy` has
passwordless-prompted `sudo` from `usermod -aG sudo` above.

```bash
# (deploy)

# Docker + Compose plugin (official convenience script; includes
# docker-compose-plugin, i.e. `docker compose`, not the standalone v1 binary)
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
newgrp docker
docker compose version   # sanity check

# Tailscale
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up        # opens an auth URL — approve in the tailnet admin

# This droplet's Tailscale IP — you will need it for BIND_ADDR below and
# for every bookmark/curl in this doc
tailscale ip -4

# age (#320) — encrypts the nightly offsite backup (§7-§8, §10). Ubuntu
# 24.04 carries it in the default repos; runs entirely on the host, as
# root's own cron, never inside a container (same boundary as the SSH
# deploy key below), so it belongs here with the other host tools, not
# in the Dockerfile.
sudo apt-get update && sudo apt-get install -y age

# Clone
git clone https://github.com/qwertytam/deltadewa.git
cd deltadewa

# BIND_ADDR: docker compose reads this from .env (gitignored, not committed).
# MUST be the Tailscale IP just printed above — never 0.0.0.0. See the
# exposure check (§2) for why this is the actual security boundary.
echo "BIND_ADDR=<tailscale-ip-from-above>" > .env

# config/ips.yaml holds this program's real policy and is gitignored (#245)
# — the clone above does not include it. Copy the template and fill in your
# real numbers before the first build, or the app comes up with no policy
# loaded (§5's "No IPS policy is loaded" screen) rather than failing the
# build. (#279 retired the companion config/dashboard.yaml; the IPS is now
# the only config the app loads.)
cp config/ips.example.yaml config/ips.yaml
# edit config/ips.yaml now

# Build BOTH images explicitly, then start. `docker compose up -d --build`
# on its own only builds/starts `app` — `jobs` is profile-gated (see
# compose.yaml) and Compose excludes non-active-profile services from a
# bare `build` the exact same way it excludes them from `up`, so `--build`
# here would silently leave `jobs` unbuilt. Naming both services on
# `build` still does not start `jobs` — that gate is untouched, and `up`
# below is still bare, so only `app` comes up. This split is the fix for
# #293; every later `docker compose build` in this doc follows the same
# two-service form for the same reason.
docker compose build app jobs
docker compose up -d
```

**cache/ (9b):** the market-data cache is its own bind mount,
`~/deltadewa/cache`, outside `exports/` so it never rides the offsite
backup. Docker creates it on the first `up` and the entrypoint hands it to
the app user, exactly as for `exports/`. It starts empty: run the refresh
once by hand (§11, which needs `.env` populated per §10: the `jobs`
service refuses to start without its SMTP block) so `/health` reads
`CACHED` before the first cron.
**Upgrading a box that has `exports/marketdata-cache/`:** after the deploy
and that first refresh, `sudo rm -r ~/deltadewa/exports/marketdata-cache`
(`sudo`: the entries are app-owned inside a root-owned, sticky `exports/`,
§10). The old copy is now unread, and still committed by the next backup
until it is gone, so confirm with `ls ~/deltadewa/exports`.

**exports/ ownership (#220):** the container runs as a fixed-UID non-root
user, not root, and `docker-entrypoint.sh` chowns the bind-mounted
`exports/` tree to that user on every container start — so a fresh
`exports/` that Docker auto-creates as `root:root` on this first `up`
self-heals immediately, no manual `chown` needed. This only works cleanly
if that fixed UID/GID (default `1000`, matching the first non-root user
`adduser deploy` creates on a fresh Ubuntu box) actually matches `deploy`:

```bash
# (deploy) — confirm before the first docker compose build, or after if
# unsure; a UID/GID mismatch here is why deploy might still see
# Permission denied writing into exports/ directly (scp/mv, §5) even
# though the app itself runs fine
id deploy
# uid=1000(deploy) gid=1000(deploy) ... -> nothing to do, default matches

# If deploy's UID/GID differ from 1000, set them and rebuild:
echo "APP_UID=$(id -u deploy)" >> .env
echo "APP_GID=$(id -g deploy)" >> .env
docker compose build app jobs   # both images take APP_UID/APP_GID as build args
docker compose up -d
```

## 2. The exposure check — mandatory after any ports change

Docker inserts published ports into the `nat` table **ahead of** any
UFW/iptables rule — published ports bypass UFW entirely. `BIND_ADDR` in
`compose.yaml` (not the firewall) is what keeps this off the public
internet. Run both checks below after `docker compose up` and after any
change to `compose.yaml`'s `ports:` line.

```bash
# From a machine OFF the tailnet (e.g. your phone on cellular data, or
# `curl --interface <public-uplink>` from elsewhere): must refuse/timeout
curl -m 5 http://<droplet-public-ip>:8050/health
# expected: "Connection refused" or a timeout — NOT a JSON response

# From a machine ON the tailnet: must succeed
curl http://<tailscale-ip>:8050/health
# expected: {"status":"ok", ...} — read past "status" though: check
# boot_wiring.ips_loaded too (§12, #309). /health returns 200 even when
# degraded, by design, so a bare 200 here doesn't confirm the IPS policy
# actually loaded.
```

If the public-IP curl returns JSON, stop — `BIND_ADDR` is wrong or unset
(falls back to `127.0.0.1`, which is safe, but check `.env` exists and
`docker compose config` shows the tailnet IP, not the fallback, before
assuming anything).

**exports/ ownership sanity check (#220)** — worth running alongside the
above after any fresh `docker compose up`, since both catch a config
problem before it becomes a 3am surprise:

```bash
ls -la ~/deltadewa/exports
# expected: owned by deploy (uid 1000, or whatever APP_UID/APP_GID §1 set),
# not root — confirms docker-entrypoint.sh's chown ran and deploy can
# scp/mv into it directly (§5) without a manual chown workaround
```

## 3. Client setup — what the other users do once

1. Install Tailscale (desktop or mobile — <https://tailscale.com/download>).
2. Sign in with the authorized account (MFA lives on this login, not on
   the app itself).
3. Bookmark: `http://<tailscale-ip>:8050/monitor`

No VPN client config, no port, no password beyond the Tailscale login.

## 4. Routine ops

**One-time, the first deploy past #245 only:** before that tag's
`git checkout`, `config/ips.yaml` and `config/dashboard.yaml` are still
git-tracked on this droplet (#279 has since retired `dashboard.yaml`
altogether — if the droplet is already past #245, back up `ips.yaml` alone
and skip the rest of this step); after it, they're gitignored and no longer
shipped by any tag. `git checkout` deletes a tracked file from the working
tree when the target tag no longer tracks it — so checking out that tag
straight will silently wipe your live policy out from under the running
container. Back the two files up first, checkout, then put them back
(they're untracked from then on, so this is a one-time step, not a
per-deploy one):

```bash
cp config/ips.yaml config/dashboard.yaml /tmp/
git fetch --tags
git checkout <the #245 tag or later>
cp /tmp/ips.yaml /tmp/dashboard.yaml config/
docker compose build app jobs   # COPY config ./config bakes the restored
                                 # files in; name both — §1 explains why
docker compose up -d
```

```bash
# Deploy an update — pull a TAG, not main, so what's running is
# always a known, reviewed point, not whatever HEAD happens to be.
# The tag must already exist: cutting and pushing it is the release
# step in docs/RELEASING.md, done before this one (#450, #451). A
# version that was deployed untagged is recorded in the backup manifest
# by version string only, which names nothing `git checkout` can find.
cd deltadewa
git fetch --tags
git checkout <tag>

# config/ips.yaml is baked in at build time, not live (§5) — a host-side
# edit needs a rebuild before it takes effect. If this tag changed the
# IPS schema (a new required field, a renamed key — the release's
# CHANGELOG entry says so, under "Before deploying"), edit
# config/ips.yaml on the droplet now, before building, or the pre-flight
# check below will fail against a stale-but-otherwise-valid file.
docker compose build app jobs   # name both, or `jobs` drifts — §1, #293

# Validate the freshly-built image's baked config BEFORE cutover, so a
# missing/invalid ips.yaml is caught here rather than as a live "No IPS
# policy is loaded" page. `run --rm`, not `exec`: at this point the OLD
# container is still what `exec` would reach, so only running against
# the image just built actually validates what's about to go live.
# No --strict here: a missing required section or key already fails the
# load (exit 1). --strict also fails on an unrecognised key, which §7's
# restore drill uses it for: a silently-ignored value is exactly what must
# not pass unnoticed there.
docker compose run --rm app python -m deltadewa.ips_config \
    --check config/ips.yaml

docker compose up -d

# Logs
docker compose logs -f app

# Restart (no rebuild)
docker compose restart app

# Health check — read past "status": "ok"; check boot_wiring.ips_loaded
# too (§12, #309). /health returns 200 even when degraded, by design, so
# a bare 200 here doesn't confirm the policy actually loaded.
curl http://<tailscale-ip>:8050/health
```

**The first deploy that carries the 9b cache move (the `./cache` mount)**
needs one extra step: the new cache folder starts empty, so `/health` reads
`market_data` `UNAVAILABLE` (and `status` degraded) until the refresh job
has run once. Run it by hand right after `up -d` (§11; `.env` must already
carry the SMTP block, §10) instead of waiting for the scheduled run, then remove
the old `exports/marketdata-cache` (§1). Later deploys need neither. If the
policy adopts anything from the feed (§4.1), also `docker compose restart
app` after that refresh: the app reads the cache once, when it starts.

Host cron drives the market-data refresh, the weekly digest email, and the
`exports/` backup push automatically — see §9 for the crontab lines, §11 to
run any of them by hand.

### 4.1. The pricing feed: turning it on, overriding it, turning it off (9b)

With a `pricing_feed:` section in `config/ips.yaml` and a non-empty `adopt:`
list, the book is priced on the nightly feed instead of on numbers you typed:
spot and each option's implied volatility from the SPX option chain that
`pricing_feed.chain_source` names, and the risk-free rate from one FRED Treasury series. The dividend
yield is never fetched (put-call parity cannot separate it from funding and
timing) and stays yours. Your typed values stay in `program_state.json`
untouched, as the override and the fallback; a fetched number is never
written to it.

**The data path, and why the app restarts nightly.**

```text
daily    refresh job -> ./cache  (the chain, the rate; §9: 15:00 UTC with
                        marketdata, else 02:30)
then     restart app -> the app reads ./cache ONCE, decides each input's
                        value, and prices every page on it
Mon 15:30 digest job -> reads the same ./cache in its own process and
                        decides the same way
```

**The app reads new prices only when it restarts.** Refreshing a page does
not update them: every page renders the one reading the process took at
start. That is why the cron line in §9 restarts the app right after the
refresh, and why a manual `docker compose run ... refresh` during the day
changes nothing on the pages until the next restart (the Pricing inputs panel
says "A newer chain is cached", names its session and tells you to restart
the app when that is so). The header on `/monitor` and `/design` says when the prices were read
and which close they are from. The restart takes a few seconds; the app is
unavailable for that long, a minute after the refresh.

**Turning it on** (the first time, or after a deploy that changed policy):

1. Edit `config/ips.yaml` on the droplet. If it has no `pricing_feed:`
   section yet, paste the whole section from `config/ips.example.yaml`: all
   six keys (`adopt`, `chain_source`, `rate_series`, `max_quote_age_sessions`,
   `max_spread_pct`, `override_warn_vol_points`) are required, and the
   loader refuses a partial section. Then set `pricing_feed.adopt: [spot,
   risk_free_rate, volatility]` (any subset; `dividend_yield` is refused)
   and `pricing_feed.chain_source`: `marketdata` (MarketData.app, the
   licensed source; needs `MARKETDATA_TOKEN` in `.env`, §10) or `none` (no
   chain: `volatility` cannot be adopted, spot comes from the index close).
   The policy is baked into the image (§4), so rebuild, validate the baked
   file before cutover, then bring it up:
   `docker compose build app jobs`, then
   `docker compose run --rm app python -m deltadewa.ips_config --check
   config/ips.yaml` (a missing required `pricing_feed` key shows up here, not
   as a live "No IPS policy is loaded" page), then
   `docker compose up -d`.
2. With `chain_source: marketdata`, put the token in `.env` first (the
   "MarketData.app, once" paragraph below), or the chain series will fail.
   Run the refresh once by hand so there is a cache (§11; `.env` must carry
   the SMTP block, §10, or the `jobs` service will not start), then
   `docker compose restart app`: the app reads the cache once, when it
   starts, so it prices on nothing it has not been restarted to see.
3. Check: `curl http://<tailscale-ip>:8050/health` shows
   `market_data.resolution.adopting: true`, `book` giving where spot, the
   rate and the dividend yield each came from and `legs` counting the
   options by origin, `resolution_error: null`, and `status: "ok"`;
   `/design`'s **Pricing inputs** panel shows, per input, what prices the
   book, where it came from, what you typed and what the feed says now.
4. Add `; docker compose restart app` after the refresh line in your
   crontab (§9) if you have not already. **With `chain_source:
   marketdata`, move that line to the morning** (§9): MarketData serves a
   session only from 09:30 New York the next trading day, so a run then
   prices the day on the previous close, and a 21:30 run would price it on
   the close before that.

**MarketData.app, once** (with `chain_source: marketdata`): put the API
token in the host's `.env` as `MARKETDATA_TOKEN=...` (§10; the `jobs`
container reads it, the app never needs it), then run the refresh by hand
(§11) and look for `chain: refreshed live` and `mdchain_SPX` in `./cache`.
Use the token from **one machine only**: using it from a second one can
block it for a while.
A missing or rejected token is a failed `chain` series (exit `1`, the
heartbeat still pings) whose log line names the cause; the book then
prices on the last good chain, and then on your values (the table below).
The chain is the **last fully closed session**: on a trading day after
09:30 New York that is yesterday's close; over a weekend it is Thursday's
until Monday 09:30. The header says which close the book is priced on.

**What each input is priced on, and what you are told when the feed fails.**
One effective value per input, each labelled with its origin
(`FETCHED`, `LAST_GOOD`, `OVERRIDE`, `FALLBACK`, `ENTERED`).

A fed value's age is counted in **sessions** behind the newest one its source
could have released (`pricing_feed.max_quote_age_sessions`), never in days:
a weekend, a holiday and the hours before a release add nothing. A healthy
feed reads 0 and each missed session adds 1; `/health` shows
`market_data.feed.<series>.sessions_behind`. The rule for each series is in
`docs/market-data.md`, "Age in sessions".

|Situation|The book is priced on|What you are told|
|---|---|---|
|Normal|Last night's fetched value|The close it is from, in the header and the panel|
|A night's download failed|The last good value, labelled with its date|`STALE` once the cache is older than `market_environment.data_ttl_minutes`: the banner, `/health`, and the digest's `STALE DATA` headline|
|The last good value is more than `pricing_feed.max_quote_age_sessions` behind|Your typed value, graded by when you last confirmed it|The banner: "PRICING FEED DOWN — feed down since <date>; pricing on your value from <date>"; `/health` `status` degraded|
|One option's quote has no bid or ask, is wider than `max_spread_pct`, or cannot be solved|That option alone falls back to your typed IV|The panel names the reason; a never-confirmed typed IV alarms through the existing hand-entered rule|
|The resolving code itself raises|Your typed values, for everything|`/health` `resolution_error` and `status: "degraded"`; the Pricing inputs panel says so; **the app still boots and the weekly email still sends and pings**|

A feed that is only partly down does not stop the dead-man's-switch pings:
the refresh job pings on a partial run (exit `1`, §11), so one failed series
does not read as a dead job. A **total** outage (every series failed, exit
`2`) pings nothing, and the refresh heartbeat alarms (§13): that is the job
telling you it fetched nothing, and the book is meanwhile priced on the last
good data, then on your values (the table above).

**Overriding a number.** On `/design`, **Pricing inputs**: pick the input
(spot, or one option's IV), type your value (spot as an index level, an IV in
percent), **Review**, then **Confirm**. The review says what confirming does
and warns when your number is further from the feed's than
`market_environment.spot_divergence_warn_pct` (spot) or
`pricing_feed.override_warn_vol_points` (an IV). An override lasts **until
you clear it** (pick it again, **Clear my override**, Review, Confirm); it
does not expire. Every active override is listed on `/monitor` and in the
weekly digest with its age and what the feed says today, so it cannot be
forgotten. Overriding spot does not re-solve the options' IVs. To price on
your own risk-free rate, take `risk_free_rate` out of `adopt`.

**Editing the dividend yield.** The same panel, **Dividend yield**: it is
never fetched, so confirm it against the published yield each quarter.
Changing it re-solves every adopted IV at the new yield. The **Mark pricing
inputs reviewed** button (on the provenance panel, not this one) stamps only
the typed values that are pricing the book: it will not stamp a typed number
the feed is hiding.

**Turning it off.** Remove the `pricing_feed:` section (nothing is fetched
and every input is typed), or set `adopt: []` (the feed is fetched and shown,
and nothing is priced on it). Rebuild and bring it up (§4: `docker compose
build app jobs`, then `docker compose up -d`; a plain `restart` keeps the old
image and its old policy). Your typed values
were never touched, so the book prices exactly as before. Drop the
`; docker compose restart app` from the crontab if you like: it does no harm
without a feed.

**Realized carry.** An option whose IV changed source between two weekly
marks (the feed failed, or came back, or this is the first week after
adoption) was re-priced with no trade. Digest section 4 names it and says
part of the figure is a re-pricing, not carry; the figure is still printed.

## 5. Loading your positions

For a bulk or fresh load, the CLI importer is still the right tool — it's
the fastest way to get a whole book in at once, run against the shared
`exports/` state. For adding one or two positions to a book that's already
live, use `/design` instead (§6).

**The importer writes the state *file*, not the running app (#355).** It
runs in its own process (`docker compose exec` starts a fresh one inside
the container) and never touches the live gunicorn worker's memory — the
worker only reads `exports/program_state.json` once, at boot. **A restart
is required after every import** for the change to show up on `/monitor`
or `/design`; skipping it leaves the browser showing the old book with no
error. The importer's own output makes this concrete: after a successful
write it best-effort probes the running worker's `/health` and tells you
plainly whether that worker already reflects the write (it almost never
does) — see that message rather than trusting "Loaded N position(s)..."
alone.

```bash
# 1. Write the portfolio YAML into exports/ (the bind-mounted, stateful
#    directory — see §8). examples/portfolios/spx_protective_put.yaml (in
#    the repo, not on the droplet's bind mount) is the format to copy —
#    scp it up or paste its contents into a new file here.
scp examples/portfolios/spx_protective_put.yaml \
    deploy@<tailscale-ip>:~/deltadewa/exports/portfolio.yaml

# 2. Run the importer inside the container (matches the app's own
#    Python/deps — this is the normal path)
docker compose exec app python -m deltadewa.app.import_portfolio \
    exports/portfolio.yaml

# On the host instead, only if it has a matching Poetry env set up
# (not the normal case for this droplet):
# poetry run python -m deltadewa.app.import_portfolio exports/portfolio.yaml

# Re-importing later refuses to overwrite the existing state unless forced
docker compose exec app python -m deltadewa.app.import_portfolio \
    exports/portfolio.yaml --force

# 3. Restart so the live worker actually picks this up — the import
#    above never reaches it
docker compose restart app
```

Fields worth getting right before importing, or specific panels degrade to
an explicit "unavailable" rather than a number:

- **`underlying_quantity`** — without it, delta-drift/theta-cost/hedge-ratio
  metrics and the offset framing report unavailable rather than a
  fabricated figure.
- **`entry_spot` / `entry_premium`** on each leg — without them, the
  monetization gain basis falls back to an explicit unknown-basis figure
  instead of a computed cost basis.
- **`exercise_style: EUROPEAN`** on every SPX leg — SPX is cash-settled
  European; the American finite-difference path is only correct for
  single-name/SPY and must not be left as the default for an SPX book.

**IPS policy file.** `config/ips.yaml` is baked into the image at build
time (`COPY config ./config` in the `Dockerfile`) — it is *not* on the
`exports/` bind mount, and it's gitignored (#245): the clone doesn't
include it, and `git checkout`/`git pull` never touch it once it exists
here (see §4's one-time note for the transition). If it's missing or
invalid, `/monitor` renders a single "No IPS policy is loaded" screen in
place of the crash-led content (there's no partial-policy state). **That
screen names the parse error itself** (#385) — the missing key or bad
value, verbatim — so you should not need `docker compose logs -f app` for
this failure; the log is the fallback, not the first stop. Note what the
screen also says: the file it is reporting on is the one baked into the
*running container*, which is not the host's copy until you rebuild. To
change it, edit
`config/ips.yaml` directly on the droplet, then rebuild **and cut over** —
a live container won't pick up a host-side edit to it, and there's nothing
to commit or push:

```bash
# 1. Rebuild so the edited file is baked into the image. Name both
#    services, §1, #293: `jobs` bakes in the same `COPY config ./config`
#    and goes just as stale.
docker compose build app jobs

# 2. Cut over — the build alone changes nothing the running container
#    serves. Skipping this leaves the old policy live with no error, and
#    the Verify step below passing against the pre-edit image.
docker compose up -d
```

**Verify:**

```bash
curl http://<tailscale-ip>:8050/health
# expect: "state_loaded": true, and market_data.source/as_of reflecting
# the data's actual freshness. After an ips.yaml edit, check
# boot_wiring.ips_loaded too (§12, #309): /health returns 200 even when
# degraded, by design, so a bare 200 here won't catch a policy file that
# failed to load or a rebuild that was never cut over.
```

Reload `http://<tailscale-ip>:8050/monitor` and confirm:

- the crash-led headline sentence at the top shows real numbers (spot
  move, vol shock, hedge gain, underlying loss, share count) — not zeros
  and not the "No IPS policy is loaded" screen
- the monetization panel shows an actual gain percentage if `entry_premium`
  was set on the puts, or its explicit "No entry price is recorded..."
  sentence if it wasn't
- the as-of stamp under the top banner reflects the data's actual
  freshness, with no STALE/SYNTHETIC/UNAVAILABLE banner unless that's
  genuinely the feed's current state

### 5.1. Start the position history — once, after the first load (#313)

Realized carry (digest §4) is measured from the position history under
`exports/history/`, and **the history knows nothing before the day it
starts**. Start it as soon as the real book is loaded:

```bash
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli init
# history_cli: marked N lots on <date> at <value> — the position history starts here
```

That writes the **opening mark**: the book as it stands, priced once. Legs
already held enter the history at their value in it; their earlier
premiums are deliberately not reconstructed, and every surface says "No
position history before <date>". `init` refuses a second time (exit 1).
If it is never run, Monday's weekly digest starts the history itself,
so a missed step costs a few days of history, not all of it.

From then on, record trades through `/design`'s **Record a trade** block (§6
and §6.1), so realized carry can tie to the statements. A close, a settlement
and a roll are recorded as fills with their price and fees. **Remove** is not
a trade: it is journaled as a **book edit with no fill**, and the digest's §4
(realized carry) lists the period it falls in as not reconcilable. That is
correct, not a bug. To see the latest period's breaks, and any lot the
history does not explain (the digest names the first five breaks since
inception and counts the rest):

```bash
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli status
```

## 6. Adding a position via `/design`

Bookmark `http://<tailscale-ip>:8050/design`. This is the operator's editor
— §5's CLI importer is still the right tool for a bulk or fresh load;
`/design` is for one-off additions to a book that's already live.

- Fill in Strike, Maturity, Quantity (signed: negative for a short leg),
  Type (put/call, defaults to put), Exercise style (defaults from
  `config/ips.yaml`'s pricing exercise style — don't override it for an SPX
  leg), **Entry premium per share** and **Fees**. Both are required, because
  **Add position records a trade**: an opening fill with its price and fees.
  Enter `0` if there were no fees; a blank is refused, since "not captured"
  and "zero" are different things in the history. Trade date is blank for
  today. A maturity on or before today is refused (the program's day, not the
  app's possibly older valuation date). Click **Add position**. Add records at
  once, with no review step: a trade dated on or before the latest weekly mark
  is recorded and the status line carries the warning beside "Added." (see
  "What a back-dated trade does", §6.1).
- **A lot you already hold is not entered here.** It comes in through §5's
  importer, which starts the history at an opening mark. Adding it here would
  record a purchase that did not happen in this period.
- **Structure**: give both legs of a spread the **same tag** when you add them
  (for example the tranche's name). The Roll form, and the roll plan, group
  legs by that tag; an untagged spread is two single legs and has to be rolled
  one at a time.
- There is no in-place edit. **Remove** takes a lot out of the book and
  records a deletion with no cash, so the period it falls in cannot be
  reconciled. Use it for a lot that should never have been in the book (an
  import mistake), not to book a trade: for that use §6.1. **A lot entered
  here with a wrong price or strike cannot be corrected by removing and
  re-adding it:** its opening fill stays in the history, so the purchase would
  be recorded twice. Nothing in the app corrects a recorded fill yet, so enter
  the Add form carefully and check the **Book changes** panel afterwards.
- Underlying quantity has its own field at the top of the BOOK zone; it
  autosaves like every other mutation on this page.
- Every add/remove autosaves immediately to `exports/program_state.json`
  — the same file `/monitor` reads — so there's nothing further to run.

**Verify:** reload `/monitor` — the new position should be in the collapsed
"Position detail" table, and the monetization panel should show a real gain
percentage (the entry premium is recorded with the trade) instead of "No entry
price is recorded...". `/design`'s own PLANNING panels reprice against the change on
their own — there's no Recompute button anywhere on this page.

### 6.1. How to record a roll, a close and an expiry (#446)

Use **Record a trade**, in the BOOK zone below the Positions table (it is in
the page's "jump to" list). Have the broker's confirmation open: you are
entering *each fill*, not the net. This needs the app image built with #446
(§4's `build app jobs` and `up -d`); the Add form showing **Fees** is the
check.

**A roll** (a spread is rolled as one action, if both legs carry the same
structure tag, §6):

1. **Roll** → **Structure**: choose the structure. A tagged spread lists both
   legs under its tag; a single put is a structure of one.
2. For each leg, enter what traded: **Close price per share** and **Close
   fees (enter 0 if none)**, then the replacement: **New strike**, **New
   maturity**, **New quantity (signed)** (blank keeps the old signed
   quantity), **New price per share** and **New fees (enter 0 if none)**.
   A blank fee is refused. If the broker priced the spread as one package,
   enter each leg's executed price from the confirmation. The package net the
   review shows is for checking against the broker's net, and is not stored.
3. **Reason**: ROUTINE for a scheduled roll; MONETIZATION only for a gain
   harvested in stress. It is never inferred later, and it decides whether the
   proceeds reduce gross carry.
4. **Trade date**: blank is today, in the program's timezone (`program.timezone`
   in `config/ips.yaml`, default America/New_York). Entering a roll
   afterwards, give the date it traded. A future date is refused. See "What a
   back-dated trade does", below.
5. **New structure tag** blank keeps each leg's tag, so the legs stay grouped
   for the roll plan.
6. Click **Review roll**. Read the lines: each leg is a close and an open with
   its own cash. Nothing is written yet. Change any field and the confirm
   button goes away, so you review again.
7. Click **Confirm and record roll**. All legs are recorded together or none
   are.

**Verify:** the Positions table shows the new legs and not the old ones, and
the **Book changes** panel (in `/design`'s Planning zone) shows a close and an
open per leg, each marked "(roll)" with its cash. Then run §5.1's
`history_cli status`: the latest period should not list this roll among its
breaks. (The next weekly digest's §4 is the same check, a week later.)

**A close**: **Close** → **Lot**, **Contracts to close** (the **Whole lot**
button fills the size; a partial close is a number you type), **Price per
share**, **Fees (enter 0 if none)**, **Reason**, **Trade date**, then **Review
close** and **Confirm and record close**.

**An expiry**: SPX options are European and cash-settled, so every expiry is a
**settlement**, in the money or not. A lot at or past expiry still in the book
is listed above the forms with a **Settle…** link. In **Settle**: choose the
lot, enter the **Settlement value per share** from the statement (`0` if
worthless), **Fees**, and the **Settlement date** (required, and not before
the lot's expiry: it decides which period the cash falls in), then **Review
settlement** and **Confirm and record settlement**.

**What a back-dated trade does.** The history takes a mark each week (the
Monday digest, §9). A trade has a date and no time, and that mark is taken
while the market is open, so a trade dated **on** the mark's own date goes by
when you record it: recorded before the mark was taken, it is in the week the
mark ends; recorded after, in the next. Neither needs anything from you. (One
recorded before Monday's mark is marked in it at Friday's close, so the move
from that close to your fill sits in the week ending that day and offsets in
the next.) A trade dated **before** the latest mark's date belongs to a
stretch whose marks were taken without it, so realized carry will not tie to
your statements there, and the review warns you (Add has no review, so it
warns in its status line once it has recorded). It may be listed as a break
and it may not (one dated before the history's opening mark is not listed by
any period). Enter trades the week they happen. **Remove** follows the same
rule.

**If you used Remove for a trade.** It cannot be turned into a close
afterwards. A deletion is a book edit with no cash, and the lot is gone from
the book, so there is nothing left to close. The period holding the deletion
stays "not reconcilable", which is the honest answer. Do **not** add the lot
back and close it: that records a purchase that never happened. The history
can hold a correction to a recorded fill (a later record that supersedes it),
but nothing in the app writes one yet, and a deletion cannot be corrected at
all. If it matters for a period you must report, say so in the report rather
than editing the history.

## 7. Recovery — the droplet dies

Target: **under 30 minutes, nothing memorised.** For the *operator*
being gone rather than the droplet — a different scenario, with no
30-minute target — see the Continuity note above.

```bash
# 1. New droplet, repeat section 1 in full, up to (not including) the
#    final `docker compose build app jobs` / `docker compose up -d`.
#    §1's own `cp config/ips.example.yaml config/ips.yaml` step runs as
#    part of this — leave it; step 2b below overwrites it with the real
#    policy. Skipping it isn't a shortcut: later steps (docker compose
#    run, the app itself) expect config/ips.yaml to exist.

# 2a. Restore exports/ from the offsite backup remote (see §8) — clone
#    it directly into the repo's exports/ directory (the bind-mount
#    source). `sudo` is required, not optional: the SSH deploy key this
#    needs (§10) is root-owned 0600 (its path is in the private ops
#    doc), so only a root-privileged clone can authenticate at all. This is also
#    what lands the restored exports/ and exports/.git root-owned,
#    matching the ownership invariant docker-entrypoint.sh now preserves
#    (§10's Ownership note, #237) — `~` still resolves to /home/deploy
#    here (expanded by deploy's own shell before sudo runs), so the
#    destination path is unaffected, only the process's privilege is.
#    The actual remote URL is BACKUP_REMOTE — see private ops doc.
sudo rm -rf ~/deltadewa/exports   # the bind-mount source; §1 hasn't created it yet
sudo git clone <BACKUP_REMOTE — see private ops doc> \
    ~/deltadewa/exports

# 2a-decrypt. What just landed is exports/exports.tar.age -- an
#    age-encrypted archive (#320), not the files themselves. Nothing
#    below (MANIFEST.json included) is readable until this runs. Either
#    of the two escrowed recipients' private keys works — see
#    docs/continuity-annex.md for what the second one is for and where
#    it's meant to be reachable, and §10 below for the mechanism. Only
#    `age` and the private key matter here; the key never lives on this
#    droplet by design, so it comes from wherever you (or the escrow
#    holder) keep it.
# Replace AGE_KEY_FILE below with the path to WHICHEVER private key
# you have to hand -- deliberately either one, since both are valid
# recipients: the operator's own (§10 names it operator-key.txt) or
# the escrowed one (escrow-key.txt) -- there is no "the" key here, and
# you do not need both for an actual recovery, only for §7.1's drill.
# Left as literal text this fails as age's own clear "AGE_KEY_FILE: no
# such file" rather than a `<placeholder>` silently being read by bash
# as an input redirection (see §7.1 step 5's note).
sudo age -d -i AGE_KEY_FILE \
    -o /tmp/exports.tar \
    ~/deltadewa/exports/exports.tar.age
sudo tar -xf /tmp/exports.tar -C ~/deltadewa/exports
sudo rm -f /tmp/exports.tar   # root-owned (age -d ran via sudo above)
#    ~/deltadewa/exports now holds program_state.json, history/,
#    chain-history/, reports/weekly/, and config-backup/ — exactly what
#    backup-exports.sh staged before encrypting, nothing more. It does NOT
#    hold the market-data cache: that is its own mount, ~/deltadewa/cache,
#    outside the backup, and starts empty (step 4 below).

# 2b. Restore the policy file. config/ips.yaml is baked into the image at
#    build time (§4/§5) — it is NOT part of the exports/ bind mount and
#    NOT part of the code checkout in step 1 either (it's gitignored,
#    #245). The only surviving copy is the nightly snapshot
#    ops/backup-exports.sh stages under exports/config-backup/ (#301),
#    which just landed with step 2a above. Read its manifest FIRST:
cat ~/deltadewa/exports/config-backup/MANIFEST.json
#   {"written_by": "backup-exports.sh", "source": "config/ips.yaml",
#    "sha256": "<64 hex chars>", "app_version": "0.9.3",
#    "git_commit": "<40 hex chars, or unknown>",
#    "policy_changed_at": "<UTC timestamp>"}
#
#   `git_commit` is the exact commit the app checkout was on when this
#   policy file was captured, and `app_version` is the version string
#   in that commit's pyproject.toml. This matters because it will
#   usually NOT be whatever tag step 1's plain `git clone` left you on:
#   check out that exact commit now — a policy file always loads on the
#   version it was captured under — get the program running as it was,
#   THEN upgrade forward through §4's normal deploy path, where the
#   release notes carry each schema change. Do not skip straight to the
#   latest tag here; that is what §7.2 below is for, when this version
#   is unavailable.
#
#   Prefer `git_commit`: a version string need not be a tag (0.9.2 was
#   deployed from main and never tagged, #450), and one version spans
#   every commit between two tags. Use the tag only when `git_commit`
#   is "unknown" (a backup from before this field existed, or a
#   checkout the script could not read), and if that tag does not exist
#   either, say so in the drill record and go to §7.2.
cd ~/deltadewa
git fetch --tags
git checkout <git_commit from the manifest above>
#   ...or, only if git_commit is "unknown" and the tag exists:
#   git checkout v<app_version from the manifest above>
cp ~/deltadewa/exports/config-backup/ips.yaml ~/deltadewa/config/ips.yaml

# 3. Bring it up — build both, name both (§1, #293), then start
docker compose build app jobs

# Validate BEFORE cutover, same pre-flight §4 uses for a routine deploy —
# `run --rm`, not `exec`, so this checks the image just built, not
# whatever (if anything) is already running. If this fails, the file
# doesn't load on this version either — see §7.2.
docker compose run --rm app python -m deltadewa.ips_config \
    --check config/ips.yaml

docker compose up -d

# 4. Confirm state actually came back
curl http://<new-tailscale-ip>:8050/health   # state_loaded should be true
# market_data.source reads UNAVAILABLE until the refresh job has run once:
# the market-data cache lives in ~/deltadewa/cache, outside the backup, so
# a restored box starts without it. Populate .env first (§10: the jobs
# service will not start without its SMTP block, and .env is not part of
# the backup), run the refresh by hand (§11), then restart the app so it
# reads the cache (it reads it once, at start; §4.1), and /health reads CACHED —
# a refresh exit of 1 is normal when FRED's VIXCLS lags (§11), so read
# the market_data.series qualities, not just the exit code. Check
# boot_wiring.ips_loaded too (§12, #309): /health returns 200 even when
# degraded, by design, so 200 alone doesn't confirm the restored
# config/ips.yaml actually loaded. If the policy adopts from the feed, also
# read market_data.resolution: adopting should be true and session_date the
# latest close; a restored box that was not restarted after the refresh still
# prices on your typed values, and /health CACHED alone would not show it.

# 5. Confirm the position history came back with exports/ (#313). It
#    should report the SAME start date as before the outage. Do NOT run
#    `history_cli init` here: the history already exists (init would
#    refuse anyway), and starting it again would discard everything
#    measured so far.
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli status
# "No position history before <original start date>." — and any break it
# lists is a real gap in the record, not a restore artefact. A
# HistoryCorruptError naming a line means the restored file is damaged:
# take that file from an earlier backup commit rather than editing it.
```

**Email will fail until the SMTP relay's IP allowlist is updated.** A new
droplet means a new outbound IP, and most transactional-email providers
only accept sends from allowlisted sending IPs — the weekly digest job
fails to send until the new droplet's IP is added on the relay's side
(see private ops doc for which provider and dashboard). This trips the
`DIGEST_HEARTBEAT_URL` alarm (§13) on the next scheduled run, which is
the mechanism that will actually catch it if this step gets missed — but
don't rely on that: add the new IP to the allowlist as part of step 3
above, not after the first missed digest surfaces it.

**`.env` is not restored by any of the above.** It is deliberately never
part of the offsite backup — see §10's "Why `.env` stays out of the
backup." Recreate it from the private ops doc's own copy (kept current
there per §14's quarterly review) before the jobs service can send email
or the backup cron can run on this new droplet.

A backup taken under 1.x and restored onto 2.0.0 needs the same
conversion: run step 4 of "Upgrading 1.x to 2.0.0" (§9) before starting
the app.

### 7.1. Recovery drill — run this before you need it

Run this **from the live droplet**, in a scratch directory outside
`~/deltadewa/exports/` — the real bind mount is never touched, the live
container is never restarted, and nothing here is destructive. Reuses the
`app` image already built on this droplet, so there is nothing new to
build. Fifteen to twenty minutes the first time; a few minutes once it's
routine. See §14 for how often.

1. **Clone the backup to a scratch directory** — never into the real
   `~/deltadewa/exports/` — then **decrypt with BOTH escrowed keys
   independently, and confirm they agree** (#320). This second half is
   the drill's own check that the two-recipient design actually holds,
   not just that *a* key works — an operator running this drill only
   ever has their own key to hand, so exercising the escrowed one here,
   deliberately, is the only place that check happens before a real
   recovery needs it to:

   ```bash
   cd ~/deltadewa
   DRILL=/tmp/deltadewa-drill-$(date -u +%Y%m%d)
   sudo git clone <BACKUP_REMOTE — see private ops doc> "${DRILL}"

   # Replace OPERATOR_KEY_FILE/ESCROW_KEY_FILE below with the two real
   # paths -- §10 names them operator-key.txt/escrow-key.txt when it
   # walks through generating them; see docs/continuity-annex.md for
   # what the escrowed one is and where it's meant to be reachable.
   # Unlike every other AGE_KEY_FILE in this doc, this step genuinely
   # needs BOTH, not either -- it is the one place that checks the
   # escrowed key still works at all. Left as literal text this fails
   # as age's own clear "OPERATOR_KEY_FILE: no such file" rather than a
   # `<placeholder>` silently read by bash as input redirection.
   sudo age -d -i OPERATOR_KEY_FILE \
       -o /tmp/drill-a.tar "${DRILL}/exports.tar.age"
   sudo age -d -i ESCROW_KEY_FILE \
       -o /tmp/drill-b.tar "${DRILL}/exports.tar.age"
   diff /tmp/drill-a.tar /tmp/drill-b.tar && echo "both keys agree"

   sudo tar -xf /tmp/drill-a.tar -C "${DRILL}"
   sudo rm -f /tmp/drill-a.tar /tmp/drill-b.tar
   ```

   Any difference at the `diff` line means the two recipients are no
   longer both valid for the *same* encryption — e.g.
   `BACKUP_AGE_RECIPIENTS_FILE` was edited to swap one out without the
   escrow holder's copy being updated to match. Investigate before
   trusting either decrypt, and before continuing to the steps below —
   they all read files this extraction just produced.

2. **Read the policy manifest** and confirm it's actually current:

   ```bash
   cat "${DRILL}/config-backup/MANIFEST.json"
   ```

   Compare its `sha256` against today's live file:

   ```bash
   sha256sum ~/deltadewa/config/ips.yaml   # or: shasum -a 256 ...
   ```

   Match confirms the nightly snapshot is picking up real edits — this
   *is* #301's acceptance criterion, "a drill confirms recovery
   reproduces the exact live policy." A mismatch means either
   `stage_policy_snapshot()` isn't running (check
   `/var/log/deltadewa-backup.log`), or the host file was edited without
   a rebuild-and-cutover (§4/§5) since the last successful backup run.

3. **Check `program_state.json`'s provenance (#355):**

   ```bash
   grep -A1 '"written_by"\|"exported_at"' "${DRILL}/program_state.json"
   ```

   - `written_by` should read `"app"`. If it reads
     `"import_portfolio_cli"`, the last write into this backup came from
     the CLI importer, not the live worker (#355) — the running app may
     never have loaded what's in this file. Restart `app` on the
     droplet, confirm `/health`'s `state.written_by` reads `"app"`, and
     let the next nightly run recapture it.
   - `exported_at` should be within the last week or so. This is the
     only check here that catches a *frozen* state file:
     `chain-history/` (once the pricing feed is on) and the weekly report
     files churn on their own schedule regardless, so the backup repo
     keeps committing and looks healthy even if `program_state.json`
     itself stopped updating months ago.

4. **Validate the policy on the currently-deployed version** — the
   same-version case, which should be routine:

   ```bash
   docker compose run --rm --no-deps \
       -v "${DRILL}:/restore:ro" app \
       python -m deltadewa.ips_config --check --strict \
       /restore/config-backup/ips.yaml
   ```

   `--strict` here, unlike §4's pre-flight: a drill exists to catch a
   silently-ignored retired key, not just a load failure. Expect exit 0 — this proves today's snapshot loads
   clean on what's actually running.

5. **Exercise a version-skewed restore.** This is the step that changed
   since #301 was filed — several IPS schema changes have shipped since
   (#297 added four required trigger fields, #344 added another, #384
   retired two), so an *old* snapshot will not load on current code.
   Since #320, every commit is one encrypted archive rather than
   `config-backup/ips.yaml` as its own tracked path — walk `exports.tar.age`'s
   history instead, pick an old revision, and decrypt/extract *that one*
   (step 1 already extracted today's):

   ```bash
   sudo git -C "${DRILL}" log --oneline -- exports.tar.age
   # Replace OLD_COMMIT_SHA below with a real sha from the log above.
   # Left as literal text this fails loudly ("OLD_COMMIT_SHA: command
   # not found") rather than the confusing failure a `<placeholder>`
   # produces if pasted as-is — bash reads `<` as input redirection, so
   # `<an old commit>` silently tries to read a file literally named
   # `an`, the command never runs, and nothing downstream notices until
   # a later step trips over a file that was never created.
   sudo git -C "${DRILL}" show OLD_COMMIT_SHA:exports.tar.age \
       > /tmp/old-exports.tar.age
   # Same AGE_KEY_FILE as §7's decrypt step — whichever private key you
   # have (operator-key.txt or escrow-key.txt, §10), either decrypts.
   sudo age -d -i AGE_KEY_FILE \
       -o /tmp/old-exports.tar /tmp/old-exports.tar.age
   mkdir -p /tmp/old-restore
   sudo tar -xf /tmp/old-exports.tar -C /tmp/old-restore
   docker compose run --rm --no-deps \
       -v /tmp/old-restore/config-backup/ips.yaml:/restore/ips.yaml:ro app \
       python -m deltadewa.ips_config --check --strict /restore/ips.yaml
   ```

   **A backup remote old enough to carry pre-#320 commits** (raw files
   tracked directly, no `.age` suffix) can read one of those directly,
   the same way this step worked before #320 —
   `git show OLD_COMMIT_SHA:config-backup/ips.yaml > /tmp/old-ips.yaml`,
   no decrypt step needed for that specific commit. `git log --oneline
   -- exports.tar.age` alone won't surface those — that path didn't
   exist yet — so check `git log --oneline -- config-backup/ips.yaml`
   too if the remote might be old enough.

   **If nothing predates #297 yet** (a backup history still young — a
   freshly-provisioned remote, or one recently migrated to #320's
   format), there is no old snapshot to reach for. That's not a failure
   to fix; skip this step for now and re-run it once the backup has
   enough history, or at the next §14 quarterly review.

   **Expect this to fail** against any revision predating #297 — that is
   the drill working, not a bug. A commit against `crash_scenario_pct`
   still not required, or a schema old enough to predate #384, is the
   easiest one to reach for. If step 5 unexpectedly passes, the schema
   hasn't actually changed since that snapshot — nothing further to do.
   If it fails, that is exactly §7.2's scenario — read it now, before a
   real recovery does.

6. **Record the run** in the private ops doc: date, the backup commit
   sha from step 1, the `app_version` and `git_commit` from step 2, and the outcome of
   steps 4 and 5. Then discard the scratch clone and every step-5
   temp file (all root-owned — `age -d`/`tar` above ran via `sudo`):

   ```bash
   # ${DRILL}/.git is root-owned (the sudo clone in step 1), same as the
   # real exports/.git (§10's Ownership note) — needs sudo to remove.
   sudo rm -rf "${DRILL}"
   sudo rm -rf /tmp/old-exports.tar.age /tmp/old-exports.tar /tmp/old-restore
   ```

### 7.2. If the restored policy won't load

This is the actual recovery scenario for anything but the newest backup
— not a fallback path, the expected one. `--check`'s error names exactly
one problem per run; work through it rather than guessing:

1. **Prefer time-travel over hand-repair.** Check out the commit
   `MANIFEST.json`'s `git_commit` names (or, if that is `unknown`, the
   tag `app_version` names: `git checkout v<version>`, per step 2b
   above) rather than the latest tag. A policy file always loads
   on the version it was captured under — this gets the program running
   exactly as it was. Only fall back to the steps below if that tag is
   genuinely unavailable (a corrupted/incomplete checkout, or a version
   old enough it predates something else you need).
2. **Never seed a live file from `config/ips.example.yaml`.** It carries
   `EXAMPLE VALUE` placeholders (#249/#257) — booting on it runs the
   program on numbers that are not this program's, and nothing in the
   app says so. Keep the restored file as the source of truth throughout.
3. **Add only the fields the error names, one at a time, re-running
   `--check --strict` after each.** For a genuinely new required field
   (#297/#344-class), there is no correct value to invent — mark it
   plainly and move on:

   ```yaml
   rally_monitor_pct: 5.0  # PROVISIONAL — restored 2026-09-02, needs owner review
   ```

   Validate each edit against the already-built `app` image (from step 3
   above) without rebuilding for every field — bind-mount the host file
   in read-only, the same pattern §7.1's drill uses, rather than
   `docker compose run --rm app python -m deltadewa.ips_config --check
   config/ips.yaml`, which would only ever see the image's *baked-in*
   copy, not this in-progress edit:

   ```bash
   docker compose run --rm --no-deps \
       -v "$(pwd)/config/ips.yaml:/restore/ips.yaml:ro" app \
       python -m deltadewa.ips_config --check --strict /restore/ips.yaml
   ```

   Only once this reports no warnings does a real rebuild-and-cutover
   (step 5 below) become worth doing.

4. **Once it loads, resolve every warning `--strict` reported** — not
   just the load failure:
   - An **unrecognised key** most often means one of two things, and
     only a human can tell which: it's genuinely retired (delete it —
     e.g. #384's `strike_drift_max_otm_pct`/`strike_drift_review_fraction`,
     which read as policy and do nothing), or it was **renamed** and the
     checker is reporting the old and new names as two separate,
     unrelated facts (a missing field plus an unrecognised one). 4.2
     renamed `triggers.roll_time_months` →
     `triggers.roll_at_months_remaining`,
     `triggers.delta_drift_warn_pct`/`_action_pct` →
     `triggers.delta_ratio_deviation_warn_pct`/`_action_pct`. For a
     rename, carry the OLD value across under the NEW name — never
     substitute the example's placeholder for a value you actually have.
5. **Rebuild and re-run §4's pre-flight**, then confirm `/health` shows
   both `boot_wiring.ips_loaded` and no unrecognised-key warning you
   didn't knowingly accept.
6. **Every value tagged PROVISIONAL is an open policy decision, not a
   closed recovery step.** File it (an issue, or however this program
   normally tracks open decisions) so it doesn't quietly stay a guess.
   A restore cannot recover a policy value that was never written under
   the new schema — it can only get you to a short, named list of
   decisions instead of a blank page. That is the honest ceiling here.

## 8. What lives where

- **`exports/`** — the only stateful directory that is backed up (the cache
  below is state, but rebuildable). Bind-mounted (not a named
  volume, so `ops/backup-exports.sh` can read it directly off the host
  filesystem — see `compose.yaml`). Contains `program_state.json` (the
  live portfolio + IPS state: **what you typed**, plus your override pins;
  a number fetched from the feed is never written to it, §4.1),
  `exports/chain-history/` (a small daily
  extract of the option chain, written by the refresh job when
  `ips.yaml` has a `pricing_feed` section — about 9 MB a year, backed
  up), `exports/reports/weekly/` (digest + snapshot history),
  `exports/history/` (see below), `exports/config-backup/` (see below),
  and any autosaves.
- **`cache/`** — the market-data cache, **outside `exports/` on
  purpose** (9b): the warmed CBOE/FRED readings and the raw option-chain
  payload (a few MB: the latest session's and the one before), which both `app` and
  `jobs` share via `DELTADEWA_CACHE_DIR=/app/cache`. It is vendor data, so
  it must never be committed or ride the offsite backup; it is gitignored,
  rebuilt by one run of the refresh job, and absent from a restore. See
  `docs/market-data.md` for which readings live in it.
- **`exports/history/`** — the position history (#313), the record
  realized carry is measured from: `events.jsonl` (every fill — open,
  close, settle, each with its price and fees — and every book edit that
  had no fill) and `marks.jsonl` (one mark of the whole book per date it
  was marked, weekly). Append-only and never pruned: about 200 KB a year.
  A third file, `.lock`, is empty: each write holds a lock on it so two
  writers cannot both append (#496). A write that waits 30 seconds for it
  fails with `filelock`'s `Timeout` and writes nothing; run it again once
  the other writer has finished.
  It is **the one file in `exports/` that cannot be rebuilt**, since a
  past fill or mark cannot be recovered after the fact. It rides the
  nightly encrypted backup with everything else. Never edit a line in
  place; a mistyped fill is corrected by a new record (see
  `deltadewa/history_store.py`).
- **`exports/config-backup/`** — a nightly copy of `config/ips.yaml` and
  a small manifest (`ips.yaml`, `MANIFEST.json`: `sha256`, `app_version`,
  `git_commit`, `policy_changed_at`), staged by `ops/backup-exports.sh` on every run
  (#301). This is a **copy for recovery, not a live source** — the app
  never reads it; it only exists so the offsite push carries the
  program's real policy, not just its portfolio state. `config/ips.yaml`
  itself is baked into the image at build time (§4/§5), never
  bind-mounted, so before this it was reachable from nowhere the backup
  cron could see. **Policy travels in this backup; secrets do not** — see
  §10's "Why `.env` stays out of the backup" for the split and the
  reasoning; SECURITY.md has the full argument for why that split is
  safe for this specific private remote.
- **Everything else** — code, the image itself — is rebuildable from
  `git clone` + `docker compose build`. `config/ips.yaml` is the one
  exception: it's gitignored (#245), so a plain `git clone` does *not*
  bring it back — see §7's recovery steps and `exports/config-backup/`
  above for how it actually gets restored.
- **Offsite backup**: `exports/` is *itself* a standalone git repo (nested
  inside this repo's already-gitignored `exports/`, so there's no
  submodule conflict), pushed nightly by root's cron to a private offsite
  git remote (`BACKUP_REMOTE` — see §10, and the private ops doc for
  which host/repo) — see §9 (cron), §10 (the SSH deploy key and the age
  recipients), §12 (verifying the last push). **What that repo tracks
  changed shape in #320**: it no longer holds the raw files listed above
  directly — it holds one `age`-encrypted archive, `exports.tar.age`,
  rebuilt fresh from `exports/`'s own current content on every run that
  actually changed something (`exports/.gitignore`, written by the
  script itself, untracks everything else). A `git clone` of this remote
  now needs a decrypt-then-extract step before any of the files above are
  readable — see §7's "2a-decrypt" and §7.1's step 1. Encrypted to
  **two** independent recipients (either private key alone decrypts it —
  see §10 and `docs/continuity-annex.md` for the escrow half of that).

## 9. Cron setup

Two crontabs, on purpose — see §10 for why the credentials underneath
them are kept apart:

```bash
# deploy's crontab (crontab -e, as `deploy`) — the two jobs run through the
# `jobs` compose service (see compose.yaml); the restart after the refresh
# is the `app` service. The digest reads whatever cache the last refresh left.
# Cron runs in the HOST's local time: check `timedatectl` says UTC, or
# shift the hours below.
mkdir -p ~/deltadewa/logs

crontab -e
# Market-data refresh — seven days a week (CBOE/FRED are closed weekends,
# but a weekend run still re-observes Friday's close and refreshes
# fetched_at; a weekdays-only schedule would leave a 72h gap the TTL
# can't absorb — see deltadewa/marketdata/refresh.py's own docstring).
# The restart after it (9b, §4.1) is how the app picks up each night's
# prices: it reads the cache ONCE, at start, so a page reload does not.
# `;` not `&&`: restart even when the refresh failed, so the app's date
# still rolls forward and it still prices on the last good data.
30 2 * * * cd /home/deploy/deltadewa && docker compose run --rm --no-deps jobs python -m deltadewa.marketdata.refresh >> /home/deploy/deltadewa/logs/refresh.log 2>&1 ; docker compose restart app >> /home/deploy/deltadewa/logs/refresh.log 2>&1
# With pricing_feed.chain_source: marketdata, run it at 15:00 UTC instead
# (10:00 New York in winter, 11:00 in summer: always after the 09:30
# release of the previous session's chain, §4.1). One line, not both.
# MarketData releases a session at 09:30 New York on the next trading day, so
# over a weekend or a holiday there is nothing newer to ask for: a run whose
# newest released session is already cached makes no chain request, logs it,
# and still counts the chain as refreshed (§11 says how to force one).
# 0 15 * * * cd /home/deploy/deltadewa && docker compose run --rm --no-deps jobs python -m deltadewa.marketdata.refresh >> /home/deploy/deltadewa/logs/refresh.log 2>&1 ; docker compose restart app >> /home/deploy/deltadewa/logs/refresh.log 2>&1

# Weekly digest, with delivery — Mondays 15:30 UTC (10:30 New York in winter,
# 11:30 in summer), 30 minutes after the 15:00 refresh and after the 09:30
# release, so an ordinary Monday prices Friday's close. On a Monday market
# holiday Friday's is not released yet: it prices Thursday's close and says
# so. If the refresh is late or has failed it prices what is cached and says
# how many sessions behind that is (and headlines STALE DATA once the cache is
# older than data_ttl_minutes). With the 02:30 line, that run is 13 hours
# earlier. It takes the week's boundary mark during market hours (§6.1), and
# the nightly backup picks the mark up the next morning.
30 15 * * 1 cd /home/deploy/deltadewa && docker compose run --rm --no-deps jobs python -m deltadewa.reporting.weekly_report --send-email >> /home/deploy/deltadewa/logs/weekly_report.log 2>&1
```

**root's crontab — the offsite backup push.** It is separate from
`deploy`'s crontab because the push credential is root-owned (§10). The
script takes two settings: `BACKUP_REMOTE`, which is required (it exits
with an error if unset, #243), and `BACKUP_HEARTBEAT_URL`, which wires up
the third dead-man's-switch check (§13; left unset, the backup still runs
but sends no ping). Neither goes in `.env` or is hardcoded in the script
(§10). Before the first run, `age` must be installed (§1) and
`BACKUP_AGE_RECIPIENTS_FILE` (default
`/etc/deltadewa/backup-age-recipients.txt`, §10) must exist with both
recipients' public keys. The script fails rather than push unencrypted if
either is missing (#320).

**Set the two values in one of these two places.** You don't need both.

**Option A — in `/etc/deltadewa/backup.env`.** Create or edit the file,
and keep it root-owned with mode `0600`:

```bash
sudo mkdir -p /etc/deltadewa
sudoedit /etc/deltadewa/backup.env
sudo chmod 600 /etc/deltadewa/backup.env
```

The script reads the file as shell code, so keep the quotes: without
them, a character such as `&` in a URL breaks the line.

```bash
# /etc/deltadewa/backup.env
BACKUP_REMOTE='<see private ops doc>'
BACKUP_HEARTBEAT_URL='<see private ops doc>'
```

Root's crontab then needs only the schedule line:

```bash
sudo crontab -e
30 3 * * * /home/deploy/deltadewa/ops/backup-exports.sh >> /var/log/deltadewa-backup.log 2>&1
```

**Option B — in root's crontab**, above the schedule line. No
`backup.env` is needed:

```bash
sudo crontab -e
BACKUP_REMOTE=<see private ops doc>
BACKUP_HEARTBEAT_URL=<see private ops doc>
30 3 * * * /home/deploy/deltadewa/ops/backup-exports.sh >> /var/log/deltadewa-backup.log 2>&1
```

If a value is set in both places, the crontab wins (§10). So when you use
Option A, an empty `sudo crontab -l | grep BACKUP_` is expected. A manual
run differs between the two options (§11). The offsite backup does not
carry `backup.env`, so a new droplet needs the values set again, from the
private ops doc.

**Upgrading 1.x to 2.0.0 (once).** 2.0.0 keeps no reader for a 1.x file
format and no default for a policy key 1.x filled in, so the steps go in
this order, in one sitting:

1. **When:** after a Sunday digest has run and the Monday 15:30 UTC after it
   has passed, and before the next Sunday 03:00 UTC (the digest move below
   needs this window, and the files must be converted before 2.0.0's first
   digest).
2. Copy `config/ips.yaml` to a backup outside the checkout (for example
   `cp config/ips.yaml ~/ips.yaml.pre-2.0.0`). Then edit
   `config/ips.yaml` itself, which is what the build bakes in:
   - Add every key of `market_environment`, `sizing`, `vega`,
     `pricing_inputs`, `maturity_buckets` and `maturity_selection` that it
     lacks (#527). Keep any value you already set. For a key you lack, the
     number it ran on before 2.0.0 is the template's
     (`config/ips.example.yaml`), except
     `market_environment.data_ttl_minutes`, which ran on 15 minutes. A key
     the template marks EXAMPLE VALUE is yours to choose (§7.2);
     `data_ttl_minutes` must be longer than the time between refreshes.
   - Replace `pricing_feed.max_quote_age_days` with
     `max_quote_age_sessions` (#519).
   - If `pricing_feed.chain_source` is `cboe`, set `marketdata` or `none`
     (#523).
3. `git fetch --tags && git checkout v2.0.0`, then `docker compose build app
   jobs`, then `docker compose run --rm app python -m deltadewa.ips_config
   --check config/ips.yaml`. A missing key fails here and is named, one
   section at a time: fix it, rebuild and rerun until it loads. Do not
   start the app yet.
4. Stop the 1.x app, so it cannot save a book in the old format after it is
   converted: `docker compose stop app`. Then convert the saved files with
   the new image (the `jobs` container needs `.env`'s SMTP block, §10).
   First a dry run, then `--write`:

   ```bash
   docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_2
   docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_2 --write
   ```

   The dry run counts the weekly snapshots by kind and the books not yet in
   the 2.0.0 format, and writes nothing. `--write` copies those files into
   `exports/upgrade-backup-2.0.0/`, converts them so each reads as 1.x read
   it, then loads every one with 2.0.0's readers. Expect exit 0 and the same
   number of snapshots as before. A file it cannot read stops it before any
   write, and is named. A second run changes nothing. Skipping this step
   matters: 2.0.0's app does not start on a book missing a key, and its
   digest skips every 1.x snapshot with only a warning in its log, which
   shortens its week counts without saying so.

   If `--write` exits 1 with "Converted, but some files do not load", do
   not start 2.0.0: copy the files in `exports/upgrade-backup-2.0.0/` back
   over the converted ones, go back to the 1.x tag (§4, and the
   `ips.yaml` backup), and report the files it named. Otherwise, `docker
   compose up -d`.
5. Move the digest's crontab line and heartbeat schedule (below), and
   delete `cache/chain_SPX.json` and `cache/chain_SPX.prev.json` if they
   exist (#523).
6. Check `/health` (if the app does not come up, `docker compose logs
   app`). Rerun the dry run: it should say `would convert: 0 file(s)` and
   name no problem. After the first Monday digest, which covers 8 days,
   `grep "Skipping unreadable snapshot" logs/weekly_report.log` should find
   nothing. Then `exports/upgrade-backup-2.0.0/` can be deleted.

**Moving the digest from Sunday to Monday (once, upgrading from 1.x).**
Time the edit, or one week comes out wrong:

1. Wait for a Sunday digest, then for the Monday 15:30 UTC after it. Make
   steps 2 and 3 **after that and before the next Sunday 03:00 UTC**. An edit
   made sooner fires a digest the very next day: a one-day period, and every
   "Nth week" count moves up twice.
2. In `deploy`'s crontab, replace the `0 3 * * 0` digest line with the
   `30 15 * * 1` line above.
3. At the heartbeat service, change the **digest** check to the same
   schedule (`30 15 * * 1`, UTC; grace 1 day, §13). Left as a one-week
   period it alarms before the first Monday run. Check that its next expected
   ping is the coming Monday. Some services count from the last ping and show
   the check late as soon as you change it. Do **not** ping its URL by hand to
   clear that: a hand ping reads as a digest that was sent. Leave it, and on
   the first Monday check that the email arrived and the check turned green.

The first period after the move is **8 days**. Weekly and realized carry use
the actual number of days, and the "Nth week" counts count digests, so
neither needs adjusting.

**Log rotation (#244)** — install once, as root:

```bash
sudo cp ops/logrotate-deltadewa.conf /etc/logrotate.d/deltadewa
```

Rotates `~/deltadewa/logs/*.log` and `/var/log/deltadewa-backup.log`
weekly, keeping 8 compressed generations (~2 months) — see the config
file's own header comment for why no `postrotate`/`copytruncate` is
needed here.

## 10. Secrets — three separate homes, don't mix them up

- **`.env`** (repo root, gitignored — `.env.example` is the tracked
  template). Holds `BIND_ADDR` and everything the `jobs` compose service
  needs: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`,
  `REPORT_EMAIL_TO`, `REPORT_EMAIL_FROM`, `REPORT_EMAIL_FROM_NAME`
  (optional, #319 — a friendlier digest From display name; see below),
  `FRED_API_KEY` (reserved, safe to leave blank), `MARKETDATA_TOKEN` (the
  MarketData.app API token, only with `pricing_feed.chain_source:
  marketdata`, §4.1; read by the refresh job alone, never logged),
  `REFRESH_HEARTBEAT_URL`, `DIGEST_HEARTBEAT_URL`. Read into the `jobs`
  container via `env_file: .env`; the six required-for-email vars (not
  `REPORT_EMAIL_FROM_NAME`, which is cosmetic-only) are also declared
  `${VAR:?...}` in `compose.yaml` so a `docker compose run jobs ...`
  fails immediately, at the command line, if `.env` was never populated
  — not three months later inside a Python traceback.

  The email transport (`deltadewa/reporting/email_smtp.py`) is plain
  stdlib SMTP, so the provider is interchangeable — any SMTP relay works
  (Resend, Brevo, Amazon SES, Mailtrap, ...) by changing only these `.env`
  values, no code change; see the private ops doc for which provider and
  port this deployment actually uses. `SMTP_PORT` selects the connection
  mode: `465` is implicit TLS/SMTPS, anything else (typically `587`) is
  STARTTLS. **DigitalOcean blocks outbound traffic on 25/465/587 by
  default** — pick a relay/port combination DigitalOcean leaves open; if
  a droplet's digest job hangs or times out on connect rather than
  failing on auth, check the port before the credentials. If using
  Amazon SES, sandbox mode is fine indefinitely for this use case — just
  verify the two fixed recipient addresses (`REPORT_EMAIL_TO` and
  `REPORT_EMAIL_FROM`) in the SES console rather than requesting
  production access. `REPORT_EMAIL_FROM_NAME` (#319, optional) sets a
  friendlier display name on the digest's From header — e.g. "The Smith
  Family Hedge" instead of a raw relay-assigned address — without
  changing `REPORT_EMAIL_FROM`'s actual sending address, which still
  must stay a verified sender at the relay. Defaults to "Weekly Hedge
  Digest" if left unset.

  **Why `.env` stays out of the backup, and where its recovery copy
  actually lives (#301, re-derived for #320).** `config/ips.yaml` rides
  the nightly offsite push (`exports/config-backup/`, §8) — it's
  policy, not a secret, and #245's own remediation already established
  that distinction for this program. `.env` is different in kind, not
  just in sensitivity: every value in it is a live credential. The
  offsite backup is now `age`-encrypted (#320, below) — but that change
  does **not** move `.env` onto this channel, and the reason is no
  longer only "the backup is plaintext": it's architectural.
  `ops/backup-exports.sh` runs entirely host-side, root's own cron,
  and never touches a container; `.env` is read into the `jobs`
  container via `env_file: .env` by construction. A credential riding
  the backup would be one more live copy of it sitting somewhere it
  doesn't need to, reachable by anyone holding either escrowed
  decryption key — a wider reach than a rotatable secret should have
  for a benefit its own contents don't need. See `SECURITY.md`'s "Why
  the offsite backup carries policy but not secrets" for the full,
  now-re-derived argument. So `.env`'s only recovery copy is still a
  plain copy kept current in **the private ops doc** (§14's quarterly
  review is what keeps it from going stale) — there is no automated
  backup for it, on purpose. Recreating it on a new droplet is a manual
  step in §7.
- **The age recipients file** — `/etc/deltadewa/backup-age-recipients.txt`
  (`BACKUP_AGE_RECIPIENTS_FILE`; default path above), one age **public**
  key per line (`age`'s own `-R`/`--recipients-file` format; blank lines
  and `#` comments ignored). Not secret — a public key reveals nothing
  usable on its own — so unlike the SSH deploy key and `.env` below, this
  file's *content* is fine to read or copy around; only its *effect*
  (which two people can ever decrypt a backup) needs care. Two lines,
  by design (#320):

  1. **The operator's own key.** Generate on any machine, never the
     droplet itself (`age-keygen -o operator-key.txt`; the public key is
     printed to stderr and also the second line of the file), keep the
     private half wherever you keep other durable secrets — never in
     this repo, public or private-ops.
  2. **The escrowed key** (`age-keygen -o escrow-key.txt`, same as
     above), whose private half is deliberately kept somewhere
     reachable *without* the operator — see
     `docs/continuity-annex.md` for what it's for and the handbook's
     Continuity Planning page for where a real program actually stores
     it. Where *this* program keeps it is an operational detail for the
     private ops doc, not this public repo.

  Add both **public** keys to this file, one per line, before the first
  encrypted backup can run — `ops/backup-exports.sh` fails loudly at
  start if the file is missing or empty rather than falling back to an
  unencrypted push. Losing the recipients file itself is not a recovery
  emergency: it only drives future encryptions, and can be rebuilt from
  either party's own public key (`age-keygen -y <private-key-file>`
  reprints it) at any time.
- **The offsite backup SSH deploy key** — a root-owned file, mode `0600`,
  at `<deploy-key-path>` (the real path is in the private ops doc),
  referenced by a `~/.ssh/config` alias so
  `ops/backup-exports.sh` never hardcodes the key path, and by
  `BACKUP_REMOTE` (§9) so it never hardcodes the remote either (#243):

  ```text
  # /root/.ssh/config
  Host backup-remote
      HostName <see private ops doc>
      User git
      IdentityFile <deploy-key-path>
      IdentitiesOnly yes
  ```

  Provisioning (once, manual, same spirit as §1's droplet click-through):
  generate the key (`ssh-keygen -t ed25519 -f <deploy-key-path>
  -N ""`), create a **private** repo on your chosen git host — see private
  ops doc for which provider and the exact repo name — add the key's
  public half as a deploy key with **write** access.

  **Ownership note (#220, fixed by #237):** this cron runs as root, so
  `exports/.git` — and `exports/` itself, the working-tree top —
  end up root-owned. `docker-entrypoint.sh` used to `chown -R` the
  *entire* `exports/` tree, including both of those, to the app user on
  every container start/restart, which silently broke this cron's next
  push: git's dubious-ownership guard (`safe.directory`, default since
  git 2.35.2) checks ownership of **both** the working-tree top and the
  gitdir against the invoking euid, and a mismatch on either one is
  fatal. Fixed in #237 — the entrypoint now chowns everything under
  `exports/` **except** `.git/`, and never touches `exports/` itself; the
  app gets write access via the group bit (`chgrp`, not `chown` —
  invisible to git's owner-based check) instead of ownership.

  **The resulting invariant:** the app owns its data files
  (`program_state.json`, `chain-history/`, `reports/weekly/`); root
  owns `.git/` and `exports/` itself; neither re-owns the other's.
  Restart the container as often as you like, run the backup cron as
  often as you like — neither disturbs the other's ownership.

  **Remote-URL note (#243):** `ops/backup-exports.sh` reconciles
  `exports/.git`'s `origin` against `BACKUP_REMOTE` on **every** run, not
  just at first init — if they differ (e.g. `exports/.git` was created or
  restored with a different URL form than `BACKUP_REMOTE`, such as a
  manual `git clone` during §7's recovery using the HTTPS form of the
  repo URL instead of the SSH alias above), the script runs `git remote
  set-url` itself and logs that it changed, rather than silently pushing
  against a stale remote or hanging on a non-interactive credential
  prompt under cron (no TTY). `BACKUP_REMOTE` itself is required with no
  default or fallback — the script fails loudly at the top if it's unset,
  rather than reusing whatever happened to be configured from a previous
  run.
- **The backup settings file (optional)** — `/etc/deltadewa/backup.env`
  (mode `0600`, root-owned), sourced by `ops/backup-exports.sh` if
  present, before `BACKUP_REMOTE` is even checked for (so this file alone
  is enough to satisfy it). It is one of the two places for `BACKUP_REMOTE`
  and `BACKUP_HEARTBEAT_URL` (§9, Option A), and it can also hold a
  token-based push credential as an alternative to the SSH deploy key
  above. **Never** put the backup-remote credential in
  `.env` — `env_file: .env` is read into the `jobs` container, so
  anything there is exposed to every job command run through it; the
  whole point of a host-side credential (SSH key or this file) is that it
  never enters a container at all. `.env.example` lists `BACKUP_REMOTE`
  and `BACKUP_HEARTBEAT_URL` for discoverability, but the backup cron
  never reads `.env` for the same reason: it's root's crontab, not the
  `jobs` container.

  **The crontab line and this file are not interchangeable (#253):** the
  crontab environment always wins if both set `BACKUP_REMOTE` and/or
  `BACKUP_HEARTBEAT_URL` — `ops/backup-exports.sh` captures whatever the
  environment already had before sourcing `backup.env` and restores it
  afterwards, so the file can only *fill in* a value the crontab left
  unset, never override one. The script logs which source won on every
  run (`BACKUP_REMOTE from environment (overriding backup.env)` or
  `BACKUP_REMOTE from backup.env`), so a mismatch between what you
  expect and what actually ran is visible in the cron log rather than
  silent. Before #253 this was a plain `source`, which has no notion of
  "already set" — it just assigned, so `backup.env` silently clobbered
  an explicit crontab-line value.

This section exists because all three are plausible places to reach for
the same kind of "just add a secret here" instinct — they are
deliberately not interchangeable.

## 11. Running each job manually

```bash
# Market-data refresh. Run it once by hand after the first deploy that
# moves the cache to ./cache (9b), and after any restore (§7 step 4):
# the cache is its own mount, outside exports/, and starts empty.
docker compose run --rm --no-deps jobs python -m deltadewa.marketdata.refresh

# Weekly digest — build only, no email (files land under exports/reports/weekly/)
docker compose run --rm --no-deps jobs python -m deltadewa.reporting.weekly_report --as-of 2026-08-05

# Weekly digest — build and send
docker compose run --rm --no-deps jobs python -m deltadewa.reporting.weekly_report --send-email

# Offsite backup push (root; needs the SSH key from §10). As written, this
# works with /etc/deltadewa/backup.env (§9, Option A). A manual run does not
# see variables set in root's crontab, so with Option B pass them inline:
#   sudo BACKUP_REMOTE='...' BACKUP_HEARTBEAT_URL='...' <same script path>
sudo /home/deploy/deltadewa/ops/backup-exports.sh

# Position history (#313): start it (once), take a mark by hand (e.g. a
# quarter-end boundary; at most one per date), or list what's recorded
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli init
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli mark
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli status
```

**The pricing feed (9b).** With a `pricing_feed:` section in
`config/ips.yaml` the refresh run adds the FRED yield the policy names
(`rate`), and with a chain source also the SPX option chain (`chain`):
seven or eight series instead of six. With `marketdata` the chain is the
last fully closed session, cached raw as `mdchain_SPX` (a few MB), with the
previous session's copy beside it as `.prev`. When the newest released
session is already cached (a weekend, a holiday, a second run the same day)
no chain request is made: the log says `no chain request made`, the entry's
`fetched_at` moves to now, and the series counts as refreshed. To ask again
anyway (the vendor corrected a session you hold), add `--refetch-chain` to
the refresh command. With `chain_source: none`
nothing calls a chain host. A chain download failing
is a partial run (exit `1`): it does not stop the other series or the
heartbeat. After a live
chain fetch the job appends a small daily record to
`exports/chain-history/`; a failure there is logged and never changes the
exit code. With no `pricing_feed:` section neither series is fetched and
nothing is written to `chain-history/`. What the book is priced on, and when
the app reads it, is §4.1: the app reads the cache once, when it starts, so
a refresh run by hand changes nothing on the pages until the app restarts.
To prove the failure path, point the Cboe host at nothing for one run.
`docker compose run` has no `--add-host` flag, so use an override file kept
outside the repo, with `compose.yaml` first so the mounts resolve as usual:

```bash
cat > ~/block-cboe.yaml <<'EOF'
services:
  jobs:
    extra_hosts:
      - "cdn.cboe.com:127.0.0.1"
EOF
docker compose -f compose.yaml -f ~/block-cboe.yaml run --rm --no-deps \
    jobs python -m deltadewa.marketdata.refresh --refetch-chain; echo "exit=$?"
rm ~/block-cboe.yaml
```

Every Cboe reading fails (spot, the skew index, the skew percentile and the
VIX term structure); FRED's (`vix`, `vix_history`, `rate`) do not, and
neither does the chain, which does not come from Cboe. Expect `NOT refreshed`
for the four Cboe series, then `Fetched 4/8 series live` (`Fetched 3/7` with
`chain_source: none`), exit `1` and a heartbeat ping. (`--refetch-chain`
makes the count the same every time: without it, a chain already held counts
as refreshed with no request.) This is a real run: the series that succeed are
written to the live cache, and the refresh heartbeat is pinged. The failed
series' cache files are left as they were. A series reads `STALE` in `/health`
only once its cache is older than `market_environment.data_ttl_minutes`, so
the run's own log and the unchanged cache files are the proof, not `/health`
straight afterwards.

**Market-data refresh exit codes** — a manual `echo $?` after the refresh
command above is a documented diagnosis, not a guess:

|Exit|Meaning|Files/cache written?|Heartbeat pinged?|
|---|---|---|---|
|`0`|Every series refreshed live and read back through the app's own path (#377)|Data cache (every series) + refresh manifest (#378)|Yes|
|`1`|Some series refreshed+verified live, some did not (partial — routine for FRED's VIXCLS lag)|Data cache (the series that succeeded) + refresh manifest|Yes|
|`2`|No series fetched live at all (a fetch failure)|No data cache writes this run — refresh manifest still written, recording an empty series list|No|
|`3`|At least one series fetched live, but none of it reads back through the app's own read path (#377, a write-readability failure — distinct from exit 2: the network worked, the write didn't land somewhere this process's own read path can see)|Data cache write happened but couldn't be confirmed readable + refresh manifest|No|

See `deltadewa/marketdata/refresh.py`'s module docstring for the
authoritative version of this table.

**A chain that never works does not trip the dead-man's switch.** A missing or
rejected `MARKETDATA_TOKEN` leaves the `chain` series failing
every night: exit `1`, and the heartbeat still pings. After any deploy, and
weekly, look for `chain: NOT refreshed` in `logs/refresh.log` and for a
`freshness_reason` naming the chain in `/health` (§12).

**Weekly digest exit codes** — a manual `echo $?` after the command above
is a documented diagnosis, not a guess:

|Exit|Meaning|Files written?|Heartbeat pinged?|
|---|---|---|---|
|`0`|Sent (or, without `--send-email`, built and written)|md/html/snapshot, + the week's mark|Yes — the *only* outcome that pings `DIGEST_HEARTBEAT_URL`|
|`1`|Refused — no IPS policy, or an empty book|Only the week's mark|No|
|`2`|Built and written, but `--send-email` delivery failed (missing/invalid env var, or the SMTP relay rejected it)|md/html/snapshot, + the week's mark|No|
|`3`|Build itself failed (#364) — an input this module does not control raised partway through (provider outage, a repricing edge case)|**No digest file — not even a partial one**, so next week's digest still compares against last week's real snapshot. The week's mark is still written|No. With `--send-email`, a best-effort plain-language failure alert is sent instead (subject `Weekly Hedge Digest — FAILED to build (<date>)`)|

"The week's mark" is one line in `exports/history/marks.jsonl` (#313),
taken before the digest is built and isolated from it both ways: a failed
digest still leaves the week's boundary, and a failed mark is reported in
§4 rather than stopping the digest. A run with `--as-of` set to any day
but today takes no mark, because the book is priced today. A state that
fails to load (exit 3 before the mark step) writes no mark either.

See `deltadewa/reporting/weekly_report.py`'s `main()` docstring for the
authoritative version of this table.

## 12. Verifying the last run succeeded

```bash
# Cron logs
tail -50 ~/deltadewa/logs/refresh.log
tail -50 ~/deltadewa/logs/weekly_report.log
sudo tail -50 /var/log/deltadewa-backup.log

# Latest digest + snapshot files
ls -la ~/deltadewa/exports/reports/weekly/ | tail -5

# Market-data cache freshness (mtimes should track the refresh schedule)
ls -la ~/deltadewa/cache/

# Last backup commit actually pushed
cd ~/deltadewa/exports && git log -1 --format='%H %ci'

# The app's own view of data freshness AND boot-wiring health (#309)
curl http://<tailscale-ip>:8050/health
```

**Read past `"status": "ok"` — check `boot_wiring` too (#309).** `/health`
asserting `state_loaded`/`market_data` presence alone missed #295 for
weeks: `ips_config` and the portfolio object both existed, so a presence
check passed while `default_exercise_style` was never actually wired and
two panels rendered dead. `boot_wiring` is the fix — six explicit,
post-boot assertions on the objects the app actually built (see
`deltadewa/app/health_checks.py` for the full list and why these six):

`status` now covers two things, not one (#393): the boot wiring below,
**and** data freshness. It is still only ever `"ok"` or `"degraded"` —
whichever of the two is at fault, the distinguishing detail is in one of
three sibling fields, all `null` when there is nothing to say:
`provenance_error` and `boot_wiring_error` name a *fault while assessing*
(#381/#395), and `freshness_reason` names a *condition that was assessed
successfully*.

An excerpt — the response also carries `state_loaded`, `state`, and the
two never-merged freshness objects `market_data` and `pricing_inputs`
(the latter two are what the `freshness_reason` bullets below send you
to read):

```json
"status": "ok",
"freshness_reason": null,
"provenance_error": null,
"boot_wiring_error": null,
"boot_wiring": {
  "ips_loaded": {"ok": true, "detail": "ips.yaml loaded"},
  "exercise_style_wired": {"ok": true, "detail": "default_exercise_style=EUROPEAN"},
  "state_persisted": {"ok": true, "detail": "no unsaved changes"},
  "state_file_undisturbed": {"ok": true, "detail": "..."},
  "cache_dir_writable": {"ok": true, "detail": "...", "value": "/app/cache"},
  "cache_manifest_matches": {"ok": true, "detail": "...", "value": {"recorded_cache_dir": "/app/cache", "written_at": "...", "resolved_cache_dir": "/app/cache"}}
}
```

- **`status` can read `"degraded"` while HTTP still returns 200** —
  `/health` stays a liveness probe (never restart-loop the container over
  it); `degraded` means *investigate*, not *the app is down*.
- **`freshness_reason` is non-null when data freshness is what degraded
  `status` (#393).** Two shapes, and they send you to different places:
  `"market_data STALE (oldest series: vix)"` (also `STATIC` or
  `UNAVAILABLE`) is the *machine* half — the refresh job or the provider;
  start at §11's refresh command and its exit code, and at the REFRESH
  heartbeat (§13), which would normally have alarmed first.
  `"market_data STALE (oldest series: chain (pricing feed))"` (or `rate`)
  is the pricing feed (9b, §4.1): an input in `pricing_feed.adopt` is
  priced on that series and it is stale, or more than
  `max_quote_age_sessions` behind and so `UNAVAILABLE` (the book is then priced on your typed values, and the
  banner says so). A chain no input adopts is only listed under
  `market_data.feed`, never counted.
  `"pricing_inputs UNKNOWN (...)"` is the *book* half — a hand-entered
  input (spot, the risk-free rate, the dividend yield, or a leg's IV)
  that has **never** been confirmed, which is what a book predating #367
  looks like. Clear it by reviewing the numbers and using `/design`'s
  confirm-gated *Mark pricing inputs reviewed* control; it will not come
  back on its own, since new positions are stamped at entry.
- **`"status": "ok"` still does not mean the book's hand-entered inputs
  are current — this blind spot is deliberate (#393).** An input that is
  merely *overdue* against `ips.yaml`'s `pricing_inputs` cadence grades
  `AGING`, and `AGING` is intentionally left out of `status`: with the
  shipped `spot_max_age_days: 1`, it is true on most days of a program
  reviewed weekly, so putting it in the headline would leave `/health`
  permanently degraded and train you to stop reading the field. It is
  still reported in full — read `pricing_inputs.worst` and
  `pricing_inputs.entries[*].freshness` in the same response, or just
  look at the provenance banner on `/monitor`. See
  `deltadewa/app/health_checks.py`'s module docstring before changing
  where that line sits.
- **`resolution_error` is non-null when resolving the pricing inputs
  itself failed (9b).** The book is then priced on your typed values for
  everything, `status` reads `"degraded"`, and the app still boots and the
  weekly email still sends. The message names the fault; the log has the
  traceback. `market_data.resolution` reports what the app priced on: how
  many inputs came from each origin (`FETCHED`, `LAST_GOOD`, `OVERRIDE`,
  `FALLBACK`, `ENTERED`), when it read the prices (`resolved_at`, once, at
  start), and `newer_cached_session` when the cache holds a later close
  than the one the app priced on: restart the app to price on it (§4.1).
- **`exercise_style_wired: false`** means `add_position()` will raise for
  any leg with no explicit `exercise_style` — check `pricing.
  exercise_style` is actually present in `config/ips.yaml` (§5).
- **`state_file_undisturbed: false`** is §5's importer notice, restated
  here: `exports/program_state.json` changed since this worker last
  loaded or saved it (almost always the CLI importer having just run) —
  restart to pick it up.
- **`cache_dir_writable: false`** is #300's finding, made checkable
  directly: the `value` field names the exact resolved path this worker
  tried to write — diff it against `docker compose run --rm jobs env |
  grep CACHE_DIR` if `app` and `jobs` might have resolved
  `DELTADEWA_CACHE_DIR` differently.
- **`cache_manifest_matches: false`** is #377/#378's own cross-check: it
  reads the manifest the refresh job wrote on its last run and compares
  the `cache_dir` recorded there against what this app process resolved.
  `value.recorded_cache_dir: null` means no manifest was found at all —
  either the refresh job hasn't run against this `cache_dir` yet, or it
  resolved a different `DELTADEWA_CACHE_DIR` than this app process did
  (the check can't tell the two apart); a non-null `recorded_cache_dir`
  that differs from `resolved_cache_dir` means `app` and `jobs` are
  actually resolving `DELTADEWA_CACHE_DIR` to different paths — diff it
  the same way as `cache_dir_writable` above. `compose.yaml` hardcodes
  both services' `DELTADEWA_CACHE_DIR` identically today, so this is a
  detector for future drift, not a live failure mode as shipped.

Also check the healthchecks.io (or equivalent) dashboard — all three
checks should show green with a "last ping" time inside their schedule +
grace window (see §13).

## 13. What each heartbeat alarm means when it fires

`REFRESH_HEARTBEAT_URL`, `DIGEST_HEARTBEAT_URL`, and
`BACKUP_HEARTBEAT_URL` (the first two in `.env`; the last in
`/etc/deltadewa/backup.env` or root's crontab, §9) are three *separate*
checks because the three jobs fail independently and an overdue alarm
means something different for each — see `deltadewa/heartbeat.py`'s
docstring for the refresh/digest design rationale (`ops/backup-exports.sh`'s
own `ping_heartbeat()` mirrors the same contract in bash, since that cron
runs outside Python entirely). Suggested starting grace periods
(comfortably over each job's own schedule; tune from there): refresh —
period 1 day, grace 4 hours; digest — schedule `30 15 * * 1` (UTC; or a
period of 1 week), grace 1 day; backup
— period 1 day, grace 4 hours (same cadence reasoning as refresh — it
also runs nightly, at 03:30).

- **REFRESH overdue**: the market-data refresh hasn't produced even a
  partial success (exit 0 or 1) within the grace window — either the cron
  entry itself stopped firing, CBOE/FRED have been unreachable for longer
  than a routine early-morning lag (exit 2), or every series fetched live
  but none of it read back through the app's own read path (exit 3,
  #377 — a write-readability failure, distinct from a fetch failure).
  Check `~/deltadewa/logs/refresh.log`, then run §11's refresh command by
  hand and read its exit code (`echo $?`; see §11's exit-code table:
  0/1 partial-or-full success and read-back-verified, 2 total fetch
  failure, 3 fetched but unreadable back through this process's own read
  path).
- **DIGEST overdue**: the weekly email did not send. This is the
  dangerous one — an overdue digest reads exactly like "a quiet week, no
  news," which is precisely why the design pings only on a *confirmed*
  send (`deltadewa/reporting/weekly_report.py`). **The contract is exact:
  `DIGEST_HEARTBEAT_URL` is pinged on exit `0` only** — see §11's exit-
  code table. Refused (`1`), built-not-sent (`2`), and build-failed (`3`,
  #364) all leave it un-pinged on purpose: a build-failed run sends its
  own best-effort plain-language failure alert email when `--send-email`
  is set, but that alert is a *separate* signal from the heartbeat, never
  a substitute for it — if SMTP itself is the fault, the alert never
  arrives either. Check `~/deltadewa/logs/weekly_report.log` for a
  `--send-email` failure (missing/invalid env var, or the SMTP relay
  rejecting the credentials/quota) or a build failure (exit `3`), then
  re-run §11's send command by hand.
- **BACKUP overdue**: the offsite `exports/` push (or its "nothing
  changed" no-op) hasn't confirmed within the grace window — either
  root's crontab entry stopped firing, or the push itself is failing.
  Check `sudo tail -50 /var/log/deltadewa-backup.log` first — a `fatal:
  detected dubious ownership` (or `fatal: not in a git directory`) error
  there means `exports/` or `.git/` ended up owned by something other
  than root; see §10's Ownership note and #237 before assuming it's a
  network/credential problem. Otherwise re-run §11's backup command by
  hand (`sudo ...backup-exports.sh`, no `>>` redirect, so errors print
  directly). **A no-op run only pings after confirming the remote (#252):**
  on the "nothing to commit" path the script now runs `git ls-remote`
  against `origin main` and compares it to local `HEAD` before pinging —
  a genuinely unreachable remote or a SHA mismatch (an earlier push that
  silently didn't land) both fail the run and skip the ping, rather than
  reporting green on an unchanged local tree alone. Look for `does not
  match local HEAD` or `could not reach origin` in the log for that
  failure mode specifically.

**A failed heartbeat ping is not itself a backup failure (#252)** —
`ping_heartbeat()` stays exit-0 on a ping failure (a curl error or a
non-2xx like 400), same contract as `deltadewa/heartbeat.py`'s `ping()`:
a monitoring hiccup must not read as a backup outage. That silence used
to make a broken `BACKUP_HEARTBEAT_URL` invisible, so a ping failure now
also writes `exports/.backup-heartbeat-status.json` (cleared on the next
successful ping) — the weekly digest reads it and shows a caveat banner
("Offsite backup heartbeat ping failed as of ...") when present. If you
see that banner but the `sudo tail .../deltadewa-backup.log` history
shows real pushes/no-ops landing, the backup itself is fine — only
`BACKUP_HEARTBEAT_URL` needs attention (dead URL, expired healthchecks.io
(or equivalent) check, DNS).

## 14. Quarterly review — keeping recovery possible

The heartbeats (§13) tell you the backup *ran*. None of them tell you
whether what it carries would actually get the program back on its feet
— that's a colder failure, only visible when you go looking, which is
exactly why it belongs on a calendar rather than waiting to be noticed.
About five minutes, quarterly:

1. **The `.env` copy in the private ops doc still matches the live
   file** — at minimum, the same set of keys; ideally, the same values.
   It drifts silently whenever a credential is rotated or `.env.example`
   gains a new var and nobody remembers the private doc also needs it.
2. **Run §7.1's recovery drill, steps 1–4** (~5 minutes): clone the
   backup, confirm the policy snapshot's checksum matches the live file,
   confirm `program_state.json`'s provenance, confirm today's policy
   loads clean under `--strict` on the currently-deployed version.
3. **Run §7.1's step 5 (the version-skewed restore) too — and also,
   separately, right after any release that adds or renames a required
   IPS key**, not only on the quarterly cadence. That is the moment an
   old backup actually goes stale; waiting for the next quarter to find
   out means carrying an unverified backup for as long as three months.
4. **`MANIFEST.json`'s `app_version` and `git_commit` match what's
   actually running.** A mismatch here (without a deploy in between)
   would mean `stage_policy_snapshot()` stopped reading `pyproject.toml`
   or `.git` correctly — worth a one-line sanity check, not a full
   investigation, since step 2 already exercises the same manifest. A
   `git_commit` of `unknown` on a live deploy is itself a finding: the
   restore then falls back to a tag that may not exist (#450). Also
   confirm `app_version` names a tag that exists (`git tag -l`); if it
   does not, the commit is the only way back.
5. **The escrow key holder still has their copy, and still knows what
   it's for** (#320). Step 2's drill already proves the escrowed
   *public* key on this droplet decrypts real backups — it cannot prove
   the escrow holder's own copy of the matching *private* key is still
   where they think it is, or that whoever holds it today is still the
   right person. A quick check-in, not a technical drill: confirm they
   can still locate it, and that `docs/continuity-annex.md`'s pointer to
   this scenario still describes where to look. This is the one item on
   this list a technical drill cannot substitute for.

Record each run in the private ops doc (date, backup commit sha, pass/
fail per step) — the same log §7.1 step 6 asks for after a drill.
