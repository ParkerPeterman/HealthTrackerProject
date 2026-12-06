// Thin fetch wrapper. The API speaks metric; the UI converts for display.
import { isNative, nativeConfig } from "./native";
import { enqueue, flush, queueable, recall, remember, setStatus, withClientId } from "./offline";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

// `npm run demo` (vite --mode demo) answers from an in-memory synthetic athlete
// instead of the API. Production builds drop this branch.
const DEMO = import.meta.env.MODE === "demo";

// J1/J3: in the Android app the API is the homelab over the tailnet, called with this
// device's token and the app's version; in a browser it is the same origin, as before.
async function send(method: string, path: string, body?: unknown): Promise<Response> {
  const cfg = await nativeConfig();
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (isNative) {
    if (!cfg.apiUrl || !cfg.token) {
      setStatus({ needsToken: true });
      throw new ApiError(401, "Connect this phone first: More > Settings > This device");
    }
    headers.Authorization = `Bearer ${cfg.token}`;
    headers["X-App-Version"] = String(cfg.versionCode);
  }
  return fetch(`${cfg.apiUrl ?? ""}/api${path}`, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
  });
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (DEMO) return (await import("./demo/mock")).mockRequest<T>(method, path, body);
  body = withClientId(method, path, body);
  let res: Response;
  try {
    res = await send(method, path, body);
  } catch (err) {
    if (err instanceof ApiError) throw err;
    // J2: no tailnet. Reads fall back to the last copy; some writes wait in the outbox.
    if (method === "GET") {
      const hit = recall(path);
      setStatus({ offline: true, lastSynced: hit?.at ?? null });
      if (hit) return hit.data as T;
      throw new ApiError(0, "Offline, and nothing saved for this screen yet");
    }
    if (queueable(method, path)) {
      enqueue(method, path, body);
      return { id: -1, queued: true } as T;
    }
    setStatus({ offline: true });
    throw new ApiError(0, "Offline: this change needs the tailnet. Try again when you're connected");
  }
  if (res.status === 426) setStatus({ updateRequired: true });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") msg = data.detail;
      else if (Array.isArray(data.detail)) msg = data.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg);
  }
  const data = (await res.json()) as T;
  if (method === "GET") remember(path, data);
  else setStatus({ offline: false });
  void flush(send);
  return data;
}

/** Replay anything queued offline (on reconnect and when the app comes back to the front). */
export function replayOutbox() {
  if (!DEMO) void flush(send);
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {}),
  put: <T>(path: string, body?: unknown) => request<T>("PUT", path, body ?? {}),
  del: <T>(path: string) => request<T>("DELETE", path),
};

// ------------------------------------------------------------------ types
export type Meal = "breakfast" | "lunch" | "dinner" | "snack" | "pre_workout" | "post_workout";

export interface Profile {
  birth_date: string | null;
  sex: "male" | "female" | "other" | null;
  height_cm: number | null;
  timezone: string;
  ref_hr_bpm: number | null;
  display_units: "imperial" | "metric";
  training_prefs: {
    generate_plan: boolean;
    main_days: string[];      // reliable days the plan is built on (F3)
    day_minutes: number;      // minutes available on each main day
    bonus_days: boolean;      // optional short sessions on the other days (travel days)
    bonus_minutes: number;
  };
  notes: string | null;
}

export interface Food {
  id: number;
  name: string;
  brand: string | null;
  barcode: string | null;
  serving_desc: string | null;
  serving_g: number | null;
  kcal: number | null;
  protein_g: number | null;
  carbs_g: number | null;
  fat_g: number | null;
  fiber_g: number | null;
  sugar_g: number | null;
  sodium_mg: number | null;
  caffeine_mg: number | null;
  alcohol_g: number | null;
  micros: Record<string, number> | null;
  origin?: string;
  verified?: boolean;
  last_servings?: number;
  last_meal?: Meal;
  found_in?: "catalog" | "open_food_facts";
}

