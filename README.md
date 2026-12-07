# Personal Health & Training System

A local system that collects my wearable, nutrition, training, and journal data, computes stats and
rule-based recommendations in code, and uses a local LLM **only to phrase them** as a short daily
coaching message. Everything runs on my own machine.

<p>
  <img src="docs/screenshots/app-today.png" width="230" alt="Tracker app: today's recovery, load, and coaching">
  <img src="docs/screenshots/app-briefing.png" width="230" alt="Tracker app: the morning briefing, one sentence opened to the numbers behind it">
  <img src="docs/screenshots/app-screens-today.png" width="230" alt="Screens: today's timeline across phone and desktop, with Garmin stress, sleep, and notifications">
</p>
<p>
  <img src="docs/screenshots/app-food.png" width="230" alt="Tracker app: food log">
  <img src="docs/screenshots/app-coach.png" width="230" alt="Tracker app: a rule change awaiting approval">
  <img src="docs/screenshots/app-screens-notifications.png" width="230" alt="Screens: notifications by app and channel, with the stress finding and a suggestion to try">
</p>

*Screenshots use the synthetic demo athlete; no real health data is in this repo.
[Every page, phone and desktop](docs/screenshots/README.md).*

## How it works

```mermaid
flowchart TD
    G[Garmin Venu 3<br/>sleep, HRV, RHR, runs, effort] -->|morning pull| R[(raw.ingest<br/>untouched payloads)]
    A[Tracker app<br/>food, lifts, weight, journal, games, injuries] -->|writes directly| C
    R --> C[(core tables<br/>cleaned facts)]
    C --> F[(daily_features<br/>one row per day, baselines, z-scores)]
    F --> E[Rules engine<br/>thresholds from rule_parameter]
    E --> D[Recommendation + checkable actions]
    D --> L[Local LLM<br/>phrases only, output checked]
    D --> DB[Dashboard<br/>Streamlit, read-only]
    D -->|next morning| GR[Grading job<br/>followed? outcome vs baseline]
    F -->|weekly| S[Stats job<br/>hypotheses -> insights]
    S --> T[Tuning + promotion proposals]
    GR --> T
    T -->|approved by me| E
```

**Principles:**

1. Code decides; the LLM phrases.
2. Everything is local.
3. Every load is an idempotent upsert.
4. Every recommendation records what it saw.
5. New rules run hidden (shadow mode) until my data supports them.
6. Recovery is judged against **my** rolling baseline.
7. Logging takes under two minutes a day.

| Part | What it is |
|---|---|
| `src/healthtracker/ingest`, `transform` | Garmin Connect pull (`garminconnect`), FIT fallback, raw -> core parsers, overlap merge (Garmin wins), intraday stress, Body Battery, and steps |
| `features` | `daily_features` (baselines over *eligible* days, HRV/RHR bands), session features, one internal load scale with sprint/jump/shoulder channels, aerobic fitness trend, sleep regularity, readiness with weights learned from how sessions went (shadow), long-term trends and WHO minutes |
| `rules` | Starter rules + experiment protocol; thresholds live in the DB so they can be tuned without code |
| `recommend` | Recommendation, structured actions, next-day grading, fair (state-matched) grading of advice, the briefing's descriptive observations |
| `llm` | Ollama or OpenAI-compatible client; the detailed briefing, one call per section with every sentence citing its numbers; output guard; per-section template fallback |
| `screen` + `collectors/` | Screen and device usage: device tokens and the ingest endpoint, app categories, active-time features (idle rule with media and gamepad exceptions), suggestions; the desktop/laptop ActivityWatch collector |
| `stats` | Bayesian effect estimates with cited priors, doses, lags, and pooling; the OLS + HAC cross-check; exploratory screens; randomized block experiments; ranked insights; forecasts backtested against naive; change points; unusual-day explanations; the notification stress event study; a weekly shadow-comparison log |
| `planning` | Season phases, a session library, and next week's plan: spacing, ramp caps, progression and deloads, WHO minutes, return to ultimate, weather, injury restrictions |
| `medication` | Adherence tracking with approved message templates only; sensitive tables kept away from the LLM |
| `goals` | Weight goals that set calorie/protein targets from my own energy balance; performance, health, and habit goals tracked from `daily_features` |
| `api` + `web/` | FastAPI + React app: food (barcode scanning via Open Food Facts), water, lifts, games, weight, journal, injuries, goals, Screens; installable from the browser, or as the Android app (`web/android`, Capacitor) with the phone collector, offline outbox, and local notifications |
| `dashboard` | Streamlit + Plotly, read-only; styled like the app and usable on a phone |

