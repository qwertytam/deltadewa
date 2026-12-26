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
cp .env.example .env
# edit .env now: BIND_ADDR=<tailscale-ip-from-above>, and the six email
# values the template lists (SMTP_HOST, SMTP_PORT, SMTP_USERNAME,
# SMTP_PASSWORD, REPORT_EMAIL_TO, REPORT_EMAIL_FROM; see §10 and the private
# ops doc). Compose requires those six when it LOADS compose.yaml, so EVERY
# command stops without them (the build below, `up`, and `run app`, even
# though `jobs` is profile-gated): "required variable SMTP_HOST is missing a
# value". The tokens and heartbeat URLs can wait for §10 and §9.
grep '^BIND_ADDR=' .env     # must print the Tailscale IP, never 0.0.0.0
docker compose config -q    # prints nothing and exits 0 only when .env is
                            # complete; exits 1, naming each missing variable, if not

# config/ips.yaml holds this program's real policy and is gitignored (#245)
# — the clone above does not include it. Copy the template and fill in your
# real numbers before the first build, or the app comes up with no policy
# loaded (§5's "No IPS policy is loaded" screen) rather than failing the
# build. (#279 retired the companion config/dashboard.yaml; the IPS is now
# the only config the app loads.)
cp config/ips.example.yaml config/ips.yaml
# edit config/ips.yaml now. A line that ends in a "# EXAMPLE VALUE" comment is
# a policy choice that is yours to make. Set the value to your program's own,
# then delete that comment. (The required keys the template leaves unmarked,
# such as the review, history and sizing sections, are reasoned starting
# points: the template's header says which, and the app does not count them.
# Read them once too.) The app does not refuse the
# template, it says so: every page's header and /health's
# boot_wiring.ips_loaded read "still carries EXAMPLE VALUE placeholders" while
# a marker remains (status stays "ok": it is said, not alarmed), and
# `ips_config --check` (§4) prints the same sentence.
# Check: prints the lines still marked, and nothing once every marker is gone.
grep -nE '^[[:space:]]*[^#[:space:]][^#]*#.*EXAMPLE VALUE' config/ips.yaml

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