export interface FoodEntry {
  id: number;
  logged_ts: string;
  date: string;
  meal: Meal | null;
  name: string;
  brand: string | null;
  serving_desc: string | null;
  servings: number;
  catalog_id: number;
  kcal: number | null;
  protein_g: number | null;
  carbs_g: number | null;
  fat_g: number | null;
  fiber_g: number | null;
  caffeine_mg: number | null;
  alcohol_g: number | null;
}

export interface WaterDay {
  date: string;
  total_ml: number;
  target_ml: number;
  target_basis: "weight" | "default";
  entries: { id: number; ts: string; ml: number }[];
}

export interface FoodDay {
  date: string;
  complete: boolean;
  entries: FoodEntry[];
  totals: Record<string, number>;
  targets: { nutrient: string; min: number | null; max: number | null; evaluation: string }[];
}

export interface SavedMeal {
  id: number;
  name: string;
  kcal: number;
  protein_g: number;
  items: { catalog_id: number; servings: number; name: string }[];
}

export interface LiftSet {
  id: number;
  workout_id: number;
  exercise_id: number;
  exercise: string;
  set_no: number;
  reps: number;
  weight_kg: number;
  rir: number | null;
  is_warmup: boolean;
}

export interface Workout {
  id: number;
  source: "garmin" | "manual";
  sport: string;
  is_game: boolean;
  start_ts: string;
  date?: string;
  duration_s: number;
  distance_m: number | null;
  avg_hr: number | null;
  max_hr: number | null;
  rpe: number | null;
  rpe_source: string | null;
  feel: number | null;
  session_load: number | null;
  notes: string | null;
  plyo_contacts?: number | null;
  sprint_m?: number | null;
  n_sets?: number;
  merged_from?: number[] | null;
  sets?: LiftSet[];
  splits?: { split_no: number; distance_m: number; duration_s: number; avg_hr: number | null }[];
  features?: SessionFeatures | null;
}

/** A5: what the analysis made of one session. */
export interface SessionFeatures {
  session_type: "easy" | "long" | "tempo" | "intervals" | "vo2" | "speed_jump" | "game" | "lift" | "other";
  type_source: string;
  hr_source: "samples" | "summary" | "none";
  low_min: number | null;
  mid_min: number | null;
  high_min: number | null;
  tid_method: "hr" | "session_rpe" | null;
  pace_at_ref_hr_s_km: number | null;
  gap_s_km: number | null;
  decoupling_pct: number | null;
  hr_drift_pct: number | null;
  plyo_contacts: number | null;
  sprint_m: number | null;
  trimp?: number | null;
  srpe?: number | null;
  internal_load?: number | null;
  load_method?: "trimp" | "srpe_calibrated" | null;
  temp_c?: number | null;         // A7 weather at the session's midpoint
  dew_point_c?: number | null;
  wind_kmh?: number | null;
  precip_mm?: number | null;
  weather_source?: "archive" | "forecast" | null;
}

export interface Exercise {
  id: number;
  name: string;
  movement_pattern: string;
  is_main_lift: boolean;
  muscles: { muscle_group: string; role: "primary" | "secondary"; set_credit: number }[];
  last_used: string | null;
}

export interface Planned {
  id: number;
  date: string;
  sport: string;
  session_type: "game" | "hard" | "moderate" | "easy" | "strength" | "rest";
  planned_duration_min: number | null;
  planned_rpe: number | null;
  focus_muscles: string[] | null;
  status: "planned" | "done" | "skipped" | "modified";
  origin: "manual" | "generated";
  notes: string | null;
  session_code?: string | null;   // F2 library entry
  addons?: string[] | null;
  addon_names?: string[] | null;
  optional?: boolean;             // F3: a Friday-Sunday bonus slot
  key?: boolean;                  // F3: one of the week's priority sessions
  reason?: PlanReason | null;
}