The schema is `db/migrations/001_schema_v3.sql` (raw / core / analytics / knowledge layers) plus
`002_app_support.sql` and the later numbered migrations (`005_goals.sql` adds goals, `006_water.sql`
water intake). Migrations run automatically on `docker compose up`. Design decisions are in
[docs/design-notes.md](docs/design-notes.md).

## Quick start

Needs Docker with the compose plugin, and [Ollama](https://ollama.com) with the model pulled:

```bash
ollama pull qwen3:14b              # ~9 GB; any model works, set LLM_MODEL in .env
cp .env.example .env               # then set POSTGRES_PASSWORD (and the URLs that contain it)
docker compose up -d               # db, migrations, api + app, dashboard, scheduler
```

To use another LLM server instead of Ollama (llama.cpp, vLLM, LM Studio, or anything else that
speaks the OpenAI chat API with `response_format` JSON schemas), set these in `.env`:

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama` (native API at `OLLAMA_URL`) or `openai` |
| `LLM_BASE_URL` | none | OpenAI-compatible base URL ending in `/v1`, e.g. `http://192.168.40.21:9292/v1` |
| `LLM_MODEL` | `qwen3:14b` | Model name the server expects |
| `LLM_API_KEY` | `none` | Sent as `Authorization: Bearer …`; most local servers ignore it |
| `LLM_TIMEOUT_S` | `120` | Per-request timeout; a timeout or connection error means "LLM down" and the template is used |

Either way the same checks, single retry, and template fallback apply, and the reason lands in
`analytics.recommendation.llm_check`. Thinking models are fine: only the final `content` is read.

- Tracker app: http://localhost:8000
- Dashboard: http://localhost:8501

**Try it with sample data first.** The demo builds a separate `healthtracker_demo` database with
180 days of a synthetic athlete, with real-looking Garmin payloads and planted effects, and never
touches your real data:

```bash
docker compose --profile demo up -d     # app on :8001, dashboard on :8502
```

## Connect Garmin

The Garmin password is never stored. Log in once; refresh tokens go to `./secrets/garmin`.

```bash
docker compose run --rm -it api healthtracker garmin-login      # asks for email, password, MFA code
docker compose run --rm api healthtracker nightly               # test it: ingest_garmin should be ok
docker compose run --rm api healthtracker garmin-backfill --days 45    # everything since the watch was set up
docker compose run --rm api healthtracker backfill --start 2026-06-01
docker compose run --rm api healthtracker coverage                      # any day missing sleep, HRV, or resting HR?
```

`coverage` lists days without overnight data (watch off or not synced) and which Garmin fields the
stored payloads actually carry, so nothing downstream relies on a field this watch never sends.

During login, `429 ... rate limited` warnings are normal; the client falls back to another login
method. It worked if it ends with `Tokens saved`. Tokens last months; if `healthtracker status` shows
`ingest_garmin failed`, log in again. A long backfill can also hit a 429; wait an hour and rerun it
(it skips what it already has).

The scheduler pulls at 04:00, 07:30, and 10:30, and runs the weekly loop on Sunday at 20:00, all in
the `TZ` from `.env` (`docker/crontab`). The 04:00 run picks up yesterday's workouts and logs; last
night's sleep and HRV only exist after the watch syncs in the morning, so the later runs fill them
in (every run is an upsert). After syncing your watch you can also tap **Refresh** in the app.

On the phone, Garmin Connect only needs to be installed and signed in; it syncs the watch in the
background. On Android, set it to **Unrestricted** battery use (Settings → Apps → Garmin Connect →
Battery) so the phone doesn't put it to sleep. Opening it for a few seconds forces a sync.

If the unofficial API breaks, export activities as FIT from Garmin Connect, drop them in
`data/inbox/`, and run `docker compose run --rm api healthtracker import-fit /data/inbox`.

## Use it from your phone (Tailscale)

The services listen on localhost only. Tailscale makes them reachable from your devices, and only
from them, over HTTPS. The camera barcode scanner needs HTTPS.

```bash
curl -fsSL https://tailscale.com/install.sh | sh      # or: sudo apt-get install -y tailscale
sudo tailscale up                                     # opens a login link
sudo tailscale serve --bg --https=443  http://127.0.0.1:8000    # tracker app
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8501    # dashboard
tailscale serve status
```

`serve` needs HTTPS certificates turned on for the tailnet: in the admin console under **DNS**,
enable MagicDNS and **HTTPS Certificates**. The serve config survives reboots. If the install
script stops at `apt-get update` because some *other* repository is broken, the Tailscale repo is
already added; just run `sudo apt-get install -y tailscale`.

On the phone, install the Tailscale app and sign in with the same account (turn on *Start on boot*,
and on Android optionally *Always-on VPN*), then open `https://<machine>.<tailnet>.ts.net`:

- **Android (Chrome):** menu ⋮ → **Install app** (or **Add to Home screen** → Install). It opens
  full screen from its own icon and shows up in the app drawer.
- **iPhone (Safari):** Share → **Add to Home Screen**.

In the app, set *Settings → Dashboard address* to `https://<machine>.<tailnet>.ts.net:8443`.
Logging needs the computer running (your data stays on it); with it off, the app still shows what
it last loaded.

**Updates** reach the phone without GitHub: rebuild on the computer (`docker compose up -d --build`)
and the installed app picks up the new version the next time it is opened or brought to the front.
Android does not refresh an installed app's home-screen **icon**; uninstall and reinstall the app to
get a new one (your data is on the computer, so nothing is lost).

## Android app and screen time

The same React app also comes as an Android app (Capacitor). It adds what a browser can't: it
works offline (recent screens are kept, and food, water, journal, tags, and check-ins wait in an
outbox until the tailnet is back), it posts local notifications (briefing ready, check-ins,
experiment days) by polling the server, with no outside push service, and it collects phone
screen time. Computers send screen time through a small ActivityWatch collector. Nothing leaves
the tailnet.

**What is collected, and what never is.** Apps (package or window class), notification channel
and category, browser *domain*, times, durations, how a notification was dismissed, and screen and
unlock state. Never notification text or titles, window titles, full URLs, or message content.
Messaging apps are counted as `messaging_people` and never looked at more closely.

<p>
  <img src="docs/screenshots/app-screens-week.png" width="200" alt="Screens: hour-by-day heatmap of screen minutes">
  <img src="docs/screenshots/app-screens-sleep.png" width="200" alt="Screens: phone use before sleep and after waking, night over night">
  <img src="docs/screenshots/app-screens-focus.png" width="200" alt="Screens: deep-work blocks by day and app switches an hour">
  <img src="docs/screenshots/app-screens-coverage.png" width="200" alt="Screens: each device's last sync and two weeks of coverage">
</p>

### Register each device

```bash
docker compose run --rm api healthtracker device add phone   --kind phone     # prints a token once
docker compose run --rm api healthtracker device add desktop --kind desktop
docker compose run --rm api healthtracker device add laptop  --kind laptop
docker compose run --rm api healthtracker device list
```

A lost token can be replaced with `healthtracker device rotate <name>`.

### Install the app on the phone

The homelab serves the newest signed build at `https://<machine>.<tailnet>.ts.net/downloads/`.

- **Obtainium (recommended, keeps it updated):** add an app with source *HTML*, URL
  `https://<machine>.<tailnet>.ts.net/downloads/`. It finds `training-log-<version>.apk` on the
  page. The app also shows a "new version available" line when the server has a newer build.
- **By USB:** turn on developer options (Settings → About phone → Software information → tap
  *Build number* seven times), then Settings → Developer options → *USB debugging*. Then
  `adb install -r data/apk/training-log-<version>.apk`.
- **Wireless debugging:** Developer options → *Wireless debugging* → *Pair device with pairing
  code*, then on the computer `adb pair <ip>:<pair-port>` (enter the code), `adb connect <ip>:<port>`,
  and `adb install -r …` as above.

Open the app → More → Settings → **This device**: the `https://` address from Tailscale and the
phone's token. Then grant the four permissions listed there:

| Permission | On the phone (One UI) | Or with adb |
|---|---|---|
| Usage access | Settings → Apps → ⋮ → Special access → Usage data access → Training Log | `adb shell appops set org.healthtracker.app GET_USAGE_STATS allow` |
| Notification access | Settings → Notifications → Advanced settings → Notification access → Training Log | `adb shell cmd notification allow_listener org.healthtracker.app/org.healthtracker.app.collector.NotifListener` |
| Battery: Unrestricted | Settings → Apps → Training Log → Battery → *Unrestricted* | `adb shell dumpsys deviceidle whitelist +org.healthtracker.app` |
| Notifications | the app asks; or Settings → Apps → Training Log → Notifications | `adb shell pm grant org.healthtracker.app android.permission.POST_NOTIFICATIONS` |

Samsung also puts apps to sleep on its own: Settings → Battery → *Background usage limits*. Make
sure Training Log is in neither *Sleeping apps* nor *Deep sleeping apps*, and add it to *Never
auto sleeping apps*. If the phone sends nothing for 6 hours while the watch shows you awake, More →
Screens → Coverage says so.

Uploads run every 15 minutes on Wi-Fi and hourly on mobile data. Android keeps usage events for
about 7 days, so if the phone can't reach the tailnet for 5 days it notifies you.

**Budgets to check after a week:** battery about 0.2-1% a day
(`adb shell dumpsys batterystats --charged org.healthtracker.app`, see *Estimated power use*),
uploads under 20 MB a month (Settings → Connections → Data usage → Training Log), and about
0.4 MB a day of screen data on the server (`healthtracker device list`, and the Coverage page).

### Build the app yourself

```bash
scripts/build_apk.sh --new-keystore   # once: makes ~/.config/healthtracker/keystore.jks
scripts/build_apk.sh                  # builds, signs, and publishes to data/apk/ (served at /downloads/)
```

It needs JDK 21 and the Android SDK (platform 36); the script looks in `~/Android/jdk` and
`~/Android/sdk`, or `JAVA_HOME` and `ANDROID_HOME`. **Back up the signing key**
(`~/.config/healthtracker/keystore.jks` and `keystore.properties`) somewhere off the machine, e.g.
an encrypted USB stick or a password manager's file attachment. Android only installs an update
signed with the same key; without it the app has to be uninstalled, and its offline outbox and
unsent screen data go with it.

### Desktop and laptop collector

```bash
collectors/desktop/install.sh     # on each computer; asks once for the API address and token
```

It installs ActivityWatch's server and [awatcher](https://github.com/2e3s/awatcher) in your home
directory (no sudo), a small watcher for media playback and gamepad play, and a systemd user
timer that sends screen time every 5 minutes (with a queue on disk for when the tailnet is down).
Running it again upgrades or repairs it.

- **Idle:** a screen that is on with no input for 5 minutes is idle, counted from the last input
  (`ANALYSIS_SCREENTIME.idle_minutes`). Video playing in the focused app, or a game played with
  a controller, still counts as use; each span records which rule kept it (input, media, gamepad).
- **KDE Plasma (Wayland):** works as is (awatcher uses a KWin script).
- **GNOME (Wayland):** install the *Focused Window D-Bus* extension, or the focused window is unknown.
- **One manual step:** install the ActivityWatch browser extension (*aw-watcher-web*, from the
  Firefox or Chrome add-on store) for per-site time. Without it, browser time counts as `browser`.
  Private windows are recorded without a domain.

Check it with `systemctl --user status aw-server awatcher ht-media-watch aw-push.timer` and
`python3 ~/.local/share/healthtracker-collector/aw_push.py --dry-run`.

## Dashboard

The dashboard (`:8501`, or `:8443` through Tailscale, or *More → Dashboard* in the app) is the
in-depth view of everything: recovery trends against your baseline, training load, nutrition
(calories, protein per kg, macros, water, weekly micronutrients against targets, meal and caffeine
timing), injuries, insights, coaching history, and pipeline health. It is read-only and dark, in the
app's colors and fonts (served locally from `src/healthtracker/dashboard/static`), and works on a
phone. Charts need data: recovery baselines take about 30 days of wear.

Micronutrients: every food records calories, protein, carbs, fat, fiber, sugar, sodium, caffeine,
and alcohol. Foods scanned by barcode also store iron, magnesium, calcium, potassium, zinc, and
vitamin D when Open Food Facts lists them. Foods without micronutrient data count as zero in the
weekly view, so a low number can be a data gap.

## Daily routine (under two minutes)

- **Morning (Today tab):** five journal taps, then your weight. Read the coaching and rate it.
- **Water (Today or Food tab):** one tap per glass or bottle; *Other* for any amount. The daily goal
  is about 35 ml per kg of body weight.
- **Meals (Food tab):** recent foods and saved meals take one tap; scan new barcodes. Tick
  *log complete* at the end of the day.
- **Games (Train tab):** minutes played and effort, since the watch is off during games.
- **Lifts (Train → Lift):** sets, reps, weight, and reps in reserve. "Last time" is prefilled.
- **Max HR (Settings → Heart-rate zones):** enter what you know once; it stays *provisional* until the
  max HR test confirms it (a chest strap confirms outright; a wrist reading must pass the cadence-lock
  checks). Zones, time in zones, and load for every past session are recomputed when it changes.
- **Performance tests (Train → Performance tests), about monthly:** max HR (once, then yearly), a 5 km
  time trial every 6-8 weeks, 10 m and 30 m sprints and jumps every 4 weeks. Each test shows how to run it
  and when it's next due; sprint and jump results can be goals.
- **Injuries (Body tab):** a daily pain check-in while an injury is active.
- **Goals (More → Goals):** set once. A weight goal (lose, gain, or maintain, at a chosen pace)
  sets your calorie and protein targets; the weekly job re-estimates what you burn from your own
  logs and proposes target changes for you to approve. Performance (5K, lift 1RM, pace at
  reference HR, VO2 max), health (resting HR, HRV), and habit goals (sleep, protein, complete food
  log, training days, alcohol) track themselves.

## Running it day to day

Nothing has to stay open on the computer. Docker, Tailscale, and Ollama start at boot (no login
needed) and every service has `restart: unless-stopped`, so a reboot brings everything back. The
computer only has to be on and awake: if it is off for a scheduled pull, that run is skipped (the
next one, or **Refresh**, catches up). Set the BIOS to *Restore on AC Power Loss → Power On* so it
comes back after a power cut.

From the project folder:

| Task | Command |
|---|---|
| What's running | `docker compose ps` |
| Live logs | `docker compose logs -f api` (or `dashboard`, `scheduler`) |
| Did the jobs run | `docker compose run --rm api healthtracker status` |
| Restart everything | `docker compose restart` |
| Deploy code changes | `docker compose up -d --build` |
| Stop / start | `docker compose stop` / `docker compose up -d` |

Avoid `docker compose down` for everyday use: it removes the containers, and they won't come back
at boot until the next `docker compose up -d`.

**Backups.** All data is in the `pgdata` Docker volume. Take a snapshot before risky changes (and,
once there is a second drive or another machine, on a schedule, kept off this disk):

```bash
mkdir -p data/backups
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d healthtracker -Fc' \
  > data/backups/healthtracker-$(date +%F).dump
# restore (replaces what is in the database now):
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d healthtracker --clean --if-exists' \
  < data/backups/healthtracker-YYYY-MM-DD.dump
```

`data/` is git-ignored, so backups never go to GitHub.

## Roadmap status

| Phase (plan) | Status |
|---|---|
| 1 Foundation: Postgres, Garmin ingestion, core tables, tracker app, `daily_features`, dashboard | Built |
| 2 Starter rules & coaching: recommendations, actions, grading, LLM phrasing | Built. Rules start in **shadow** mode; activate the fixed-target ones (protein, calories, post-game, short sleep) once a week of clean data exists |
| 3 Baselines, lifts, injuries | Built. Baseline rules stay dormant until `min_history_days` (about 21 days) |
| 4 Learning loop: weekly stats, insights, tuning with approval, self-experiments, shadow promotion | Built. First hypotheses need about 20 days per group |
| 5 Readiness model, clustering, change points, RAG | Readiness (v1, and v2 with learned weights), forecasts, and change points built in shadow (analysis upgrade, Nov 2026); clustering, RAG not started |
| Analysis upgrade (brief of 2026-11-04) | Built on branch `analysis-upgrade`, one commit per item; shadow components switch on by the brief's phasing table. Demo evaluation: [docs/evaluation.md](docs/evaluation.md) |
| Devices upgrade (screen time, Android app, detailed briefing) | Built on branch `devices-upgrade`; progress and judgment calls in [docs/devices-upgrade-progress.md](docs/devices-upgrade-progress.md). The briefing is live; screen effects and suggestions are in shadow |

## CLI

```
healthtracker init-db | migrate
healthtracker garmin-login | garmin-backfill --days N | import-fit PATH...
healthtracker nightly [--date D] [--skip-ingest] [--no-llm]
healthtracker weekly [--date D]
healthtracker backfill --start D [--end D] [--llm-days N]
healthtracker demo [--days 180] [--llm-days N]
healthtracker evaluate [--days 14,30,60,120] [--out FILE]   # methods vs planted effects, run times
healthtracker proposals list | approve param|status ID | reject ...
healthtracker rules list | set RULE_ID shadow|active|retired
healthtracker components                                    # shadow parts: planned date, data gate, evidence, DUE
healthtracker device add NAME --kind phone|desktop|laptop    # prints the device's token once
healthtracker device list | rotate NAME
healthtracker experiment HYPOTHESIS_ID [--start D] [--days 14]
healthtracker status | coverage [--days N]
```

Inside Docker, prefix with `docker compose run --rm api`.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
docker compose up -d db
.venv/bin/healthtracker init-db && .venv/bin/healthtracker demo
.venv/bin/pytest                                  # DB tests use TEST_DATABASE_URL
.venv/bin/uvicorn healthtracker.api.main:app --reload
cd web && npm install && npm run dev               # :5173, proxies /api to :8000
cd web && npm run demo                             # no backend: mock data; phone preview at :5173/demo.html
cd web && npx tsc -b                               # typecheck the app
.venv/bin/streamlit run src/healthtracker/dashboard/Today.py
scripts/build_apk.sh                               # Android app (needs JDK 21 and the Android SDK)
.venv/bin/python scripts/screenshots.py            # README screenshots, from the demo database
```

## Privacy

Real data lives in the Postgres volume and `./secrets` and never leaves the machine. Three outbound
calls exist, and any other needs sign-off:

- **Garmin Connect** (your own account).
- **Open Food Facts**: barcode lookups send only the barcode number.
- **Open-Meteo** (weather for outdoor sessions and the week's forecast): sends only a latitude and
  longitude rounded to 0.1 degree (about 11 km) and dates. The point is `HOME_LAT`/`HOME_LON` from
  `.env`, or on a day tagged as travel the session's rounded start point; GPS tracks never leave the
  machine. Leave `HOME_LAT` unset (or `WEATHER_ENABLED=false`) and no weather call is made. Weather data
  by [Open-Meteo.com](https://open-meteo.com/).

The LLM is local by default (Ollama on this machine). With `LLM_PROVIDER=openai`, the day's status
and actions go to `LLM_BASE_URL`; point it only at a machine you control, never a hosted API.

Medication data (the daily check) is sensitive: it never reaches the LLM (with either provider) or the recommendation
snapshot, the dashboard shows it only behind an opt-in toggle, demo screenshots never include it, and
the phone never stores it (fetched on demand, never in the offline cache, optional fingerprint lock).
There is no push service (web push would route through Google's or Apple's servers): the Android
app polls the server over the tailnet and posts its own notifications, hidden on the lock screen.
The sensitive tables are listed in `medication.SENSITIVE_TABLES`; a change point near a dose change is
recorded only in one of them and shown nowhere.

Screen data never includes notification text or titles, window titles, full URLs, or message
content: only apps (package or window class), notification channel and category, browser domains,
times, and screen/unlock state. Collectors drop the rest before sending and the server drops it
again before storing (raw copies included). Messaging apps are counted as one category, never by
app or conversation. Screen tables are commented `'screen'` (`screen.SCREEN_TABLES`) and reach the
LLM only as the briefing's daily aggregates (late phone use, night pickups, screen time against
usual). The Android app has backups and device transfer turned off, and keeps its token encrypted
with an Android Keystore key. Collectors talk only to the API over the tailnet.

The demo athlete's weather is synthetic and cached locally for a made-up home point; the demo and
the tests never call Open-Meteo.

`.env`, `secrets/`, and `data/` are git-ignored. This is not a medical device; anything concerning goes
to a doctor or physical therapist.
