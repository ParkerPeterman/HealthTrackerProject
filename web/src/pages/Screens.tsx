// I9: Screens. Where the day's attention went across devices, the week at a glance, apps and
// notifications, the sleep boundary, focus, experiments, and whether every device is reporting.
// Messaging apps only ever appear as their category. Mobile layout first.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useRef, useState, type PointerEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { Chips, Empty, Icon, useRun } from "../components/ui";
import { addDays, isoDate } from "../dates";

// ------------------------------------------------------------------ types
interface Block { s: number; e: number; category: string; app: string }
interface Note { t: number; category: string; app: string | null; tapped: boolean; woke: boolean }
interface Lane { device_id: number; name: string; kind: string; blocks: Block[]; unattended: number[][]; gaps: number[][];
  notifications: Note[] }
interface DayData { date: string; start: number; end: number; lanes: Lane[]; stress: [number, number][];
  sleep: [number, number][]; activities: [number, number, string][];
  totals: Record<string, { complete: boolean; active_min: number | null; unattended_min: number | null;
    pickups: number | null; notifications: number | null }> }
interface WeekData { start: string; end: string; device_id: number; days: Record<string, { min: number; top: string | null }[]>;
  complete: Record<string, boolean>; devices: { id: number; name: string; kind: string }[] }
interface AppRow { key: string; label: string; category: string; min_per_day: number; spark: number[];
  peak_hour: number | null; min_per_launch: number | null }
interface AppsData { days: number; categories: { category: string; min_per_day: number; spark: number[] }[]; apps: AppRow[] }
interface Effect { status: string; estimate: number | null; lo80: number | null; hi80: number | null; n_events: number;
  confidence: string | null; text: string | null }
interface Channel { package: string; channel_id: string | null; category: string; label: string; n: number;
  per_day: number; tap_rate: number | null; wakes_per_day: number; effect: Effect | null }
interface Night { date: string; pre_sleep_60_min: number | null; after_bedtime_min: number | null; night_pickups: number | null;
  first_pickup_after_wake_min: number | null; first_hour_phone_min: number | null; sleep_score: number | null }
interface FocusDay { date: string; work_blocks: [number, number][] | null; longest_work_block_min: number | null;
  app_switches_per_hour: number | null; phone_while_desktop_min: number | null; readiness: number | null }
interface Device { id: number; name: string; kind: string; last_seen: string | null; app_version: string | null;
  heartbeat: { at_utc: string; queue_events: number | null; oldest_unsent_h: number | null; battery_pct: number | null } | null;
  days: { date: string; covered_min: number; complete: boolean }[];
  gaps: { start_utc: string; end_utc: string; reason: string }[] }
interface Candidate { id: string; kind: string; package: string; channel_id: string | null; label: string; step: string;
  text: string; evidence: string; experiment_id: number | null }
interface ScreenExperiment { id: number; name: string; status: string; start_date: string; end_date: string;
  summary: string | null; result: { text?: string } | null }

// ------------------------------------------------------------------ shared
export const CAT_COLOR: Record<string, string> = {
  work: "#6ea8ff", email: "#9db8ff", messaging_people: "#14f0a0", social: "#ff6fae", video: "#ff5a6e",
  games: "#b98cff", browser: "#a3a8b3", music: "#ffb21f", news: "#f2d36b", shopping: "#ff9466",
  health: "#5ee0e0", navigation: "#7ad97a", reading: "#d1bc8a", system: "#5c5f66", other: "#7c7c86",
};
const CAT_LABEL: Record<string, string> = { messaging_people: "Messaging" };
const catLabel = (c: string) => CAT_LABEL[c] ?? c.charAt(0).toUpperCase() + c.slice(1);
const hm = (min: number | null | undefined) =>
  min == null ? "–" : min >= 60 ? `${Math.floor(min / 60)}h${String(Math.round(min % 60)).padStart(2, "0")}` : `${Math.round(min)}m`;