/** F3: why the planner chose this session, this day, and this size. */
export interface PlanReason {
  slot: string;
  phase: Phase;
  key: boolean;
  why: string;
  day: string;            // "as planned" or "moved from Wednesday: the day after a game"
  changes: string[];      // fallbacks and ramp-cap trims
  swaps: string[];        // exercise swaps for the day
  progression?: string;
  copenhagen?: string;
}

export interface Checkin {
  date: string;
  pain_rest: number | null;
  pain_activity: number | null;
  function_score: number | null;
  swelling: boolean | null;
  note: string | null;
}

export interface Restriction {
  id: number;
  target_type: "exercise" | "muscle_group" | "movement_pattern" | "activity";
  exercise_id: number | null;
  exercise_name?: string | null;
  muscle_group: string | null;
  movement_pattern: string | null;
  activity: string | null;
  max_rpe: number | null;
  start_date: string;
  end_date: string | null;
  origin: string;
}

export interface Injury {
  id: number;
  body_part: string;
  side: string | null;
  injury_type: string;
  onset_date: string;
  mechanism: string | null;
  status: "active" | "recovering" | "resolved";
  resolved_date: string | null;
  seen_professional: boolean;
  notes: string | null;
  checkins: Checkin[];
  restrictions: Restriction[];
  checked_in_today: boolean;
}

export interface Action {
  id: number;
  rule_id: string;
  domain: string;
  action_text: string;
  metric: string;
  evaluate_on: string;
  followed: boolean | null;
  actual_value: number | null;
  outcome_delta: number | null;
}

export interface Flag {
  rule_id: string;
  domain: string;
  severity: 1 | 2 | 3;
  description: string;
}

export interface Recommendation {
  id: number;
  date: string;
  kind: "daily" | "weekly";
  rendered_text: string | null;
  rating: number | null;
  output_check: "passed" | "failed_fallback_used" | null;
  llm_model: string | null;
  actions: Action[];
  flags: Flag[];
  briefing?: BriefingSection[];
}

/** K3: one briefing section; each sentence carries the observations and actions it cites. */
export interface BriefingSection {
  section: "recovery" | "training" | "nutrition" | "outlook";
  title: string;
  source: "llm" | "template" | "template_fallback";
  sentences: { text: string; basis: BriefingBasis[] }[];
}

export interface BriefingBasis {
  id: string;
  kind: "observation" | "action";
  text: string;
  values: Record<string, unknown>;
}

export interface Today {
  date: string;
  recommendation: Recommendation | null;
  status: {
    recovery?: Record<string, number | string>;
    training?: Record<string, number | string>;
    nutrition_yesterday?: Record<string, number | string>;
  } | null;
  week_plan: { id: number; date: string; rendered_text: string } | null;
  journal: Journal | null;
  weight: { weight_kg: number; ts: string } | null;
  food: { kcal: number | null; protein_g: number | null; n: number; complete: boolean; yesterday_complete: boolean };
  planned: Planned[];
  injuries: { id: number; body_part: string; side: string | null; status: string; checked_in: boolean }[];
  pending_proposals: number;
  goals?: GoalSummary[];
  last_run: { job: string; started_at: string; ok: boolean; failed_steps: string | null } | null;
}

export interface Journal {
  date: string;
  mood: number | null;
  energy: number | null;
  soreness: number | null;
  stress: number | null;
  motivation: number | null;     // history only; sleep_quality replaced it (E2)
  sleep_quality?: number | null;
  note: string | null;
}

export interface Target {
  id: number;
  nutrient: string;
  basis: "per_day" | "per_kg_bodyweight";
  evaluation: "daily" | "weekly_avg";
  min_value: number | null;
  max_value: number | null;
  source_ref: string | null;
  active: boolean;
}

export interface Rule {
  rule_id: string;
  domain: string;
  description: string;
  evidence_level: string;
  status: "shadow" | "active" | "retired";
  min_history_days: number;
  n_actions: number | null;
  followed_rate: number | null;
  avg_outcome_when_followed: number | null;
  avg_outcome_when_not: number | null;
  parameters: { name: string; value: number; default_value: number; min_allowed: number | null; max_allowed: number | null }[];
  /** Section 14: when the brief switches this shadow part on, against my season (null = not scheduled). */
  schedule?: { planned_on: string | null; note: string; due: boolean; evidence: string | null; gate_met: boolean } | null;
}