**exports/ ownership (#220, #237):** the container runs as a fixed-UID
non-root user, not root. On every start `docker-entrypoint.sh` gives
`exports/` that user's **group** with `g+w` and the sticky bit (`chgrp`,
never `chown`), and chowns the existing children **except** `.git/` to that
user. `exports/` itself, and `exports/.git`, stay owned by **root**: the root
backup cron needs that (§10's Ownership note). So a healthy host shows
`exports/` as `root`, group `deploy`, mode `1775`, **not** owned by `deploy`
(§2 has the check). **Never `chown` `exports/` or `exports/.git` to fix a
permission error:** that is #237, and the next backup push fails on git's
dubious-ownership guard. The group route only works cleanly if the fixed
UID/GID (default `1000`, matching the first non-root user `adduser deploy`
creates on a fresh Ubuntu box) actually matches `deploy`:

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
# boot_wiring.ips_loaded.ok too (§12, #309). /health returns 200 even when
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
stat -c '%U %G %a' ~/deltadewa/exports
# expected: root deploy 1775
#   owner root (never deploy: §10, #237), group = the group of
#   APP_GID (§1; "deploy" by default), mode 1775 = group-writable + sticky.
#   Group write is what lets deploy scp/mv into it directly (§5).
# A different owner is the fault; do not chown it back to "fix" it: run
# `docker compose restart app` and check again, since the entrypoint
# re-applies the group and mode on every start.
stat -c '%U %a' ~/deltadewa/exports/.git
# expected, once the first backup has run (§9): root 755 (any mode is fine;
# the owner must be root). "No such file" before that is normal.
ls -ln ~/deltadewa/exports/program_state.json
# the app's own files show APP_UID, 1000 by default (once the app has saved).
# exports.tar.age is root's own file, written by the backup: it stays root's
# until the next container start, which is normal.
```

## 3. Client setup — what the other users do once

1. Install Tailscale (desktop or mobile — <https://tailscale.com/download>).
2. Sign in with the authorized account (MFA lives on this login, not on
   the app itself).
3. Bookmark: `http://<tailscale-ip>:8050/monitor`

No VPN client config, no port, no password beyond the Tailscale login.

## 4. Routine ops

**Moving a 4.x host to 5.0.0 is not this procedure.** Follow §9, "Upgrading
4.x to 5.0.0", instead: `config/ips.yaml` has to be converted before the new
image will load it. A 3.x host goes to `v4.0.0` first, by that tag's own
RUNBOOK §9, and a 2.x host to `v3.0.0` before that.

**Going back from 5.0.0 to 4.0.0** is described with the upgrade (§9). Only
`config/ips.yaml` changes, and its backup is the way back; the saved books,
snapshots and position history are read by both.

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

# Then check the position history with the image just built, also BEFORE
# cutover: a release can refuse a record an older one read (#596). Like any
# `jobs` command it needs `.env`'s SMTP block (§10).
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli check
echo $?
# Go on only on 0 or 10, and read every line it printed. On 20, or any other
# code, do NOT run `up -d`: check out the tag you came from and build both
# again, since cron's `jobs` commands already use the image just built.

docker compose up -d

# Logs
docker compose logs -f app

# Restart (no rebuild)
docker compose restart app

# Health check — read past "status": "ok"; check boot_wiring.ips_loaded.ok,
# pricing.priced and history.findings too (§12, #309). /health returns 200
# even when degraded, by design, so a bare 200 here doesn't confirm the
# policy actually loaded. If ips_loaded.ok is false, its detail is the parse
# error: §12 says what each field means, §5 ("IPS policy file") the remedy.
# ok true is not enough either: read its detail, which should be just
# "ips.yaml loaded". "still carries EXAMPLE VALUE placeholders" means a
# marker is left in the file (§1).
curl http://<tailscale-ip>:8050/health
```

**The first deploy that carries the 9b cache move (the `./cache` mount)**
needs one extra step: the new cache folder starts empty, so `/health` reads
`feed.chain` and `feed.rate` `NOTHING CACHED` (and `status` degraded) until
the refresh job has run once. Run it by hand right after `up -d` (§11; `.env` must already
carry the SMTP block, §10) instead of waiting for the scheduled run, then remove
the old `exports/marketdata-cache` (§1). Later deploys need neither. Then
`docker compose restart app`: the app reads the cache once, when it starts
(§4.1).

Host cron drives the market-data refresh, the weekly digest email, and the
`exports/` backup push automatically — see §9 for the crontab lines, §11 to
run any of them by hand.

**The weekly email links to a full report.** The email is four short zones;
the sections, the roll table by leg and each item's full card are in a report
the same job writes to `exports/reports/weekly/report-<date>.html` (and
`.md`). The app serves it read-only at `/report/weekly/<date>`, and the email's
link is built from `BIND_ADDR`, as the `/monitor` bookmark is. With `BIND_ADDR`
unset the email names the file instead of linking it. The app never rebuilds
a report: a day with no file shows a sentence saying so. A missing page means
the job wrote none: the book was not priced that week (the email was the
PRICING FEED DOWN notice, §4.1) or the report failed to build (check
`logs/weekly_report.log`). A link that does not open at all means the app is
down or its published port is not 8050, which the link assumes.

### 4.1. The pricing feed: what prices the book, and when it fails

**The feed prices the program.** The nightly refresh fetches the SPX option
chain (MarketData.app, a licensed API) and one FRED Treasury yield
(`pricing_feed.rate_series`). From them come:

- **spot**: the chain's own index level;
- **the risk-free rate**: that FRED series, converted to continuous;
- **each held option's implied volatility**: solved from the contract's close
  mid with this program's own European engine, at the book's rate and
  dividend yield.

**The dividend yield is the one pricing input you type.** Put-call parity
cannot separate it from funding and timing, so no feed supplies it. The saved
book (`program_state.json`) holds no spot, rate or volatility, and a fetched
number is never written to it. Your only other control is an **emergency
override** (below). There is no way to turn the feed off.

**The data path, and why the app restarts after each refresh.**

```text
15:00 UTC  refresh job -> ./cache  (the chain, the rate)
                       -> exports/chain-history/  (held and market quotes,
                          the index level and the rate, per session)
then       restart app -> the app reads both ONCE, decides each input's
                          value, and prices every page on it
Mon 15:30  digest job  -> reads the same files in its own process and
                          decides the same way
```

**The app reads new prices only when it restarts.** Refreshing a page does
not update them. That is why the cron line in §9 restarts the app right after
the refresh, and why a manual refresh during the day changes nothing on the
pages until the next restart. When the cache holds a later close than the one
the app priced on, the header says "A newer close (<date>) is cached; it
prices after the app restarts." The restart takes a few seconds.

**Setting it up** (a new host, or after a change to these keys):

1. `config/ips.yaml` needs the `pricing_feed:` section (`rate_series`,
   `feed_down_after_sessions`, `max_spread_pct`, `override_warn_vol_points`),
   the `review:` and `breach_escalation:` sections and
   `market_environment.index_spot_divergence_warn_pct`. All are required, with
   no code defaults: paste them from `config/ips.example.yaml` and set your own
   values. Rebuild and check the **baked** file before cutover (§4):
   `docker compose build app jobs`, then
   `docker compose run --rm app python -m deltadewa.ips_config --check
   config/ips.yaml`.
2. Put the MarketData.app API token in the host's `.env` as
   `MARKETDATA_TOKEN=...` (§10; the `jobs` container reads it, the app never
   needs it). Use the token from **one machine only**: using it from a second
   one can block it for a while.
3. `docker compose up -d`, run the refresh once by hand (§11) and look for
   `chain: refreshed live`. Then `docker compose restart app`.
4. Check `curl http://<tailscale-ip>:8050/health`: `status: "ok"`, and in
   `pricing`, `priced: true`, `priced_session` the latest close,
   `legs_by_origin` with no `UNMEASURED`, and `error: null`. `FETCHED` is what
   most lots read, but a working setup can show others: `LAST_GOOD` (a
   contract with no usable quote last night, priced on its last good one),
   `FILL` (a lot opened that day, which has never quoted, priced on its own
   opening fill) and `EXPIRED`. `OVERRIDE` is yours: if you set none, stop and
   look at the Market data panel. For each lot that is not `FETCHED`, the
   panel's "From" column and its reason say why; act only on `UNMEASURED`,
   which means that lot is not priced and every whole-book figure reads "not
   measured". Run the refresh again (§11), restart the app, and if the lot
   still reads `UNMEASURED` the panel names what its contract lacks. `/design`'s
   **Market data** panel shows, per lot, the IV that prices it, where it came
   from and the quote behind it.
5. Put the §9 refresh line in your crontab. It runs at 15:00 UTC because
   MarketData serves a session only from 09:30 New York the next trading day:
   a run then prices the day on the previous close.

The chain is the **last fully closed session**: on a trading day after 09:30
New York that is yesterday's close; over a weekend it is Thursday's until
Monday 09:30. The header says which close the book is priced on. A missing or
rejected token is a failed `chain` series (exit `4`, no heartbeat ping, §11),
and the log's `live fetch failed (…)` or `chain: FAILED` line names the cause;
the book then prices on the last good close.

**Where each lot's IV comes from.** One source per lot, the first that has
it. The Market data panel's "From" column names it.

|Origin|What prices the lot|
|---|---|
|`OVERRIDE`|Your emergency override, until you clear it|
|`FETCHED`|The newest session its source could have released|
|`LAST_GOOD`|The newest earlier session in which **that contract** quoted usably, from the cache or the chain history; shown with its age|
|`FILL`|A contract never quoted (a lot opened today): the IV solved from its own opening fill price|
|`EXPIRED`|A lot at or past expiry: intrinsic value|
|`UNMEASURED`|None of the above. The lot is **not priced**, and every whole-book figure reads "not measured" until it is|

Spot and the rate come from an override (spot only), else the newest session
in the cache or the history. **With no spot or no rate at all** (a new host
before its first refresh), nothing is priced: both pages show only the Market
data panel and say what to do.

A quote is unusable if it has no bid or no ask, is crossed, is wider than
`max_spread_pct`, or has no IV that reproduces its mid.

**There is one alarm: PRICING FEED DOWN.** It fires when the prices are more
than `pricing_feed.feed_down_after_sessions` sessions behind, there is no
chain close at all, or nothing is priced. Age is counted in **sessions** the source could have released, never
in days: a weekend, a holiday and the hours before a release add nothing. It
is worked out when a page or `/health` is asked, so a refresh that stops
shows without a restart. The rule for each series is in
`docs/market-data.md`, "Age in sessions".

|Situation|The book is priced on|What you are told|
|---|---|---|
|Normal|Last night's close|"Prices from the <session> close." in the header|
|A night or two missed, within the limit|The newest session held|The same line with "(n sessions behind)". Nothing alarms|
|Past `feed_down_after_sessions`|**Still** the last good close|The amber PRICING FEED DOWN banner; `/health` `degraded`; the digest headline starts `PRICING FEED DOWN (n sessions)`; the compliance strip and digest §6 and §7 say "on prices n sessions old". When only the rate lags, the banner names it and they say "on a rate n sessions old"|
|No chain cached or recorded, and a spot override pricing the book|Your spot, the rate, and any lot's opening fill|`PRICING FEED DOWN (no chain)`; `/health` `degraded`; the same places say "with no chain close"|
|Nothing priced|Nothing|Both pages say so under a red banner; `/health` `degraded`. The digest still sends a short notice and pings, and writes no snapshot|
|One lot's quote or opening fill is past the limit and older than the other prices|That lot's last good quote or fill, however old; everything else on current prices|**No alarm, and `/health` stays `ok`.** A warning in the header and digest §3, and the compliance strip and digest §6 and §7 say, for example, "1 lot on a quote 12 sessions old". `/health` counts them in `pricing.lots_on_old_quotes`. A thinly quoted contract can stay like this for weeks; **Market data** shows why its newer quotes are unusable. If its IV is badly wrong, that is what the emergency override is for|
|One contract has no usable quote|That lot: `LAST_GOOD`, else `FILL`, else `UNMEASURED`|The Market data panel names the reason. An unmeasured lot leaves every whole-book verdict unmeasured, and `/monitor` and the digest show no whole-book figure; `/design` shows the priced lots' figures, labelled|
|The resolving code raises|The recorded history alone; if that raises too, nothing|`/health` `resolution_error` and `degraded`; the header says so; **the app still boots and the weekly email still sends and pings**|
|The candidate surface cannot be built|Held lots are priced; candidates are not|`/health` `surface_error` and `degraded`|

Stale market-environment readings (VIX, SKEW) and a dividend yield due for
review are said in the header and the digest. They do **not** set `/health`
to `degraded`.

A market reading that is down does not stop the dead-man's-switch pings: the
refresh job pings on a partial run (exit `1`, §11). A run with no pricing
feed (exit `4`), a chain listing none of your contracts (`5`) or a total
outage (`2`) pings nothing, and the refresh heartbeat alarms (§13).

**The emergency override.** For a feed number you know is wrong, never as a
routine. On `/design`, **Market data**, open **Emergency override**: pick the
input (spot, or one lot's IV), type your value (spot as an index level, an IV
in percent) and **why** (required, up to 200 characters), **Review**, then
**Confirm**. The review says what confirming
does and warns when your number is further from the feed's than
`market_environment.index_spot_divergence_warn_pct` (spot) or
`pricing_feed.override_warn_vol_points` (an IV). An override lasts **until
you clear it** (pick it again, **Clear my override**, Review, Confirm). Every
active one is listed in the header on both pages and in the weekly digest,
with its age, the feed's figure and the reason. Overriding spot does not re-solve the
lots' IVs. The rate cannot be overridden.

**The dividend yield.** Check it against the published yield each quarter,
in `/design`'s **Quarterly review** (under the queue;
[`quarterly-review.md`](quarterly-review.md)), which records that you did. To
change it between reviews: Market data, **Dividend yield**, type the new
value, **Review yield** and **Confirm**. A new value re-solves every IV. The
queue says Worth a look once it is `review.interval_days` old and Do this
past `review.dividend_yield_max_age_days`.

**An override's age.** An active override is Worth a look, and Do this once it
has stood `review.override_max_age_days` since it was set or a review last
kept it.

