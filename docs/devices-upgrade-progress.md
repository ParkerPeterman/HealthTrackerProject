# Devices upgrade: progress and where to pick up

Working notes for the devices upgrade brief (`docs/devices-upgrade-brief.md`, kept out of git
because it names personal devices): **I** screen and device usage, **J** the native Android app,
**K** the detailed daily briefing. Branch **`devices-upgrade`** off `analysis-upgrade`, one commit
per work item, nothing pushed. Every convention in `docs/analysis-upgrade-progress.md` applies.

## Done (committed, tested)

| Item | What it added | Migration |
|---|---|---|
| K1-K3 | `recommend/observations.py`: descriptive observations every day (recovery, near misses, training, nutrition, outlook, learning), each with an id, section, display-unit numbers, and its own sentence; `Margin` on threshold rules (`rules/base.py`), stored in `daily_flag.details.margins`; `llm/briefing.py`: one call per section (recovery, training, nutrition, outlook), `{"sentences": [{"text", "refs"}]}`; `guard.check_section`; a failing section falls back to its template alone; `analytics.briefing_section`; `/api/today` `recommendation.briefing`; Today shows sections, each sentence opens to the numbers behind it; `COMP_BRIEFING` live; weekly shadow-log line `briefing` (template fallbacks) | 051 |

## Next, in order

1. **Owner review of K** (paused here on purpose).
2. I1, I2: device and screen schema, the ingest endpoint, `healthtracker device add`; Garmin intraday series.
3. I3: desktop/laptop collector (written and tested here; the owner runs the installer).
4. J1-J7 with I4: the Capacitor app and the phone collector (JDK + Android SDK installed in user space).
5. I5, I9; then I6-I8 (shadow); I10; docs; screenshots.

## Judgment calls to raise with the owner

- **`COMP_BRIEFING` starts live**, as the brief asks: it only describes and adds no advice. Every
  number comes from code, and the template fallback is descriptive too.
- **`ANALYSIS_BRIEFING.detailed` is 1 or 0**, not the words `detailed` / `brief`, because rule
  parameters are numeric. 0 keeps the previous two-call message (summary plus actions) unchanged.
  With the switch in shadow, sections are still built from templates (no LLM calls) and stored
  with `shown = false`.
- **Four calls instead of two.** About 5 s each with qwen3:14b here, so roughly 20 s a morning.
- **Near misses.** A visible rule that didn't fire is a near miss when every unmet condition is
  within `near_frac` (0.2) of its scale: 1 SD for z-scores (so within 0.2 SD), 1 g/kg for
  protein, 1 h for the caffeine cutoff, 60 min for sleep, 10 points for the intensity shares,
  the threshold itself for percentage thresholds (within 2 points of 10%), and half the cap for
  weekly ramp caps (within 10%). Shadow rules never show near misses; a rule held back because it
  fired recently is not a near miss. Rules without a numeric threshold (injuries, plateaus,
  experiments) have no margin.
- **The guard is stricter than the brief's list.** On demo days qwen3:14b added interpretation
  ("indicating possible stress or fatigue", "which may affect your recovery") and softened "very
  likely" to "likely". So a sentence may not interpret (indicate, suggest, may, could, because,
  good, ...) unless the word is in what it cites; advice words include keep, maintain, focus on,
  ensure; a cited finding's confidence word must appear, exactly. With those, the same days pass
  on the first or second try, and the one that didn't fell back alone.
- **Sections.** Outlook carries both G2 arrival ranges (only forecasts that are live and beat
  naive) and C5 learning records (fixed confidence words). Near misses and actions go to the
  section of their rule's domain (recovery and sleep rules to Recovery, training/injury/experiment
  to Training, nutrition/body to Nutrition).
- **Readiness in the briefing** appears only once `COMP_READINESS_V1` (or V2) is live. Its
  medication-derived driver ("lower-readiness day") is never named; the score itself still
  includes that flag's effect, as it does wherever readiness is shown. Raise if the score should
  be left out of the LLM payload on flagged days.
- **Backfilled days** are phrased before the backfill's readiness step, so historical briefings
  never mention readiness. The nightly job builds readiness before phrasing, so today's does.

## Decisions already made by the owner

- Screen tracking approved as briefed (Tailscale on all devices; the IdeaPad runs Ubuntu).
- Native app via Capacitor; notifications by local polling, no outside push service.
- Detailed briefing preferred over "No flags today".
- Screen time counts only active use: no input for 5 minutes is idle, counted back from the last
  input, with media-playback and gamepad exceptions.
- This session: install the JDK and Android SDK in user space and build the APK here; pause for
  review after K; write and test the desktop collector without installing it on the owner's PC;
  keep the brief out of git.

## Testing on this machine

As in the analysis-upgrade notes (pgserver Postgres on 127.0.0.1:55432). Python 3.12 for
pgserver now comes from `uv` installed into a scratch venv (`pip install uv`, then
`uv venv --python 3.12 pgvenv`), since the system Python is 3.14. Ollama with qwen3:14b runs on
this machine, so the LLM path can be checked against a demo database.