export interface TargetProposal {
  id: number;
  goal_id: number | null;
  goal_description: string | null;
  nutrient: "kcal" | "protein_g";
  basis: "per_day" | "per_kg_bodyweight";
  old_min: number | null;
  old_max: number | null;
  new_min: number | null;
  new_max: number | null;
  reason: string;
  changed_at: string;
}

export interface Proposals {
  targets?: TargetProposal[];
  parameters: { id: number; rule_id: string; name: string; old_value: number; new_value: number; reason: string; description: string; changed_at: string }[];
  statuses: { id: number; rule_id: string; old_status: string; new_status: string; reason: string; description: string; changed_at: string }[];
  history: { kind: string; rule_id: string; name: string | null; old: string; new: string; approved: boolean; proposed_by: string; reason: string; changed_at: string }[];
}

export interface Hypothesis {
  id: number;
  exposure: string;
  outcome: string;
  lag_days: number;
  status: string;
  insight_status: "supported" | "weak" | "insufficient_data" | null;
  summary: string | null;
  n_exposed: number | null;
  n_unexposed: number | null;
  can_experiment: boolean;
  // C5 structured record
  claim?: string | null;
  confidence?: "too early to tell" | "possibly" | "likely" | "very likely" | null;
  probability?: number | null;
  what_would_change?: string | null;
  shown?: boolean | null;
}

export interface Experiment {
  id: number;
  hypothesis_id: number;
  exposure: string;
  outcome: string;
  design: string;
  start_date: string;
  end_date: string;
  status: "planned" | "running" | "done" | "abandoned";
  assignment: Record<string, "treatment" | "control" | "A" | "B">;  // A/B: block designs (B7)
  protocol: { action_text: string } | null;
  result_summary: string | null;
}

// ------------------------------------------------------------------ goals
export type GoalType = "body_weight" | "performance" | "health" | "habit";
export type GoalStatus = "achieved" | "ahead" | "on_track" | "behind" | "in_progress" | "no_data" | "not_tracked";

/** G2: when the forecast level reaches the target: most likely, and the 80% range (null: not within a year). */
export interface GoalEta {
  likely: string | null;
  earliest: string | null;
  latest: string | null;
  computed_on: string;
  backtest_n: number;
}

export interface GoalProgress {
  status: GoalStatus;
  metric?: string;
  current: number | null;
  start?: number | null;
  target?: number | null;
  pct: number | null;
  expected?: number | null;
  rate_per_week?: number | null;      // weight: actual trend, kg/week
  projected_date?: string | null;
  eta?: GoalEta;                      // G2: arrival dates from a forecast that beats naive (once live)
  days?: { date: string; value: number | null; hit: boolean | null }[];
  hits?: number;
  needed?: number;
}

export interface Goal {
  id: number;
  goal_type: GoalType;
  description: string;
  metric: string | null;
  direction: "decrease" | "increase" | "maintain" | null;
  target_value: number | null;
  unit: string | null;
  target_date: string | null;
  rate_per_week: number | null;       // kg/week, negative = losing
  days_per_week: number | null;
  exercise_id: number | null;
  start_value: number | null;
  start_date: string;
  achieved_date: string | null;
  active: boolean;
  progress: GoalProgress;
}

export interface GoalSummary {
  id: number;
  goal_type: GoalType;
  description: string;
  metric: string | null;
  status: GoalStatus;
  pct: number | null;
}

export interface GoalMetrics {
  metrics: { key: string; label: string; unit: string; better: "higher" | "lower"; kind: "level" | "daily";
    goal_types: GoalType[]; current: number | null }[];
  lifts: { id: number; name: string; best_e1rm_kg: number | null }[];
}