**Realized carry.** A lot whose IV changed source between two weekly marks
(from its fill to the feed, an override set or cleared, or the first week
after the 3.0.0 upgrade) was re-priced with no trade. Digest section 4 names
it and says part of the figure is a re-pricing, not carry; it is not a break
in the reconciliation. `/monitor`'s realized cost and section 4 list every
one in the span, not only one at the span's two ends. `FETCHED` and
`LAST_GOOD` are the same source. A period whose end mark was taken on prices
past the limit says so too.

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
# 1. Write YOUR book as a portfolio YAML into exports/ (the bind-mounted,
#    stateful directory — see §8). examples/portfolios/spx_protective_put.yaml
#    (in the repo, not on the droplet's bind mount) is only the FORMAT to
#    copy: its lots are invented, and nothing in the app flags them as a demo
#    once imported. Edit a copy on your own machine until every lot is a
#    contract you hold, then scp that file up — never the example itself.
scp my-book.yaml deploy@<tailscale-ip>:~/deltadewa/exports/portfolio.yaml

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

**A book carries no market input.** The file has a `book:` section (the
underlying holding, the contract size, the dividend yield and its
confirmation) and a `positions:` list. A file that names a spot, a rate or a
volatility is refused by name, and so is an override that gives no reason. A
3.x JSON book with such an override is converted first, by `v4.0.0`'s own §9;
a YAML book is not converted, so add the reason by hand. A 2.x book
does not import. An imported lot has no recorded opening fill, so
it is priced only if the chain or the chain history quotes its contract
(§4.1).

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
here. If it's missing or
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
# expect: "state_loaded": true; "pricing": priced true, priced_session the
# latest close, legs_by_origin with no UNMEASURED. After an ips.yaml edit, check
# boot_wiring.ips_loaded.ok too (§12, #309): /health returns 200 even when
# degraded, by design, so a bare 200 here won't catch a policy file that
# failed to load or a rebuild that was never cut over. If ok is false, the
# detail is the parse error: fix that line, rebuild and cut over (above). Its
# detail should read just "ips.yaml loaded": "still carries EXAMPLE VALUE
# placeholders" means a marker is left in the file (§1).
```

Reload `http://<tailscale-ip>:8050/monitor` and confirm:

- the crash-led headline sentence at the top shows real numbers (spot
  move, vol shock, hedge gain, underlying loss, share count) — not zeros
  and not the "No IPS policy is loaded" screen
- the monetization panel shows an actual gain percentage if `entry_premium`
  was set on the puts, or its explicit "No entry price is recorded..."
  sentence if it wasn't
- the header says which close the book is priced on, with no PRICING FEED
  DOWN banner unless the feed really is behind (§4.1), and no line saying the
  policy still carries `EXAMPLE VALUE` placeholders (§1)
- the lots listed are your own contracts, strike for strike: after a first
  load, compare them with your broker statement, since an example book that
  was imported by mistake looks like any other

### 5.1. Start the position history — once, after the first load (#313)

Realized carry (digest §4) is measured from the position history under
`exports/history/`, and **the history knows nothing before the day it
starts**. Start it as soon as the real book is loaded:

```bash
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli init
# history_cli: marked N lots on <date> at <value> — the position history starts here
```

**It needs a priced book.** On a host with no refresh yet, or no spot or no
rate, `init` prints `no mark taken: the book is not priced (<reason>)` and
exits 1. That is the same exit code as "already started" (below), so read the
message. Run the refresh by hand (§4.1 step 3, §11) and restart the app, check
that `/health` reads `pricing.priced: true`, then run `init` again: nothing was
started by the failed run. If the book is priced but one lot is not, `init` still marks it and
says so in its output (`N lot(s) not priced`); §4.1 says how to price it.

That writes the **opening mark**: the book as it stands, priced once. Legs
already held enter the history at their value in it; their earlier
premiums are deliberately not reconstructed, and every surface says "No
position history before <date>". `init` refuses (exit 1) when `marks.jsonl`
already holds a mark, **and** when the last weekly snapshot counted marks
that the file no longer holds, which is what a lost `marks.jsonl` looks like.
**Only `init` starts the history** (9d.3, #445). Until it is run, the weekly
digest and `history_cli mark` take no mark, and the digest's §4 says "the
position history has not started; run `python -m deltadewa.history_cli
init`". They used to start it themselves, so a lost `marks.jsonl` silently
restarted the history on the next Monday. If `marks.jsonl` is ever missing or
truncated, restore it from the backup (§7.1, step 5's older-revision
extract, shows how to take one file from an earlier commit); do not run
`init` again, which would start a new history from that day. A snapshot made
before 4.0.0 holds no counts, so for that case `init`'s refusal is only as
good as the next 4.0.0 digest: until one has run, check `history_cli status`
yourself before running `init`.

From then on, record trades through `/design`'s **Record a trade** block (§6
and §6.1), so realized carry can tie to the statements. A close, a settlement
and a roll are recorded as fills with their price and fees. **Remove** is not
a trade: it is journaled as a **book edit with no fill**, and the digest's §4
(realized carry) lists the period it falls in as not reconcilable. That is
correct, not a bug, and `history_cli check` counts it as `PERIOD NOT
RECONCILED` without changing its exit code. To see every period's breaks, and
any lot the history does not explain (the digest lists every break since
inception, grouped by kind, and every change of pricing source):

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
  once, with no review step: a trade dated before the latest weekly mark
  is recorded and the status line carries the warning beside "Added." (see
  "What a back-dated trade does", §6.1).
- You type no volatility. A new lot is priced from the chain's quote for its
  contract; until there is one, from the IV your entry premium implies (the
  Market data panel says "From your fill").
- **A lot you already hold is not entered here.** It comes in through §5's
  importer, and the history starts at an opening mark (§5.1). Adding it here would
  record a purchase that did not happen in this period.
