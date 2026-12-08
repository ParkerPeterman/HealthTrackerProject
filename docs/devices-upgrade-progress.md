# Devices upgrade: progress and where to pick up

Working notes for the devices upgrade brief (`docs/devices-upgrade-brief.md`, kept out of git
because it names personal devices): **I** screen and device usage, **J** the native Android app,
**K** the detailed daily briefing. Branch **`devices-upgrade`** off `analysis-upgrade`, one commit
per work item, nothing pushed. Every convention in `docs/analysis-upgrade-progress.md` applies.

## Done (committed, tested)

| Item | What it added | Migration |
|---|---|---|
| K1-K3 | `recommend/observations.py`: descriptive observations every day (recovery, near misses, training, nutrition, outlook, learning, screens), each with an id, section, display-unit numbers, and its own sentence; `Margin` on threshold rules (`rules/base.py`), stored in `daily_flag.details.margins`; `llm/briefing.py`: one call per section, `{"sentences": [{"text", "refs"}]}`; `guard.check_section`; a failing section falls back to its template alone; `analytics.briefing_section`; Today shows sections, each sentence opens to its numbers; `COMP_BRIEFING` live; shadow-log line `briefing` | 051 |
| I1 | `core.device` (hashed tokens), `screen_session`, `presence_span`, `notification_event`, `unlock_event`, `device_heartbeat`, `device_gap`, `knowledge.app_category` (seeded with common public apps, window classes, domains), all commented 'screen' (`screen.SCREEN_TABLES`); `POST /api/ingest/screen` (bearer token, loopback/Tailscale only, gzip, per-type field whitelist applied to the raw copy too, upsert on (device, uuid), returns `acked_seq`); `healthtracker device add|list|rotate` | 052 |
| I2 | Garmin `stress` and `steps` endpoints (fail soft); `core.intraday_stress`, `intraday_body_battery`, `intraday_steps`, also from sleep payloads' overnight arrays; -1/-2 stay missing; sleep and activity windows marked; demo payloads on their own stream | 053 |
| I3 | `collectors/desktop/aw_push.py` (stdlib only: AW buckets by type, 10-minute re-read, titles and URLs dropped to class and domain, browser windows split by tab with private tabs domain-less, disk queue deleted only on ack, heartbeat, gaps), `media_watch.py` (MPRIS/idle-inhibitor media for the focused app, joystick events when a game is focused), `install.sh` (idempotent, user space, awatcher idle timeout from the API, systemd user units, 5-min persistent timer). Tested end to end against a real aw-server-rust and the API | – |
| J1-J7 + I4 | Capacitor 8 Android app in `web/android` with the native collector (UsageStats sessions/screen/unlocks/touches/shutdowns, NotificationListenerService without extras, media sessions), Room queue, WorkManager uploads (15 min Wi-Fi, hourly mobile), Keystore-encrypted token, local notifications by polling (no push service), backups off, medication never cached, biometric lock, offline cache and outbox with client UUIDs, CORS + device token for the app origin, 426 update gate, `scripts/build_apk.sh` (signed release, `/downloads/` for Obtainium), README setup. Run on an Android 16 emulator | 054 |
| I5 | `screen/features.py`: `analytics.screen_daily` and `screen_15min` per device and all devices; active time with the idle rule and its media/gamepad exceptions; unattended time; coverage (missing, never zero; devices count from their join date); pickups, notifications (tap rate, wakes), switches, phone-while-desktop, work blocks, late gaming, sitting hours, the night features; nightly redo of the last 3 days; briefing screen aggregates; synthetic demo phone and desktop with the I10 plants | 055 |
| I9 | More > Screens: Today timeline (lanes, stress, sleep/activity shading, notification ticks, gaps, scrubbing), week heatmap, apps, notifications, sleep boundary, focus, experiments, coverage (with the phone-silent alert) | 056 |
| I6 | `scr_*` columns in the daily frame (14-day burn-in after any device joins); 25 dose hypotheses with screen use as exposure and as outcome; three B5 families; verified priors (Kushlev 2016, Fitz 2019) only for notifications vs mood | 057 |
| I7 | `stats/notification_stress.py`: event study on Garmin stress with controls, channel -> app -> category pooling, pre-trend check, within-day permutation null, 30-event minimum; app opens as association only; `COMP_SCREEN_EFFECTS` shadow | 058 |
| I8 | `screen/advice.py`: ladder mute -> batch -> quiet window -> uninstall (messaging at most batch), bedtime do-not-disturb from I6, noisy channels without stress evidence; B7 block experiments graded through new metrics; `COMP_SCREEN_ADVICE` shadow | 059 |
| I10 | Evaluation rows for the three screen plants, storage, runtime; `docs/evaluation.md` rerun | – |
| Docs + screenshots | README, design notes, these notes; `scripts/screenshots.py` (Playwright, 412 px and 1280 px, medication answered empty); every page regenerated from the 120-day demo with devices; index in `docs/screenshots/README.md` | – |