const clock = (ms: number) => new Date(ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

function Legend({ cats }: { cats: string[] }) {
  return (
    <div className="legend">
      {cats.map((c) => <span key={c}><i style={{ background: CAT_COLOR[c] ?? CAT_COLOR.other }} />{catLabel(c)}</span>)}
    </div>
  );
}

function Spark({ values, color }: { values: number[]; color: string }) {
  const W = 84, H = 24, max = Math.max(1, ...values);
  const pts = values.map((v, i) => `${(i / Math.max(1, values.length - 1)) * W},${H - (v / max) * (H - 2) - 1}`).join(" ");
  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
      <polyline points={pts} fill="none" stroke={color} strokeWidth="1.5" strokeLinejoin="round" />
    </svg>
  );
}

const TABS = ["Today", "Week", "Apps", "Notifications", "Sleep", "Focus", "Experiments", "Coverage"] as const;
type Tab = typeof TABS[number];

export default function Screens() {
  const navigate = useNavigate();
  const [tab, setTab] = useState<Tab>(() => {
    try { return (sessionStorage.getItem("screensTab") as Tab) || "Today"; } catch { return "Today"; }
  });
  const pick = (t: Tab) => { setTab(t); try { sessionStorage.setItem("screensTab", t); } catch { /* ok */ } };
  return (
    <div className="stack">
      <header className="topbar">
        <button className="btn ghost icon-btn" onClick={() => navigate(-1)} aria-label="Back"><Icon name="back" /></button>
        <h1>Screens</h1>
        <span style={{ width: 40 }} />
      </header>
      <div className="tabs-scroll">
        <Chips options={TABS} value={tab} onChange={pick} />
      </div>
      {tab === "Today" && <TodayView />}
      {tab === "Week" && <WeekView />}
      {tab === "Apps" && <AppsView />}
      {tab === "Notifications" && <NotificationsView />}
      {tab === "Sleep" && <SleepView />}
      {tab === "Focus" && <FocusView />}
      {tab === "Experiments" && <ExperimentsView />}
      {tab === "Coverage" && <CoverageView />}
      <p className="tiny muted">
        Active time only: a screen on with no input for 5 minutes is idle, unless a video is playing or a controller is in use.
        Messaging apps are counted, never named; notification text is never collected.
      </p>
    </div>
  );
}