- **Structure**: give both legs of a spread the **same tag** when you add them
  (for example the tranche's name). The Roll form, and the roll plan, group
  legs by that tag; an untagged spread is two single legs and has to be rolled
  one at a time. Lots already in the book are tagged without being re-entered
  (§6.1, "Group a spread you already hold").
- **Remove** takes a lot out of the book and records a deletion with no cash,
  so the period it falls in cannot be reconciled. Use it for a lot that should
  never have been in the book (an import mistake), not to book a trade or to
  fix one: for those use §6.1. **A lot entered here with a wrong price or strike
  is never fixed by removing and re-adding it:** its opening fill stays in the
  history, so the purchase would be recorded twice. Correct the recorded fill
  instead (§6.1, "Correct a recorded trade").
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
check. The forms need a priced book: with nothing priced, `/design` shows
Market data and no trade forms (§4.1). For a spread you already hold, the order
is: **group, roll, check, correct**.

**Group a spread you already hold** (before its first roll). A spread whose two
legs carry no tag is two single lots to the Roll form, and the roll plan costs
the long leg alone.

1. In the **Positions** table (BOOK zone), tick the **Group** box on each leg of
   one spread.
2. Under **Group lots into a structure**, give a **Structure tag** (a name for
   the spread, such as the tranche's), click **Review grouping**, read the lots
   listed, then **Confirm and record grouping**.
3. Repeat for the next spread, with a different tag.

No cash moves and no lot's contract, quantity or entry data changes; the history
records one GROUP book edit per lot, and the period stays reconcilable. **Never
Remove and re-add a lot to tag it.** To undo a wrong grouping, tick every lot of
that structure and no other, then **Review ungrouping** and **Confirm and record
ungrouping**.

**Verify:** the Roll form's **Structure** list offers the spread once, naming both
legs under its tag, and the **Roll plan** (Planning zone) shows one group for it
with a netted cost. A structure with no long put gets a group in the Roll form
but no recommendation or cost in the Roll plan; that is expected.

**A time roll: read the later expiry's figures first.** When a leg's time
trigger has flagged it (ROLL NOW, ROLL BY or DELAY, or a rally roll on a leg
already near its window), the roll moves to a later expiry. The queue item, the
digest and the **Roll plan** say the same figures:

- **The expiry**: the standard monthly the chain lists nearest
  `maturity_selection.entry_tenor_years`, inside the maintain range and
  further out than the time trigger's review edge. Of two equally near, the
  later.
- **The strikes**: the entry distance restored at today's spot. They need not
  be listed ones.
- **Two counts and their costs**: *as held* (like for like), and the count that
  would cover the crash offset with every other lot as it is. Both are before
  fees, and + is paid. Which to trade is your decision.
- **Where the price came from**: the close it was read from, and whether at a
  listed contract or between listed strikes. The Roll plan also shows the new
  legs' annual carry against the whole book's budget.

These are estimates from the last close, not a quote: check them against the
broker's. "Cost not measured" gives its reason (no chain, no listed expiry in
range, no usable quote at that strike, legs on different dates); price that
roll with the broker alone. Nothing is typed into the app to fill the gap. A
roll the time trigger has not flagged is shown as a re-strike at the held
expiry.

**A roll** (a spread is rolled as one action, if both legs carry the same
structure tag):

1. **Roll** → **Structure**: choose the structure. A tagged spread lists both
   legs under its tag; a single put is a structure of one.
2. For each leg, enter what traded: **Close price per share** and **Close
   fees (enter 0 if none)**, then the replacement: **New strike**, **New
   maturity**, **New quantity (signed)** (blank keeps the old signed
   quantity), **New price per share** and **New fees (enter 0 if none)**.
   A blank fee is refused. If the broker priced the spread as one package,
   enter each leg's executed price from the confirmation. The review ends with
   the package net (every leg's close and open together, fees included; + is
   cash received, the opposite of the Roll plan's "+ is paid"), shown only so
   you can check it against your broker's confirmation. Each fill is recorded
   on its own; this total is not saved.

   Where the roll plan has a target strike, **New strike** shows it greyed
   ("plan … · was …") with a hint. The field stays empty: type the strike that
   traded, since the plan's target need not be a listed one. On a time roll,
   **New maturity** names the plan's later expiry in a hint; pick the expiry
   you traded. The plan proposes no price or fee. A same-expiry re-strike does
   not answer a time trigger.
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

Each form's review, refusal or "Recorded:" message appears beside its own
buttons.

**Verify:** the Positions table shows the new legs and not the old ones, and
the **Book changes** panel (in `/design`'s Planning zone) shows a close and an
open per leg, each marked "(roll)" with its cash. Then run §5.1's
`history_cli status`: no break it lists should name this roll. (The next
weekly digest's §4 is the same check, a week later.)

**If a form says "Not saved".** The screen holds the change and the book file
does not. This applies to Close, Settle, Roll, Group, Ungroup and Correct.

- **Do not enter it again, and do not restart the app**: a restart reads the
  file and drops the change. The §9 refresh line restarts the app, so comment
  it out (`crontab -e`) until this is mended.
- Find the cause with `docker compose logs app` ("Permission denied" is §1's
  ownership note) and fix it.
- Then, on `/design`, change **Underlying quantity** and change it back. That
  saves the whole book, the unsaved change with it, and records no trade.
- **Verify:** `/health`'s `state_persisted` is `ok`. Restore the crontab line.

**If the app restarted first**, the change is gone from the book. If the
message said it was **not** written to the history either, enter it again. If
it said it **was** written, do not enter it again, which would record it
twice. The book file is now behind the history, no form mends that, and
`history_cli check` names the lot. Record nothing else until it is sorted out.

**A close**: **Close** → **Lot**, **Contracts to close** (the **Whole lot**
button fills the size; a partial close is a number you type), **Closing price
per share**, **Fees (enter 0 if none)**, **Reason**, **Trade date**, then **Review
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

**Correct a recorded trade** (a mistyped price, fee, date or reason). Read the
confirmation again first.

1. In `/design`'s Planning zone, open **Book changes** and find **Correct a
   recorded trade**.
2. **Recorded trade**: choose the fill. The fields start at what was recorded.
   Change only what is wrong. A roll is two fills per leg, so correct each one
   that is wrong; changing a roll's date needs both halves.
3. **Review correction**: read each "was → now" line, the cash line and any
   warning, then **Confirm and record correction**.

The history is only ever added to: the original stays, and the Book changes
panel shows it as superseded. Realized carry uses the corrected figures. If the
lot is still held, its entry premium and date follow a corrected opening fill;
the spot recorded at entry does not change.

- **Strike, expiry and quantity** can be corrected only on an **opening** fill,
  and only until the next weekly mark is taken after it was recorded, with no
  later trade of that lot. After that the form says why. A wrong contract found
  later cannot be fixed in the app: say so in any report of that period.
- **A date moved across a weekly mark** leaves the periods on both sides of the
  mark "not reconcilable". The review warns you before you confirm.
- **A price corrected after a mark that priced the lot from it** (a new lot with
  no quote yet) leaves that period "not reconcilable", because a mark is never
  recomputed.
- Figures already sent in a digest are not re-sent.

**Verify:** the **Book changes** panel shows the correction and the original as
superseded, then run §5.1's `history_cli status`.

**If you used Remove for a trade.** It cannot be turned into a close, here or by
a correction: a deletion is a book edit with no cash, the lot is gone from the
book, and only a fill can be corrected. The period holding the deletion stays
"not reconcilable", which is the honest answer. Do **not** add the lot back and
close it: that records a purchase that never happened. If it matters for a
period you must report, say so in the report rather than editing the history.

**To try Settle without waiting for an expiry**, use a throwaway copy on your
own machine, **never the live book**: importing replaces the whole book. Add
refuses an expired maturity, but the importer accepts one. The copy has to be
priced, or `/design` shows no trade forms, so it needs the recorded prices: a
copy of the host's `exports/chain-history/` (or one from a restored backup,
§7.1), and a `config/ips.yaml` with the same `pricing_feed.rate_series`. From
the repository:

```bash
py="$(poetry env info --path)/bin/python"
mkdir -p ~/settle-try/config ~/settle-try/exports ~/settle-try/cache
cp config/ips.yaml ~/settle-try/config/ips.yaml
cp -R <your copy of exports/chain-history> ~/settle-try/exports/
cp examples/portfolios/spx_protective_put.yaml ~/settle-try/exports/settle-try.yaml
# In ~/settle-try/exports/settle-try.yaml, delete the second position and give
# the first a maturity_date in the past.
(cd ~/settle-try && DELTADEWA_CACHE_DIR=cache DELTADEWA_PORT=8051 "$py" -m deltadewa.app)
```

Open `http://127.0.0.1:8051/design`, choose `settle-try.yaml` under **Import /
export**, click **Import** (confirming if asked), and the lot is listed above the
trade forms with its **Settle…** link. The header may report old prices; that is
expected on a copy. Stop it with Ctrl-C and delete `~/settle-try` afterwards.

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
#    Section 1 does NOT cover the host-side backup and cron setup: after
#    step 3, redo §9's crontabs and /etc/deltadewa/backup.env, §10's age
#    recipients file and the root SSH deploy key with its ~/.ssh alias (step
#    2a's clone needs that key first). None of it is in the backup, and no
#    alarm fires until §13's grace window passes.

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
# The market-data cache lives in ~/deltadewa/cache, outside the backup, so a
# restored box starts without it. Until the first refresh the book is priced
# from the chain history that came back in exports/chain-history/, and
# `pricing.sessions_behind` says how old that is (§4.1). Populate .env first
# (§10: the jobs service will not start without its SMTP block, the chain
# needs MARKETDATA_TOKEN, and .env is not part of the backup), run the
# refresh by hand (§11), then restart the app so it reads the cache (it reads
# it once, at start). A refresh exit of 1 is normal when FRED's VIXCLS lags
# (§11), so read the market_data.series qualities, not just the exit code.
# Exit 4 or 5 is not normal: the book got no new prices (§11).
# Then check `pricing`: priced true, priced_session the latest close. Check
# boot_wiring.ips_loaded.ok too (§12, #309): /health returns 200 even when
# degraded, by design, so 200 alone doesn't confirm the restored
# config/ips.yaml actually loaded.

# 5. Confirm the position history came back with exports/ (#313). It
#    should report the SAME start date as before the outage. Do NOT run
#    `history_cli init` here: the history already exists (init would
#    refuse anyway), and starting it again would discard everything
#    measured so far.
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli status
# "No position history before <original start date>." — and any break it
# lists is a real gap in the record, not a restore artefact. It ends with
# what `check` finds, with check's exit code (§11). An UNREADABLE finding
# naming a line means the restored file is damaged: take that file from an
# earlier backup commit rather than editing it.
```

**If the mail relay restricts by sending address, add the rebuilt host's
address before the first scheduled digest.** A new droplet has a new outbound
address. A relay that only accepts allowlisted senders will not send the weekly
digest until that address is added, and the `DIGEST_HEARTBEAT_URL` alarm
(§13) will fire on the next scheduled run. The private ops doc says whether
this deployment's relay does that, and where to change it. Do it as part of
the rebuild, before step 3's `docker compose up -d`, not after the first
missed digest.

**`.env` is not restored by any of the above.** It is deliberately never
part of the offsite backup — see §10's "Why `.env` stays out of the
backup." Recreate it from the private ops doc's own copy (kept current
there per §14's quarterly review) **before step 3's build**, not after it:
Compose stops at a missing email value on every command, `build` included
(§1). `docker compose config -q` is the check: it prints nothing and exits
0 only when `.env` is complete. The jobs service also needs it to send
email, and the backup cron to run, on this new droplet.

**A backup taken under an earlier major version** loads on the commit it was
captured under (step 2b). Upgrading it afterwards is a normal deploy, one
major version at a time: a 2.x backup goes to `v3.0.0` by that tag's RUNBOOK
§9, then to `v4.0.0` by that tag's own §9, then to 5.0.0 by this one's
"Upgrading 4.x to 5.0.0".

**A backup taken under 1.x needs converting first.** No later version can
read a book or weekly snapshot that 1.x saved. The converter was removed
after 2.0.1, so run it from that tag, with the app stopped
(`docker compose stop app`). The `jobs` container needs `.env`'s SMTP
block (§10). The first run is a dry run, which writes nothing:

```bash
git fetch --tags && git checkout v2.0.1
docker compose build jobs
docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_2
docker compose run --rm --no-deps jobs python -m deltadewa.upgrade_to_2 --write
```

`--write` copies the files it will change into
`exports/upgrade-backup-2.0.0/`, converts them, and checks that every one
loads. Expect exit 0; a file it cannot read is named, and nothing is
written. If it exits 1 with "Converted, but some files do not load", do
not start the app: copy the backed-up files over the converted ones and
keep the names it printed. Otherwise, check out the tag you are deploying
`v3.0.0` and follow its RUNBOOK §9, "Upgrading 2.x to 3.0.0": 1.x's
converter writes the 2.x format.

### 7.1. Recovery drill — run this before you need it

Run this **from the live droplet**, in a scratch directory outside
`~/deltadewa/exports/` — nothing here writes the real `exports/`, the live
container is never restarted, and nothing here is destructive. One thing does
touch it: every `docker compose run app` below starts the entrypoint, which
re-applies `exports/`'s group, `g+w` and sticky bit and the owner of its
existing children other than `.git` (§2). That is idempotent and changes
no content, so a healthy host reads the same after it. Reuses the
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
— not a fallback path, the expected one. A policy backed up under 4.x and
restored onto 5.0.0 fails on the eleven keys 5.0.0 requires: convert it once
with "Upgrading 4.x to 5.0.0" (§9). Otherwise `--check`'s error names exactly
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
   program on numbers that are not this program's. The app says so (the
   header and `/health`'s `boot_wiring.ips_loaded`, §1) but still runs.
   Keep the restored file as the source of truth throughout.
3. **Add only the fields the error names, one at a time, re-running
   `--check --strict` after each.** A pre-5.0.0 backup on 5.0.0 with the old
   tag unavailable: run the §9 converter instead, which holds the 4.x value
   for each of the eleven keys. For a genuinely new required field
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
   `boot_wiring.ips_loaded.ok: true`, and that §4's check printed no
   unrecognised-key warning you didn't knowingly accept.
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
  saved book: contracts, the underlying holding, the dividend yield and its
  confirmation, and any override; no market input, and a fetched number is
  never written to it, §4.1),
  `exports/chain-history/` (a small daily
  extract of the option chain and the rate, written by the refresh job after
  each live chain fetch, about 9 MB a year, backed up: it is where the book
  gets its last good prices after a restore),
  `exports/reports/weekly/` (digest, full report and snapshot history),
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
  With `decisions.jsonl` below, it is what in `exports/` **cannot be
  rebuilt**, since a past fill, mark or decision cannot be recovered after the
  fact. It rides the
  nightly encrypted backup with everything else. Never edit a line in
  place; a mistyped fill is corrected by a new record (see
  `deltadewa/history_store.py`).
- **`exports/history/decisions.jsonl`** — quarterly reviews and the breach
  decisions recorded with them (9c.6): one line per decision and per review,
  appended only, written by the Quarterly review on `/design` and never
  edited. It rides the nightly backup with the rest of `exports/`. If a line
  cannot be read, the queue says so and treats no breach as decided: restore
  the file from the offsite backup (§7).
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
# 15:00 UTC (10:00 New York in winter, 11:00 in summer) is always after the
# 09:30 release of the previous session's chain (§4.1). A run whose newest
# released session is already cached (a weekend, a holiday) makes no chain
# request, logs it, and still counts the chain as refreshed (§11 says how to
# force one).
# The restart after it is how the app picks up the new prices: it reads them
# ONCE, at start, so a page reload does not.
# `;` not `&&`: restart even when the refresh failed, so the app's date
# still rolls forward and it still prices on the last good close.
0 15 * * * cd /home/deploy/deltadewa && docker compose run --rm --no-deps jobs python -m deltadewa.marketdata.refresh >> /home/deploy/deltadewa/logs/refresh.log 2>&1 ; docker compose restart app >> /home/deploy/deltadewa/logs/refresh.log 2>&1

# Weekly digest, with delivery — Mondays 15:30 UTC (10:30 New York in winter,
# 11:30 in summer), 30 minutes after the refresh and after the 09:30
# release, so an ordinary Monday prices Friday's close. On a Monday market
# holiday Friday's is not released yet: it prices Thursday's close and says
# so. If the refresh is late or has failed it prices what it has and says how
# many sessions behind that is; past pricing_feed.feed_down_after_sessions
# the headline starts PRICING FEED DOWN. It takes the week's boundary mark
# during market hours (§6.1), and the nightly backup picks the mark up the
# next morning.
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
`/etc/deltadewa/backup-age-recipients.txt`, §10, which has the command that
creates it) must exist with both recipients' public keys. The script fails rather than push unencrypted if
either is missing (#320). Since 9d.3 it also runs `history_cli check` in the
`jobs` container before archiving, so root's cron needs `docker` on its PATH
(cron's is short: set `PATH=` at the top of root's crontab), a built `jobs`
image (`docker compose build jobs`) and `.env`'s SMTP block. Without them
the run reports "could not be checked" and pushes nothing (§13).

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
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
30 3 * * * /home/deploy/deltadewa/ops/backup-exports.sh >> /var/log/deltadewa-backup.log 2>&1
```

The `PATH=` line is there for the history check, which runs `docker` (cron's
own PATH is short). Check that it is in root's crontab, whichever option you
use: `sudo crontab -l | grep '^PATH='` must print it, and a missing line shows
up as "could not be checked" in the log (§13).

**Option B — in root's crontab**, above the schedule line. No
`backup.env` is needed:

```bash
sudo crontab -e
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
BACKUP_REMOTE=<see private ops doc>
BACKUP_HEARTBEAT_URL=<see private ops doc>
30 3 * * * /home/deploy/deltadewa/ops/backup-exports.sh >> /var/log/deltadewa-backup.log 2>&1
```

If a value is set in both places, the crontab wins (§10). So when you use
Option A, an empty `sudo crontab -l | grep BACKUP_` is expected. A manual
run differs between the two options (§11). The offsite backup does not
carry `backup.env`, so a new droplet needs the values set again, from the
private ops doc.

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

### Upgrading 4.x to 5.0.0 (once)

5.0.0 takes the last code defaults out of `ips.yaml` (#587). Eleven keys a 4.x
file could leave out must now be written, and the two theta cost bands
(`triggers.theta_cost_excellent_pct` and `theta_cost_acceptable_pct`) are
gone: annual theta is checked once, against the carry budget. A file that
lacks one of the eleven does not load. The converter writes each missing key
with the value 4.x ran it on, so the policy the program loads does not move,
and removes the two retired keys. It edits `config/ips.yaml` as text, so your
comments stay, backs it up first, and loads the result with 5.0.0's own
loader. It prints key names and counts, never a value. Saved books, weekly
snapshots and the position history need no change.

A host on 3.x goes to `v4.0.0` first, by that tag's own §9.

**Before you start:**

- Pick a time when no weekly digest or refresh is due. Between step 2 and
  step 5 the new image holds the old policy and will not load it, so a job
  that runs in between fails. Or **pause both crontabs** (`crontab -e`, and
  `sudo crontab -e` for the backup) until the end, and check with `crontab -l`
  and `sudo crontab -l`. A heartbeat alarm (§13) for a job you paused is
  expected.
- `jobs` needs `.env`'s SMTP block to start, as for any `jobs` command.

Run one block at a time, and read what it prints before the next.

```bash
cd ~/deltadewa
# 1. The tag to deploy.
git fetch --tags
git checkout <tag>

# 2. Build both. The image still holds the old policy: step 5 fixes that.
docker compose build app jobs

# 3. Dry run. The mount lets the converter read the host's config/ips.yaml
#    (the image holds a baked copy). It writes nothing.
docker compose run --rm --no-deps -v "$PWD/config:/app/config" jobs \
    python -m deltadewa.upgrade_to_5
```

Only if it printed no `PROBLEM:` line:

```bash
# 4. Convert. Backs the file up first, into config/upgrade-backup-5.0.0/.
docker compose run --rm --no-deps -v "$PWD/config:/app/config" jobs \
    python -m deltadewa.upgrade_to_5 --write
```

Only if step 4 exited `0`:

```bash
# 5. Rebuild, so the image holds the converted policy, then check it.
docker compose build app jobs
docker compose run --rm app python -m deltadewa.ips_config \
    --check --strict config/ips.yaml
# STOP here if this exits non-zero: fix config/ips.yaml, run
# `docker compose build app jobs` again (the check reads the image's copy),
# and rerun the check.

# 6. Check the position history with the image just built, before cutover
#    (§4 explains the exit codes; 5.0.0 refuses a history record 4.0.0 read
#    as a number, #596). Go on only on 0 or 10. On 20, do NOT run `up -d`:
#    the 4.0.0 containers keep serving, so the app looks healthy. Read the
#    findings (§12), restore the file (§7) or go back (below), and keep the
#    crontabs paused until you have.
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli check
echo $?

# 7. Cut over.
docker compose up -d
```

- Step 3 prints "keys to add" and "keys to remove" with counts and names. It
  exits `0` when it prints no `PROBLEM:` line and `1` when it does. A
  `PROBLEM:` line says why a file cannot be converted (a section missing,
  or written in a form it cannot place a key in), and step 4 then writes
  nothing. **The dry run does not load the result.** A file with a retired
  key other than the two theta ones passes it and fails only at step 4's
  check; the backup is already made, so restore it (going back, below), fix
  the key named and start again.
- A file that is already converted prints "Nothing to convert". Running it
  twice changes nothing and keeps the first backup.
- Step 4 exits `0`. If it exits `1` with "Converted, but the file does not
  load", **do not start the app**: read why with the same mount, so the check
  reads the host's file and not the image's copy:

  ```bash
  docker compose run --rm --no-deps -v "$PWD/config:/app/config" jobs \
      python -m deltadewa.ips_config --check config/ips.yaml
  ```

  then go back, below. If it exits `1` with "cannot write", `config/` is not
  writable by the container's user: `config/` belongs to `deploy` (it is in
  the checkout), so the container's UID must match `deploy`'s (`APP_UID`,
  §1). Nothing was changed.

**Verify:**

1. `curl http://<tailscale-ip>:8050/health`: `state_loaded: true`,
   `pricing.priced: true` and `boot_wiring.ips_loaded.ok: true`, and
   `status` not degraded with no `history.findings` (§12): `state_loaded`
   covers the book only.
2. **Read the keys step 4 named, and set each on purpose.** The converter
   wrote the number 4.x used when the file said nothing. That is the safe
   choice, not necessarily yours: the shipped `config/ips.example.yaml` shows
   a starting point for each, and some differ (`convexity.skew_steepening` is
   `0.0` in a converted file and `0.08` there). Edit `config/ips.yaml`, rebuild
   (step 5) and run `docker compose up -d` (a `restart` reuses the old
   image and keeps the old policy).
3. **Restore both crontabs.**

**Expect in the first digest:** "What changed" may show one crossing you have
not seen, on the worst leg's plan action (the stored worst-leg word is now one
per reason, so a snapshot that held "N/A" crosses once). **Roll dates can move
by up to about four days**: the window is counted in calendar months before
each leg's own expiry, not 30 days a month, so a leg can read ROLL BY or ROLL
NOW a day or two earlier or later than on 4.x. **`/health` names a fault by its
exception type only**, adds `origin` to `feed.chain` and `feed.rate`, and reads
`NOTHING CACHED` for an empty series: a watcher that parses the fault message
needs updating. The refresh job now exits (4) before fetching when `ips.yaml`
does not load. A leg graded only by the book's
convexity shortfall no longer reads ROLL, because a leg's verdict is its own
triggers' (the shortfall is still a breach, and the queue still asks about
it). `/design` Roll status counts fewer legs asking, for the same reason.

**Going back** is safe at any time: nothing but `config/ips.yaml` changed.
With the crontabs still paused:

```bash
cd ~/deltadewa
docker compose stop app
cp config/upgrade-backup-5.0.0/ips.yaml config/ips.yaml
git checkout v4.0.0
docker compose build app jobs
docker compose up -d
```

Then check `/health` reads `state_loaded: true`,
`boot_wiring.ips_loaded.ok: true` and a `status` that is not degraded, and
**restore both crontabs**. Once you are satisfied with 5.0.0, delete
`config/upgrade-backup-5.0.0/`: it holds your old policy.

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
  MarketData.app API token for the option chain, §4.1; read by the refresh
  job alone, never logged),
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
  unencrypted push. Nothing else creates it, so on a new droplet run:

  ```bash
  # Replace the two words in capitals with the two PUBLIC keys (the age1...
  # lines): the operator's, then the escrowed one. Left as they are, the
  # check below prints 0.
  sudo install -d -m 755 /etc/deltadewa
  printf '%s\n%s\n' OPERATOR_PUBLIC_KEY ESCROW_PUBLIC_KEY \
      | sudo tee /etc/deltadewa/backup-age-recipients.txt > /dev/null
  # Check: must print 2. Any other number, and the cron fails every night.
  sudo grep -c '^age1' /etc/deltadewa/backup-age-recipients.txt
  ```
 Losing the recipients file itself is not a recovery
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