## Next, in order

Everything in the brief is built. What remains needs the owner, the real devices, or time:

1. **Push the branch** (owner).
2. **Register devices and install:** `healthtracker device add ...` for the phone, desktop, and
   IdeaPad; `scripts/build_apk.sh --new-keystore` once (then **back up the keystore**), then
   `scripts/build_apk.sh`; install via Obtainium; grant the four permissions; run
   `collectors/desktop/install.sh` on each computer; install the browser extension.
3. **Budgets to verify after a week of real use** (not measurable here): phone battery
   0.2-1% a day (`adb shell dumpsys batterystats --charged org.healthtracker.app`), uploads under
   20 MB a month (Android data usage). Server storage is measured: 0.14-0.19 MB a day on the demo.
4. **Switch on when the shadow log supports it:** `COMP_SCREEN_EFFECTS` (I7), then
   `COMP_SCREEN_ADVICE` (I8). Both gate on 42 days of history.
5. If the GNOME desktop stays GNOME for a while: install the Focused Window D-Bus extension.

## Judgment calls to raise with the owner

- **`COMP_BRIEFING` starts live**, as the brief asks: it only describes and adds no advice.
- **`ANALYSIS_BRIEFING.detailed` is 1 or 0**, not `detailed`/`brief`, because rule parameters are
  numeric. 0 keeps the previous two-call message. In shadow, sections are built from templates
  (no LLM calls) and stored with `shown = false`.
- **Four LLM calls instead of two:** about 5 s each with qwen3:14b here, so roughly 20 s a morning.
- **Near misses:** every unmet condition within `near_frac` (0.2) of its scale: 1 SD for z-scores,
  1 g/kg protein, 1 h caffeine, 60 min sleep, 10 points for intensity shares, the threshold for
  percentage thresholds, half the cap for ramp caps. Only visible rules; not a rule held back
  because it fired recently.
- **The briefing guard is stricter than the brief's list** (interpretation words, an extended
  advice list, confidence words kept exactly and not dropped): qwen3:14b otherwise wrote
  "indicating possible stress or fatigue" and softened "very likely" to "likely".
- **Readiness in the briefing** never names the medication-derived driver; the score itself still
  includes that flag's effect, as everywhere readiness is shown. Raise if it should be left out of
  the LLM payload on flagged days.
- **Settings name:** screen-time settings are `ANALYSIS_SCREENTIME.*` (idle_minutes,
  intended_bedtime_h, min_coverage, wake_seconds, phone_silent_hours, min_app_version,
  min_notification_events, permutations), not `ANALYSIS_SCREEN`, which already holds B6.
- **Intended bedtime** is a parameter (23:00 default), not learned. It is set on Screens > Sleep
  (in 15-minute steps, logged in the parameter history); the nightly job recounts the last 3 days.
- **Capacitor 8, not 9:** Capacitor 9's CLI needs Node 24; this machine has Node 22. Moving up
  later is a version bump in `web/package.json` plus `npx cap sync`.
- **The Android app talks to the API with the device's token**, the same token the collector
  uses. The API still accepts same-origin browser requests without one (tailnet only, as
  before); only the app's cross-origin requests must carry it.