export interface GoalPlan {
  current_weight_kg: number | null;
  expenditure: { kcal: number; source: "data" | "formula"; intake_kcal: number | null; trend_kg_per_week: number | null;
    logged_days: number; weight_days: number; window_days: number; activity_factor: number | null } | null;
  plan: { kcal_min: number; kcal_max: number; kcal_mid: number; requested_rate: number; rate_kg_per_week: number;
    expected_rate: number; capped: boolean; floor_applied: boolean; protein_g_per_kg: number;
    max_loss_kg_per_week: number; max_gain_kg_per_week: number } | null;
  projected_date: string | null;
  missing?: string;
}

// ------------------------------------------------------------------ performance tests (A8)
export type TestKey = "max_hr" | "time_trial_5k" | "sprint_10m" | "sprint_30m" | "cmj" | "broad_jump";

export interface PerfTest {
  id: number;
  date: string;
  test: TestKey;
  value: number;
  unit: "bpm" | "s" | "cm";
  trials: number[] | null;
  chest_strap: boolean;
  method: string | null;
  conditions: string | null;
  workout_id: number | null;
  notes: string | null;
}

export interface TestProtocol {
  key: TestKey | "vo2max_garmin";
  label: string;
  unit: string;
  better: "higher" | "lower" | null;
  every_days: number | null;
  how: string;
  best_of: number;
  min?: number;
  max?: number;
  automatic?: boolean;
}

export interface TestsData {
  tests: PerfTest[];
  summary: Record<TestKey, { last: PerfTest | null; best: number | null; count: number; due: string | null; overdue: boolean }>;
  protocols: TestProtocol[];
  when: string;
}

// ------------------------------------------------------------------ heart-rate zones (D3)
export type ZoneSource = "self_report" | "field_test" | "observed" | "manual";

export interface ZonesData {
  current: {
    version: number;
    max_hr: number;
    source: ZoneSource;
    confirmed: boolean;
    valid_from: string;
    resting_hr: number | null;
    five: { zone: number; pct_max: [number, number]; bpm: [number, number]; hrr_bpm: [number, number] | null }[];
    three: { zone: number; label: string; bpm: [number | null, number | null] }[];
    vo2_target_bpm: [number, number];
  } | null;
  history: { version: number; max_hr: number; source: ZoneSource; confirmed: boolean; valid_from: string; note: string | null }[];
}

// ------------------------------------------------------------------ one-tap tags (A4)
export type TagCode = "sick" | "travel" | "alcohol" | "high_stress" | "dizzy" | "dizzy_training" | "hamstring_tight" | "groin_tweak"
  | "shoulder_sore";
export interface DayTags {
  date: string;
  tags: TagCode[];
  available: TagCode[];
}

// ------------------------------------------------------------------ intensity distribution (D4)
export interface IntensityWeek {
  week_start: string;
  low_min: number;
  mid_min: number;
  high_min: number;
  easy_pct: number | null;
  pattern: "pyramidal" | "polarized" | "threshold" | "moderate_heavy" | "too_little";
  n_sessions: number;
}

// ------------------------------------------------------------------ season (F1)
export type Phase = "base" | "deload" | "vo2_build" | "preseason" | "in_season" | "transition";
export interface SeasonData {
  season: { id: number; first_game: string; season_end: string | null; base_start: string };
  phases: { phase: Phase; start_date: string; end_date: string | null; source: "default" | "manual"; focus: string }[];
  current: Phase;
  current_focus: string;
  weeks_to_first_game: number;
}
export const PHASE_LABEL: Record<Phase, string> = {
  base: "Base", deload: "Deload", vo2_build: "VO₂ build", preseason: "Pre-season", in_season: "In season", transition: "Transition",
};

// ------------------------------------------------------------------ session library (F2)
/** Section 13: one week's old-vs-new comparison for one component. */
export interface ShadowLogRow {
  week_start: string;
  component: string;
  n_compared: number;
  n_disagree: number;
  examples: Record<string, unknown>[];
  summary: string;
}