# Weekly digest — build only, no email (files land under exports/reports/weekly/:
# the digest, `report-<date>.md`/`.html` (the full report the email links to,
# served read-only by the app at /report/weekly/<date>), and the snapshot).
# NOT a scratch preview: it overwrites that day's files, so a link already sent
# opens the rebuilt report, and the snapshot is next week's baseline.
docker compose run --rm --no-deps jobs python -m deltadewa.reporting.weekly_report --as-of 2026-08-05

# Weekly digest — build and send
docker compose run --rm --no-deps jobs python -m deltadewa.reporting.weekly_report --send-email

# Offsite backup push (root; needs the SSH key from §10). As written, this
# works with /etc/deltadewa/backup.env (§9, Option A). A manual run does not
# see variables set in root's crontab, so with Option B pass them inline:
#   sudo BACKUP_REMOTE='...' BACKUP_HEARTBEAT_URL='...' <same script path>
sudo /home/deploy/deltadewa/ops/backup-exports.sh > /tmp/backup-run.txt 2>&1
status=$?
cat /tmp/backup-run.txt
# The ping is sent only when the run exits 0 (a failed run never pings, and
# its output says why) and the output has neither of the two ping messages.
# A run that did nothing can still read like success, so this decides:
if [ "$status" -ne 0 ]; then
    echo "FAILED (exit $status): nothing was pinged; read the message above"