- **Desktop exceptions are a separate watcher.** awatcher has no media or gamepad rule, so
  `media_watch.py` records media playing in the focused app (MPRIS status matched to the window
  class, or an idle inhibitor) and joystick events while a game window is focused, into its own
  ActivityWatch bucket. Music playing behind other work does not count.
- **Phone idle trimming uses touches:** Android's USER_INTERACTION events stand in for "touch-
  driven events"; starting playback also counts. Stored as `unlock_event` kind `interaction`.
- **Media on the phone** keeps a span active only when the playing app is the one in front
  (presence spans name the app).
- **Night features belong to the night that ended on the date** (lag 0 with that date's sleep);
  late gaming and daytime use pair with the next night (lag 1).
- **The all-devices day needs the phone covered;** the desktop may be off (an off computer is
  not missing data for the day as a whole). A device counts from the day it joined.
- **Burn-in applies to any device joining**, not only the phone, for the all-devices features.
- **Priors:** Kushlev 2016 and Fitz 2019 were checked and used only for notifications vs mood
  (both measured self-reported attention and well-being, not physiological stress). Garmin stress
  keeps Normal(0, 0.5 SD).
- **I7 minimum of 30 events** per app or channel, and the pre-trend check without a size gate
  (a size gate let a small "decrease" after messaging, really stress already falling, through).
- **Messaging in I7 and I8** is one category row: never an app or channel, never told to go
  silent, at most batching.
- **Experiments are two weeks for notification suggestions and four for the bedtime window**, in
  Mon-Thu / Fri-Sun blocks starting on a Monday. Compliance metrics read the phone's own data
  and are missing (not "not followed") on days the phone didn't report.
- **Notifications for medication** use only the approved template text already made for the day,
  under the neutral title "Check-in", private on the lock screen. No new medication wording.
- **The Today timeline is computed on demand** per minute from the raw events rather than stored
  as a per-minute table; the 15-minute and daily tables carry the aggregates.
- **Screenshots of the Notifications page** are taken with `COMP_SCREEN_EFFECTS` and
  `COMP_SCREEN_ADVICE` turned on in the demo database by `scripts/screenshots.py`, so the
  pictures show what the page looks like once live. The real database is never touched.

## Decisions already made by the owner

- Screen tracking approved as briefed (Tailscale on all devices; the IdeaPad runs Ubuntu).
- Native app via Capacitor; notifications by local polling, no outside push service.
- Detailed briefing preferred over "No flags today".
- Screen time counts only active use: no input for 5 minutes is idle, counted back from the last
  input, with media-playback and gamepad exceptions.
- This session: JDK and Android SDK installed in user space (`~/Android`) and the APK built here;
  paused for review after K, then "finish the rest"; the desktop collector written and tested but
  not installed on the owner's PC; the brief kept out of git.

## Testing on this machine

As in the analysis-upgrade notes (pgserver Postgres on 127.0.0.1:55432). Python 3.12 for
pgserver comes from `uv` installed into a scratch venv (`pip install uv`, then
`uv venv --python 3.12 pgvenv`), since the system Python is 3.14. Ollama with qwen3:14b runs
here, so the LLM path can be checked against a demo database.

- Android: `~/Android/jdk` (Temurin 21), `~/Android/sdk` (platform 36, build-tools 36, emulator,
  an Android 16 x86_64 image). `cd web/android && JAVA_HOME=~/Android/jdk ./gradlew assembleDebug`;
  the AVD `httest` boots headless with `~/Android/sdk/emulator/emulator -avd httest -no-window`.
- Desktop collector: `HT_NO_SYSTEMD=1 HOME=<scratch> collectors/desktop/install.sh` installs into a
  throwaway home without touching user services; run `aw-server-rust --port 5666 --dbpath <file>`
  and `aw_push.py --aw http://127.0.0.1:5666 --config ... --state ...` against a local API.
- Screenshots: `scripts/screenshots.py` (Playwright for Python, a dev dependency).