// ------------------------------------------------------------------ Today timeline
function TodayView() {
  const [day, setDay] = useState(isoDate());
  const { data } = useQuery({ queryKey: ["screens-day", day], queryFn: () => api.get<DayData>(`/screens/day?day=${day}`) });
  const all = data?.totals["0"];
  const cats = useMemo(() => [...new Set(data?.lanes.flatMap((l) => l.blocks.map((b) => b.category)) ?? [])], [data]);
  return (
    <>
      <div className="spread">
        <button className="btn ghost icon-btn" aria-label="Previous day" onClick={() => setDay(addDays(day, -1))}><Icon name="back" /></button>
        <span className="small" style={{ fontWeight: 550 }}>
          {new Date(`${day}T12:00`).toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" })}
        </span>
        <button className="btn ghost icon-btn" aria-label="Next day" disabled={day >= isoDate()} onClick={() => setDay(addDays(day, 1))}>
          <Icon name="chevron" />
        </button>
      </div>
      <div className="tiles">
        <div className="tile"><div className="tiny muted">Screen time</div><div className="display-num">{hm(all?.active_min)}</div></div>
        <div className="tile"><div className="tiny muted">On, unattended</div><div className="display-num">{hm(all?.unattended_min)}</div></div>
        <div className="tile"><div className="tiny muted">Pickups</div><div className="display-num">{all?.pickups ?? "–"}</div></div>
        <div className="tile"><div className="tiny muted">Notifications</div><div className="display-num">{all?.notifications ?? "–"}</div></div>
      </div>
      {!data ? <div className="empty">Loading…</div> : data.lanes.length === 0 ? (
        <Empty>No devices yet. Add one with <code>healthtracker device add</code>, then connect the app or the desktop collector.</Empty>
      ) : (
        <section className="card stack">
          <Timeline data={data} />
          <Legend cats={cats} />
        </section>
      )}
    </>
  );
}

function Timeline({ data }: { data: DayData }) {
  const W = 360, LANE = 34, TOP = 46, H = TOP + data.lanes.length * (LANE + 18) + 22;
  const x = (t: number) => ((t - data.start) / (data.end - data.start)) * W;
  const [cursor, setCursor] = useState<number | null>(null);
  const ref = useRef<SVGSVGElement>(null);
  const move = (e: PointerEvent<SVGSVGElement>) => {
    const r = ref.current!.getBoundingClientRect();
    const fx = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    setCursor(data.start + fx * (data.end - data.start));
  };
  const stressMax = 100;
  const stressPath = data.stress.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${(TOP - 8 - (v / stressMax) * 34).toFixed(1)}`).join("");
  const at = cursor == null ? null : data.lanes.map((l) => {
    const b = l.blocks.find((bk) => bk.s <= cursor && cursor < bk.e);
    const un = l.unattended.some(([a, z]) => a <= cursor && cursor < z);
    const off = l.gaps.some(([a, z]) => a <= cursor && cursor < z);
    return `${l.name}: ${b ? `${b.app} (${catLabel(b.category)})` : un ? "on, unattended" : off ? "no data" : "–"}`;
  });
  const s = cursor == null ? null : data.stress.reduce<[number, number] | null>((best, p) =>
    (!best || Math.abs(p[0] - cursor) < Math.abs(best[0] - cursor) ? p : best), null);
  return (
    <div>
      <svg ref={ref} className="chart timeline" viewBox={`0 0 ${W} ${H}`} role="img"
           aria-label="Today's screen time by device, with stress, sleep, and notifications"
           onPointerMove={move} onPointerDown={move} onPointerLeave={() => setCursor(null)} style={{ touchAction: "pan-y" }}>
        {data.sleep.map(([a, b], i) => <rect key={`s${i}`} x={x(a)} y={0} width={Math.max(0, x(b) - x(a))} height={H - 18} className="shade-sleep" />)}
        {data.activities.map(([a, b], i) => <rect key={`a${i}`} x={x(a)} y={0} width={Math.max(1, x(b) - x(a))} height={H - 18} className="shade-activity" />)}
        <text x={0} y={10} className="axis-label">stress</text>
        <path d={stressPath} className="stress-line" />
        {data.lanes.map((l, k) => {
          const y = TOP + k * (LANE + 18);
          return (
            <g key={l.device_id}>
              <text x={0} y={y - 4} className="axis-label">{l.name}</text>
              <rect x={0} y={y} width={W} height={LANE} rx={6} className="lane-bg" />
              {l.gaps.map(([a, b], i) => <rect key={`g${i}`} x={x(a)} y={y} width={Math.max(0, x(b) - x(a))} height={LANE} className="lane-gap" />)}
              {l.unattended.map(([a, b], i) => <rect key={`u${i}`} x={x(a)} y={y + LANE * 0.35} width={Math.max(0.5, x(b) - x(a))} height={LANE * 0.3} className="lane-unattended" />)}
              {l.blocks.map((b, i) => (
                <rect key={i} x={x(b.s)} y={y + 3} width={Math.max(0.8, x(b.e) - x(b.s))} height={LANE - 6} rx={1.5}
                      fill={CAT_COLOR[b.category] ?? CAT_COLOR.other} />
              ))}
              {l.notifications.map((n, i) => (
                <line key={`n${i}`} x1={x(n.t)} x2={x(n.t)} y1={y + LANE} y2={y + LANE + 6}
                      className={n.woke ? "tick tick-woke" : "tick"} />
              ))}
            </g>
          );
        })}
        {[0, 6, 12, 18, 24].map((h) => (
          <text key={h} x={(h / 24) * W} y={H - 4} className="axis-label" textAnchor={h === 0 ? "start" : h === 24 ? "end" : "middle"}>
            {h === 24 ? "" : `${String(h).padStart(2, "0")}:00`}
          </text>
        ))}
        {cursor != null && <line x1={x(cursor)} x2={x(cursor)} y1={0} y2={H - 18} className="cursor" />}
      </svg>
      <div className="tiny muted scrub" aria-live="polite">
        {cursor == null ? "Drag across the chart to see what was in use. Ticks are notifications (bright: woke the screen)."
          : <>{clock(cursor)}{s ? ` · stress ${s[1]}` : ""}{at!.map((t) => <span key={t}> · {t}</span>)}</>}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ Week heatmap
function WeekView() {
  const [device, setDevice] = useState(0);
  const [mode, setMode] = useState<"minutes" | "category">("minutes");
  const [end, setEnd] = useState(addDays(isoDate(), -1));
  const { data } = useQuery({ queryKey: ["screens-week", end, device],
                              queryFn: () => api.get<WeekData>(`/screens/week?end=${end}&device_id=${device}`) });
  const days = data ? Object.keys(data.days).sort() : [];
  return (
    <section className="card stack">
      <div className="spread">
        <button className="btn ghost icon-btn" aria-label="Previous week" onClick={() => setEnd(addDays(end, -7))}><Icon name="back" /></button>
        <span className="small">{data ? `${data.start} – ${data.end}` : ""}</span>
        <button className="btn ghost icon-btn" aria-label="Next week" disabled={end >= addDays(isoDate(), -1)}
                onClick={() => setEnd(addDays(end, 7))}><Icon name="chevron" /></button>
      </div>
      <Chips options={["0", ...(data?.devices ?? []).map((d) => String(d.id))]}
             labels={Object.fromEntries([["0", "All devices"], ...(data?.devices ?? []).map((d) => [String(d.id), d.name])])}
             value={String(device)} onChange={(v) => setDevice(Number(v))} />
      <Chips options={["minutes", "category"] as const} labels={{ minutes: "Minutes", category: "Category" }} value={mode}
             onChange={setMode} />
      <div className="heatmap" role="table" aria-label="Screen minutes by hour and day">
        <div className="hm-row hm-head" role="row">
          <span role="columnheader" />
          {Array.from({ length: 24 }, (_, h) => <span key={h} role="columnheader">{h % 6 === 0 ? h : ""}</span>)}
        </div>
        {days.map((d) => (
          <div key={d} className="hm-row" role="row">
            <span role="rowheader">{new Date(`${d}T12:00`).toLocaleDateString(undefined, { weekday: "short" })}</span>
            {data!.days[d].map((c, h) => {
              const missing = data!.complete[d] === false;
              const bg = missing ? undefined : mode === "minutes"
                ? `color-mix(in srgb, var(--signal) ${Math.round(Math.min(1, c.min / 60) * 100)}%, transparent)`
                : c.top && c.min >= 5 ? CAT_COLOR[c.top] ?? CAT_COLOR.other : undefined;
              return <span key={h} role="cell" className={missing ? "hm-cell missing" : "hm-cell"} style={{ background: bg }}
                           title={`${d} ${h}:00 · ${missing ? "no data" : `${Math.round(c.min)} min${c.top ? `, mostly ${catLabel(c.top)}` : ""}`}`} />;
            })}
          </div>
        ))}
      </div>
      <p className="tiny muted" style={{ margin: 0 }}>Hatched days had too little data (a device off or not reporting): missing, not zero.</p>
    </section>
  );
}

// ------------------------------------------------------------------ Apps
function AppsView() {
  const { data } = useQuery({ queryKey: ["screens-apps"], queryFn: () => api.get<AppsData>("/screens/apps?days=28") });
  if (!data) return <div className="empty">Loading…</div>;
  if (!data.days) return <Empty>No complete days yet.</Empty>;
  return (
    <>
      <section className="card stack">
        <h3>By category <span className="tiny muted">a day, last {data.days} days</span></h3>
        {data.categories.slice(0, 8).map((c) => (
          <div key={c.category} className="spread">
            <span className="row" style={{ gap: 8 }}><i className="swatch" style={{ background: CAT_COLOR[c.category] ?? CAT_COLOR.other }} />
              <span className="small">{catLabel(c.category)}</span></span>
            <span className="row" style={{ gap: 10 }}><Spark values={c.spark} color={CAT_COLOR[c.category] ?? CAT_COLOR.other} />
              <span className="small mono" style={{ minWidth: 48, textAlign: "right" }}>{hm(c.min_per_day)}</span></span>
          </div>
        ))}
      </section>
      <section className="card stack">
        <h3>Apps and sites</h3>
        <div className="list">
          {data.apps.map((a) => (
            <div key={a.key} className="list-row">
              <i className="swatch" style={{ background: CAT_COLOR[a.category] ?? CAT_COLOR.other }} />
              <div className="grow">
                <div className="title">{a.label}</div>
                <div className="meta">
                  {catLabel(a.category)}{a.peak_hour != null ? ` · busiest ${String(a.peak_hour).padStart(2, "0")}:00` : ""}
                  {a.min_per_launch != null ? ` · ${a.min_per_launch} min a launch` : ""}
                </div>
              </div>
              <Spark values={a.spark} color={CAT_COLOR[a.category] ?? CAT_COLOR.other} />
              <span className="small mono" style={{ minWidth: 48, textAlign: "right" }}>{hm(a.min_per_day)}</span>
            </div>
          ))}
        </div>
      </section>
    </>
  );
}

// ------------------------------------------------------------------ Notifications
function NotificationsView() {
  const run = useRun();
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["screens-notes"],
                              queryFn: () => api.get<{ days: number; channels: Channel[]; effects_live: boolean }>("/screens/notifications") });
  const { data: cands } = useQuery({ queryKey: ["screens-candidates"],
                                     queryFn: () => api.get<{ candidates: Candidate[] }>("/screens/advice") });
  if (!data) return <div className="empty">Loading…</div>;
  if (!data.channels.length) return <Empty>No notifications recorded yet. The phone app collects them once it has notification access.</Empty>;
  const byKey = new Map((cands?.candidates ?? []).map((c) => [`${c.package}|${c.channel_id ?? ""}`, c]));
  return (
    <section className="card stack">
      <h3>Last {data.days} days</h3>
      <div className="list">
        {data.channels.map((c) => {
          const cand = byKey.get(`${c.package}|${c.channel_id ?? ""}`);
          return (
            <div key={`${c.package}|${c.channel_id}`} className="list-row" style={{ alignItems: "flex-start" }}>
              <i className="swatch" style={{ background: CAT_COLOR[c.category] ?? CAT_COLOR.other, marginTop: 6 }} />
              <div className="grow stack" style={{ gap: 4 }}>
                <div className="title">{c.label}{c.channel_id ? <span className="muted"> · {c.channel_id}</span> : null}</div>
                <div className="meta">
                  {c.per_day} a day · tapped {c.tap_rate != null ? `${Math.round(c.tap_rate * 100)}%` : "–"} · woke the screen {c.wakes_per_day} a day
                </div>
                {data.effects_live && <div className="meta">{c.effect?.text ?? "Stress after these: too early to tell"}</div>}
                {cand && !cand.experiment_id && (
                  <button className="btn" style={{ alignSelf: "flex-start" }} onClick={() => run(async () => {
                    await api.post(`/screens/advice/${encodeURIComponent(cand.id)}/start`, {});
                    qc.invalidateQueries({ queryKey: ["screens-candidates"] });
                    qc.invalidateQueries({ queryKey: ["screens-experiments"] });
                  }, "Experiment started: the app will say which blocks are on and off")}>
                    {cand.step === "mute" ? "Try muting" : cand.step === "batch" ? "Try batching" : "Try a quiet window"}
                  </button>
                )}
                {cand?.experiment_id && <span className="tiny muted">Experiment running</span>}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ Sleep boundary
function BedtimeField({ hour }: { hour: number }) {
  const run = useRun();
  const qc = useQueryClient();
  const hh = Math.floor(hour) % 24, mm = Math.round((hour % 1) * 60);
  const value = `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
  return (
    <label className="field">Intended bedtime
      <input type="time" step={900} defaultValue={value} onBlur={(e) => {
        const [h, m] = e.target.value.split(":").map(Number);
        if (Number.isNaN(h) || e.target.value === value) return;
        const next = (h < 12 ? h + 24 : h) + m / 60;
        run(async () => {
          await api.put("/screens/bedtime", { hour: next });
          qc.invalidateQueries({ queryKey: ["screens-sleep"] });
        }, "Bedtime saved; the nights are recounted tonight");
      }} />
    </label>
  );
}

function SleepView() {
  const { data } = useQuery({ queryKey: ["screens-sleep"], queryFn: () => api.get<{ intended_bedtime_h: number; nights: Night[] }>("/screens/sleep") });
  if (!data) return <div className="empty">Loading…</div>;
  if (!data.nights.length) return <Empty>No nights with phone data yet.</Empty>;
  const max = Math.max(30, ...data.nights.map((n) => Math.max(n.pre_sleep_60_min ?? 0, n.first_hour_phone_min ?? 0)));
  const bed = data.intended_bedtime_h;
  return (
    <section className="card stack">
      <h3>Before sleep and after waking</h3>
      <p className="tiny muted" style={{ margin: 0 }}>
        Left: phone minutes in the hour before you fell asleep (darker: after the intended bedtime,
        {` ${String(Math.floor(bed) % 24).padStart(2, "0")}:${String(Math.round((bed % 1) * 60)).padStart(2, "0")}`}). Right: the first hour after waking.
      </p>
      <BedtimeField hour={bed} />
      <div className="boundary">
        {[...data.nights].reverse().map((n) => (
          <div key={n.date} className="b-row">
            <span className="tiny muted b-date">{new Date(`${n.date}T12:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span>
            <div className="b-left">
              <i style={{ width: `${((n.pre_sleep_60_min ?? 0) / max) * 100}%` }} />
              <i className="late" style={{ width: `${((n.after_bedtime_min ?? 0) / max) * 100}%` }} />
            </div>
            <span className="b-mid" title="Sleep score">{n.sleep_score ?? "–"}</span>
            <div className="b-right"><i style={{ width: `${((n.first_hour_phone_min ?? 0) / max) * 100}%` }} /></div>
            <span className="tiny muted b-meta">
              {n.night_pickups ? `${n.night_pickups} at night · ` : ""}{n.first_pickup_after_wake_min != null ? `first in ${Math.round(n.first_pickup_after_wake_min)}m` : ""}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ Focus
function FocusView() {
  const { data } = useQuery({ queryKey: ["screens-focus"], queryFn: () => api.get<{ days: FocusDay[] }>("/screens/focus") });
  if (!data) return <div className="empty">Loading…</div>;
  if (!data.days.length) return <Empty>No complete days yet.</Empty>;
  const pairs = data.days.filter((d) => d.readiness != null && d.longest_work_block_min != null && d.longest_work_block_min > 0);
  const W = 300, H = 150;
  const maxBlock = Math.max(60, ...pairs.map((p) => p.longest_work_block_min!));
  return (
    <>
      <section className="card stack">
        <h3>Deep-work blocks <span className="tiny muted">25 min or more without a break</span></h3>
        <div className="focus-cal">
          {data.days.map((d) => (
            <div key={d.date} className="fc-row">
              <span className="tiny muted">{new Date(`${d.date}T12:00`).toLocaleDateString(undefined, { weekday: "narrow", day: "numeric" })}</span>
              <div className="fc-track" aria-label={`${d.date}: ${(d.work_blocks ?? []).length} blocks, longest ${hm(d.longest_work_block_min)}`}>
                {(d.work_blocks ?? []).map(([s, len], i) => (
                  <i key={i} style={{ left: `${((s - 360) / (1320 - 360)) * 100}%`, width: `${(len / (1320 - 360)) * 100}%` }} />
                ))}
              </div>
              <span className="tiny mono" style={{ minWidth: 40, textAlign: "right" }}>{d.app_switches_per_hour ?? "–"}</span>
            </div>
          ))}
        </div>
        <p className="tiny muted" style={{ margin: 0 }}>06:00 to 22:00. The number is app switches an hour (fragmentation).</p>
      </section>
      <section className="card stack">
        <h3>Focus and readiness</h3>
        {pairs.length < 5 ? <p className="tiny muted">Needs readiness scores and work days; a few more weeks.</p> : (
          <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Longest work block against readiness">
            {pairs.map((p) => (
              <circle key={p.date} cx={20 + (p.readiness! / 100) * (W - 30)} cy={H - 20 - (p.longest_work_block_min! / maxBlock) * (H - 30)}
                      r={3.5} fill="var(--signal)" opacity={0.8} />
            ))}
            <text x={20} y={H - 4} className="axis-label">readiness 0</text>
            <text x={W - 10} y={H - 4} className="axis-label" textAnchor="end">100</text>
            <text x={0} y={12} className="axis-label">longest block</text>
          </svg>
        )}
        <p className="tiny muted" style={{ margin: 0 }}>Shown side by side only; whether one predicts the other is for the effects analysis.</p>
      </section>
    </>
  );
}

// ------------------------------------------------------------------ Experiments
function ExperimentsView() {
  const { data } = useQuery({ queryKey: ["screens-experiments"],
                              queryFn: () => api.get<{ experiments: ScreenExperiment[] }>("/screens/experiments") });
  const { data: cands } = useQuery({ queryKey: ["screens-candidates"],
                                     queryFn: () => api.get<{ candidates: Candidate[] }>("/screens/advice") });
  return (
    <>
      <section className="card stack">
        <h3>Running and finished</h3>
        {!data?.experiments.length ? <p className="tiny muted" style={{ margin: 0 }}>No screen experiments yet.</p> : data.experiments.map((e) => (
          <div key={e.id} className="stack" style={{ gap: 2, paddingTop: 8, borderTop: "1px solid var(--line)" }}>
            <span className="small" style={{ fontWeight: 550 }}>{e.name}</span>
            <span className="tiny muted">{e.start_date} to {e.end_date} · {e.status}</span>
            {e.result?.text && <span className="small">{e.result.text}</span>}
          </div>
        ))}
      </section>
      <section className="card stack">
        <h3>Suggested</h3>
        {!cands?.candidates.length ? <p className="tiny muted" style={{ margin: 0 }}>Nothing yet: suggestions need evidence first.</p>
          : cands.candidates.map((c) => (
            <div key={c.id} className="stack" style={{ gap: 2, paddingTop: 8, borderTop: "1px solid var(--line)" }}>
              <span className="small">{c.text}</span>
              <span className="tiny muted">{c.evidence}</span>
            </div>
          ))}
      </section>
    </>
  );
}

// ------------------------------------------------------------------ Coverage
function CoverageView() {
  const { data } = useQuery({ queryKey: ["screens-coverage"], queryFn: () => api.get<{ devices: Device[]; alerts: { text: string }[] }>("/screens/coverage") });
  if (!data) return <div className="empty">Loading…</div>;
  if (!data.devices.length) return <Empty>No devices yet. <code>healthtracker device add &lt;name&gt; --kind phone</code></Empty>;
  return (
    <>
      {data.alerts.map((a) => <div key={a.text} className="card tight small" style={{ borderColor: "var(--warn)" }}>{a.text}</div>)}
      {data.devices.map((d) => (
        <section key={d.id} className="card stack">
          <div className="spread">
            <h3 style={{ margin: 0 }}>{d.name}</h3>
            <span className="badge">{d.kind}</span>
          </div>
          <div className="tiny muted">
            Last sync {d.last_seen ? new Date(d.last_seen).toLocaleString() : d.heartbeat ? new Date(d.heartbeat.at_utc).toLocaleString() : "never"}
            {d.app_version ? ` · v${d.app_version}` : ""}
            {d.heartbeat?.queue_events ? ` · ${d.heartbeat.queue_events} waiting` : ""}
            {d.heartbeat?.battery_pct != null ? ` · battery ${d.heartbeat.battery_pct}%` : ""}
          </div>
          <div className="cov-days" aria-label="Coverage, last 14 days">
            {d.days.map((x) => (
              <span key={x.date} className={x.complete ? "ok" : x.covered_min > 0 ? "part" : "none"}
                    title={`${x.date}: ${Math.round(x.covered_min / 60)} h of data`} />
            ))}
          </div>
          {d.gaps.length > 0 && (
            <div className="tiny muted">
              Recent gaps: {d.gaps.slice(0, 4).map((g) => `${new Date(g.start_utc).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })} (${g.reason === "off" ? "off" : "no data"})`).join(", ")}
            </div>
          )}
        </section>
      ))}
    </>
  );
}