elif grep -q 'not configured' /tmp/backup-run.txt; then
    echo "NO PING: BACKUP_HEARTBEAT_URL was not set for this run (§9)"
elif grep -q 'ping failed' /tmp/backup-run.txt; then
    echo "PING FAILED: the push landed but the URL did not answer (§13)"
else
    echo "pushed or unchanged, and the ping was sent"
fi
rm -f /tmp/backup-run.txt

# Position history (#313): start it (once), take a mark by hand (e.g. a
# quarter-end boundary; at most one per date), or list what's recorded.
# `status` ends with what `check` finds, with the same exit code, and says
# the lots reconcile only when the history is whole
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli init
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli mark
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli status
# Read-only health check; the exit code is 0 nothing degrades, 10 something
# to do but every file is whole, 20 damaged (§13). It prints each finding
# first, including what could not be checked
docker compose run --rm --no-deps jobs python -m deltadewa.history_cli check
```

**The pricing feed.** A refresh run fetches eight series: the six
market-environment readings, the FRED yield `pricing_feed.rate_series` names
(`rate`) and the SPX option chain (`chain`). The chain is the last fully
closed session, cached raw as `mdchain_SPX` (a few MB), with the previous
session's copy beside it as `.prev`. When the newest released session is
already cached (a weekend, a holiday, a second run the same day) no chain
request is made: the log says `no chain request made`, the entry's
`fetched_at` moves to now, and the series counts as refreshed. To ask again
anyway (the vendor corrected a session you hold), add `--refetch-chain` to
the refresh command. A chain or rate that does not arrive fails the run (exit
`4`, no ping): it does not stop the other series. After a live chain fetch the
job appends the session to `exports/chain-history/`; a failure there is
logged and never changes the exit code. What the book is priced on, and when
the app reads it, is §4.1: the app reads once, when it starts, so a refresh
run by hand changes nothing on the pages until the app restarts.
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
for the four Cboe series, then `Fetched 4/8 series live`, exit `1` and a
heartbeat ping. (`--refetch-chain`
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
|`1`|Some series refreshed+verified live, some did not, with the chain and the rate among those that did (partial — routine for FRED's VIXCLS lag)|Data cache (the series that succeeded) + refresh manifest|Yes|
|`2`|No series fetched live at all (a fetch failure)|No data cache writes this run — refresh manifest still written, recording an empty series list (not if the run stopped on an unexpected error)|No|
|`3`|At least one series fetched live, but none of it reads back through the app's own read path (#377, a write-readability failure — distinct from exit 2: the network worked, the write didn't land somewhere this process's own read path can see)|Data cache write happened but couldn't be confirmed readable + refresh manifest|No|
|`4`|No pricing feed (#541): `config/ips.yaml` did not load (nothing is fetched, #651), or the chain or the rate was not fetched and read back|When the policy loaded: the series that succeeded (and chain history, if the chain was one) + refresh manifest. When it did not: nothing|No|
|`5`|The chain was fetched and read back, and lists **none** of the held, unexpired contracts (#542)|The series that succeeded + chain history + refresh manifest|No|

See `deltadewa/marketdata/refresh.py`'s module docstring for the
authoritative version of this table.

**What a failed refresh looks like.** `logs/refresh.log` holds a
`refresh: FAILED (exit n), <why>; skipping heartbeat ping` line, followed by
the output of the cron line's restart (`grep 'refresh: FAILED'
logs/refresh.log`), and the refresh heartbeat goes overdue (§13). The app is
still restarted and prices on the last good close. A run that stopped on an
unexpected error says `refresh: run FAILED unexpectedly` instead. Neither line
means the job never ran: read the compose error in the log.

- **Exit `4`.** If the log says `did not load`, nothing was fetched: the
  freshness window, the skew window and the pricing feed are all policy, so
  there is no stand-in. Fix `config/ips.yaml` (the error is on that line),
  then rebuild and check it (§5, "IPS policy file").
  Otherwise look for `live fetch failed (…)`, `chain: FAILED` or
  `chain: NOT refreshed`, or the same for `rate`: a missing or rejected
  `MARKETDATA_TOKEN`, the vendor down, or FRED down. One bad night raises this
  too; run the refresh again by hand before looking further. This is the job's
  report on one run, not the pages' **PRICING FEED DOWN** alarm (§4.1).
- **Exit `5`.** The log says `n of n held contracts are not listed`. The chain
  arrived but cannot price the book: a truncated response, a narrower expiry or
  strike window at the vendor, or a changed symbol root. Check the book's
  contracts under **Positions**, then run the refresh with `--refetch-chain`.
- **After a re-run by hand succeeds**, `docker compose restart app`: the app
  reads prices once, at start.
- **Some contracts missing** is not a failure: the log says
  `k of n held contracts are not listed`, and those lots price on an older
  quote, which the pages say.

A book that cannot be read (`could not read the book`) is not checked against
the chain, and never fails the run by itself.

**Weekly digest exit codes** — a manual `echo $?` after the command above
is a documented diagnosis, not a guess:

|Exit|Meaning|Files written?|Heartbeat pinged?|
|---|---|---|---|
|`0`|Sent (or, without `--send-email`, built and written). When nothing is priced, the message is the short PRICING FEED DOWN notice|md/html/snapshot and the full report `report-<date>.md`/`.html`, + the week's mark (nothing priced: digest md/html only, no report, no snapshot and no mark)|Yes — the *only* outcome that pings `DIGEST_HEARTBEAT_URL`|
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

# Latest digest, full report (report-<date>.html) + snapshot files
ls -t ~/deltadewa/exports/reports/weekly/ | head -6

# Market-data cache freshness (mtimes should track the refresh schedule)
ls -la ~/deltadewa/cache/

# Last backup commit actually pushed. `git log -1` alone reads the LOCAL
# HEAD, and the script commits before it pushes, so a failed push still
# shows a fresh commit. Ask the remote too (exports/ is a root-owned git
# repo, so ask as root, which also holds the SSH key):
sudo git -C ~/deltadewa/exports log -1 --format='%H %ci'
local_head=$(sudo git -C ~/deltadewa/exports rev-parse HEAD)
remote_head=$(sudo git -C ~/deltadewa/exports ls-remote --exit-code origin main | cut -f1)
if [ "$local_head" = "$remote_head" ]; then echo "landed"; else echo "NOT LANDED: remote has ${remote_head:-nothing (unreachable?)}"; fi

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

`status` covers three things (#393, #445): the boot wiring below, the one
feed alarm (§4.1), **and** the position history. It is still only ever
`"ok"` or `"degraded"`. Which one is at fault is in the sibling fields, all
`null` when there is nothing to say: `provenance_error`, `boot_wiring_error`
and `history_error` name a *fault while assessing* (#381/#395) by its
type only, e.g. `OSError`: the message and traceback are in the log (#655),
`resolution_error` and `surface_error` a fault while pricing,
`freshness_reason` the feed alarm, and `history` the history's findings.

An excerpt. The response also carries `state_loaded`, `state`,
`market_data` (the VIX-family readings, with `market_data.feed` for the
cached chain and rate and their `sessions_behind`) and `pricing`:

```json
"status": "ok",
"freshness_reason": null,
"resolution_error": null,
"surface_error": null,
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
- **`freshness_reason` is non-null when the feed alarm is up.** It is the
  alarm's own sentence, the same one the header shows: "PRICING FEED DOWN:
  prices from the <session> close, n sessions old…", or "nothing is priced".
  Start at §11's refresh command and its exit code, check
  `logs/refresh.log` for the `chain` and `rate` lines, then restart the app.
  It is worked out on each request, so it appears without a restart.