/** F5: next weight and reps for a lift, from the RIR of its last session. */
export interface LiftSuggestion {
  exercise: string;
  last_date: string;
  last_kg: number;
  last_reps: number;
  last_rir: number | null;
  rir_assumed: boolean;     // RIR not logged: counted as 2
  step_pct: number;
  next_kg: number;
  next_reps: number;
  fewer_sets: number;       // 1 in a deload week
  why: string;
}
export interface LibraryExercise { exercise: string; sets: number; reps: string; note?: string; suggestion?: LiftSuggestion | null }
export interface LibrarySession {
  code: string;
  name: string;
  category: "endurance" | "speed_jump" | "ultimate" | "strength" | "prehab" | "mobility";
  purpose: string;
  sport: string;
  plan_type: "easy" | "moderate" | "hard" | "strength";
  hard: boolean;
  addon: boolean;
  target: string;
  rpe: number;
  duration_min_lo: number;
  duration_min_hi: number;
  structure: string;
  equipment: string[];
  travel_ok: boolean;
  phases: Phase[] | null;
  progression_group: string | null;
  level: number | null;
  source_ref: string | null;
  exercises: LibraryExercise[];
  changes: string[];          // swaps applied today (sore shoulders, restrictions)
  fits: boolean;
  reasons: string[];          // why it doesn't fit today
  hr_target: { bpm: [number, number]; pct_max: [number, number]; max_hr: number; provisional: boolean } | null;
  expected_load: { minutes: number; internal: number; plyo_contacts: number; sprint_m: number; shoulder_min: number };
}
export interface LibraryState {
  date: string;
  phase: Phase;
  hrv_status: "below" | "within" | "above" | null;
  restrictions: string[];
  shoulder_flagged: boolean;
  copenhagen_level: number;
  copenhagen_reason: string;
  deload_week: boolean;     // F5: the holiday deload or a scheduled deload week
}
export interface LibraryData { state: LibraryState; sessions: LibrarySession[] }
export interface ShoulderState {
  flagged: boolean;
  source: "injury" | "tag" | "checkin" | null;
  since?: string;
  pain_today: number | null;
  checkin_needed: boolean;
}

// ------------------------------------------------------------------ medication (H1, H4; sensitive)
export type MedStatus = "taken" | "missed" | "unknown";
export interface MedicationCard {
  id: number;
  name: string;
  dose_mg: number | null;
  today: { status: MedStatus; taken_at: string | null } | null;
  yesterday: { status: MedStatus } | null;
  ask_yesterday: boolean;
  usual_hour: number | null;
  badge: boolean;              // past the usual time plus the reminder delay, not taken yet
  week: string;                // approved template 1, filled by code
  messages: { template: string; text: string }[];
}
export interface MedicationToday { date: string; medications: MedicationCard[] }
export interface Medication {
  id: number;
  name: string;
  dose_mg: number | null;
  start_date: string;
  active: boolean;
  usual_time: string | null;
  reminder_delay_min: number;
  changes: { id: number; date: string; old_dose_mg: number | null; new_dose_mg: number | null; note: string | null }[];
}

// ------------------------------------------------------------------ aerobic fitness (D3)
export interface FitnessPoint {
  date: string;
  observed: number | null;
  adjusted: number | null;
  level: number | null;
  level_lo80: number | null;
  level_hi80: number | null;
  n_obs: number;
}
export interface FitnessMetric {
  latest: (FitnessPoint & { slope_week: number | null; slope_lo80: number | null; slope_hi80: number | null; model: string }) | null;
  learning: boolean;
  adjusted_for: string[];
  series: FitnessPoint[];
}
export interface FitnessData {
  min_runs: number;
  aerobic_pace: FitnessMetric;
  vo2max: FitnessMetric;
  decoupling: { threshold_pct: number; recent: { date: string; decoupling_pct: number }[]; share_good: number | null };
}