- **Stale market-environment readings, an active override and a due dividend
  do not set `status`** (§4.1). They are in the header and the digest.
- **`pricing` says what prices the book:** `priced`, `priced_session`,
  `sessions_behind` and `limit`; `legs_by_origin` (`FETCHED`, `LAST_GOOD`,
  `FILL`, `OVERRIDE`, `EXPIRED`, `UNMEASURED`); `overrides`, each with your
  value and the feed's; `dividend_confirmed_at`; `spot_check`, the chain's
  spot against the CBOE index close (a check only, never a price);
  `resolved_at`, when the app read the prices; `newer_cached_session`
  when the cache holds a later close: restart the app to price on it (§4.1);
  `oldest_quote_sessions_behind`, the age of the oldest quote or fill pricing
  a lot; and `lots_on_old_quotes`, how many are past the limit while the
  other prices are newer. `lots_on_old_quotes` counts only lots older than
  the close the rest of the book is priced from: a lot on that close itself
  is the feed's age, which the feed alarm says. Neither moves `status`.
- **`history.findings` lists what is wrong with the position history**
  (9d.3), each with its `condition`, the `file`, a `detail` sentence and
  whether it `degrades` `status`. These degrade it: `UNREADABLE` (a file
  does not parse), `LOST` (a file holds fewer records than the last weekly
  snapshot counted), `NO MARK` (trades are recorded and there is no mark
  file at all), `DUPLICATE`
  (one record twice), `UNEXPLAINED` (the history cannot explain a lot the
  book holds; run §5.1's `history_cli status` for which) and `MARK LATE`
  (the newest weekly mark is older than `history.mark_late_after_days`).
  `LOSS UNCHECKED` (no weekly snapshot gives a record count to compare
  with), `PERIOD NOT RECONCILED` (a period between two marks cannot be tied
  to statements), `GAP` (a past stretch with no mark), `SNAPSHOT SKIPPED` (a
  weekly snapshot file could not be read) and `NOT STARTED` are said and leave
  `status` alone. A skipped snapshot is also said beside the queue on `/monitor`,
  `/design` and in the digest, which count its week as "not recorded" in
  every week count: restore the named file from the backup (§7) and the count
  closes up at once. A snapshot is only a week's summary, so losing one costs
  that week's count, comparison and record count, never the position
  history. The queue holds the same findings as "do this" items, so
  the digest's subject carries them. What to do, by condition:
  - `UNREADABLE`, `LOST`, `DUPLICATE`: **restore the one file from the
    backup (§7; §7.1 step 5 shows taking a single file from an earlier
    commit)**. Do not edit it by hand, and do not run `init` again.
  - `NO MARK`: trades are recorded but `marks.jsonl` is not there. If the
    file was lost, restore it from the backup (§7) and do not run `init`. Only
    if the history was never started does §5.1's `history_cli init` apply.
  - `UNEXPLAINED`: the history does not account for a lot the book holds.
    Run §5.1's `history_cli status` for which lot, then record the missing
    trade through `/design` (§6.1), or group or correct the lot there.
  - `MARK LATE`: see why Monday's digest took none (`logs/weekly_report.log`,
    §13), mend that, then take the mark by hand with §11's `history_cli
    mark`. At most one mark is taken per date.
  - `LOSS UNCHECKED`: a lost record would not be seen, and `check` still
    exits `0` or `10`, so **the nightly backup still archives**. Before the
    first weekly digest this is expected and the next digest clears it. At
    any other time, restore the `snapshot-*.json` files from the backup (§7)
    and compare §5.1's `status` counts with what you expect.
  - `PERIOD NOT RECONCILED`: run §5.1's `history_cli status` for each
    period's reasons. A Remove or a fee not captured stays in the record, so
    the finding stays too; a missing fee or price can be corrected on
    `/design` (§6.1).
  - `GAP`: a stretch with no mark is in the past and cannot be filled. It is
    said so the record is honest; nothing to do unless the file was lost
    (then restore it).
  - `SNAPSHOT SKIPPED`: restore the named `snapshot-*.json` from the backup
    (§7); the week count closes up at once.
  `history` is `null` without a policy; `history_error` names a raise while
  assessing it, and degrades `status`.
- **`resolution_error` is non-null when resolving the pricing inputs
  failed.** The book is then priced on the recorded history alone, or not at
  all; `status` reads `"degraded"`, and the app still boots and the weekly
  email still sends. The message names the fault; the log has the traceback.
- **`surface_error` is non-null when candidates cannot be priced** from the
  chain. Held lots are still priced.
- **`exercise_style_wired: false`** means a new lot with no explicit
  `exercise_style` will be refused — check `pricing.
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

**What `/health`'s words mean.** Each is a word the pages and the digest
also say; none is a new status.

- **`status`**: `ok` (the boot wiring holds, the feed alarm is not raised and the
  history has no degrading finding) or `degraded` (one of those is not true;
  the sibling fields say which).
- **A feed series' `quality`** (`feed.chain`, `feed.rate`, and each
  `market_data.series` reading): `LIVE`, fetched over the network just now;
  `CACHED`, fetched earlier and still inside `market_environment.
  data_ttl_minutes`; `STALE`, fetched data kept past that time; `STATIC`,
  made-up reference data, not a market reading; `UNAVAILABLE`, the provider
  returned nothing (market readings only). For `feed.chain` and `feed.rate`
  the word for nothing cached is `NOTHING CACHED`. It is not the feed alarm's
  word: the cache is read on every request, while `status` follows the alarm
  read on the prices the app started with, so the two can differ until the
  next restart (an emptied cache reads `NOTHING CACHED` beside `status: ok`);
  `ERROR` means reading the cache raised, and the log has the traceback. Only the feed
  alarm moves `status`, never a market reading's quality.
- **A feed series' `origin`** (`feed.chain`, `feed.rate`): where the price
  came from, in the pages' own word: `Fetched`, or `Last good` once a newer
  session has been released. `quality` is how fresh the reading is; `origin`
  is where the price came from. A series with nothing cached, or that could
  not be read, has a null `origin`.
  The two can read differently for one price, and neither is wrong: a chain
  fetched earlier is `CACHED` (its file is still inside its time) and
  `Fetched` (it came from the feed). The pages say the origin of a priced
  chain and rate. The quality words grade a market reading (VIX, term
  structure, SKEW), as the digest's market-readings line prints them.
- **A history `condition`**: said above, one clause each.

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
  success (exit 0 or 1) within the grace window — either the cron entry
  itself stopped firing, CBOE/FRED have been unreachable for longer than a
  routine early-morning lag (exit 2), every series fetched live but none of
  it read back through the app's own read path (exit 3, #377 — a
  write-readability failure, distinct from a fetch failure), no pricing feed
  arrived (exit 4: `ips.yaml`, the chain or the rate), or the chain lists
  none of the held contracts (exit 5).
  Check `~/deltadewa/logs/refresh.log`, then run §11's refresh command by
  hand and read its exit code (`echo $?`; see §11's exit-code table:
  0/1 partial-or-full success and read-back-verified, 2 total fetch
  failure, 3 fetched but unreadable back through this process's own read
  path, 4 no pricing feed, 5 no held contract on the chain). After a run that
  succeeds, `docker compose restart app` so the pages read what it fetched.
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
  hand (§11's block, which prints the output and checks that the ping was
  sent; then §12's `landed` check, which also fails when a push did not
  land). **A no-op run only pings after confirming the remote (#252):**
  on the "nothing to commit" path the script now runs `git ls-remote`
  against `origin main` and compares it to local `HEAD` before pinging —
  a genuinely unreachable remote or a SHA mismatch (an earlier push that
  silently didn't land) both fail the run and skip the ping, rather than
  reporting green on an unchanged local tree alone. Look for `does not
  match local HEAD` or `could not reach origin` in the log for that
  failure mode specifically. **The backup also stops on a damaged position
  history (9d.3, #445):** before archiving, it runs `history_cli check` in
  the `jobs` container. `the position history is damaged` in the log means
  a history file is unreadable, lost records or holds one twice: the last
  good archive is kept and nothing is pushed, so restore the file from it
  (§7) rather than let tonight's copy replace it; the `history_cli` lines
  just above say which file. `could not be checked` means the check did not
  run to an answer: `history_cli check` exits `0` (nothing degrades, though a
  finding may be printed, such as a gap), `10` (a finding degrades: a late
  mark, or a lot the history does not explain) or `20` (damaged), and **any
  other code, a crash or a container that never started, is treated as
  unchecked, never as whole**. Look for docker on root's PATH (cron's is short), a built
  `jobs` image (`docker compose build jobs`), and `.env`'s SMTP block, which
  `jobs` needs. Neither a stopped nor an unchecked run pings. A late mark
  alone (exit `10`) does not stop the backup.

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

This is the operator's check that a lost server could be rebuilt. The
program's own quarterly review, of the hedge itself, is
[`quarterly-review.md`](quarterly-review.md).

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
