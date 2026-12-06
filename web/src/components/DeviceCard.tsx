// J3 + I4: Settings > This device (Android app only): the API address and this phone's token,
// and the collector's permissions with a button for each.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { isNative, nativeConfig, saveNativeConfig, Tracker } from "../native";
import { Icon, useRun } from "./ui";

export function DeviceCard() {
  const run = useRun();
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const { data: st, refetch } = useQuery({ queryKey: ["collector"], queryFn: () => Tracker.status(), enabled: isNative,
                                           refetchInterval: 5000 });
  useEffect(() => { void nativeConfig().then((c) => setUrl(c.apiUrl ?? "")); }, []);
  if (!isNative) return null;
  const row = (ok: boolean | undefined, label: string, hint: string, fix: () => Promise<unknown>) => (
    <div className="spread" style={{ gap: 12 }}>
      <span className="row" style={{ gap: 10 }}>
        <span className="dot" style={{ ["--hue" as string]: ok ? "var(--good)" : "var(--warn)" }} />
        <span>
          <span className="small" style={{ fontWeight: 550 }}>{label}</span>
          <span className="tiny muted" style={{ display: "block" }}>{hint}</span>
        </span>
      </span>
      {!ok && <button className="btn" onClick={() => run(async () => { await fix(); await refetch(); })}>Open</button>}
    </div>
  );
  return (
    <section className="card stack">
      <h3>This device</h3>
      <label className="field">API address
        <input type="url" inputMode="url" placeholder="https://homelab.your-tailnet.ts.net" value={url}
               onChange={(e) => setUrl(e.target.value)} />
      </label>
      <label className="field">Device token
        <input type="password" autoComplete="off" placeholder="htd_… (from healthtracker device add)" value={token}
               onChange={(e) => setToken(e.target.value)} />
        <span className="tiny muted">Stored encrypted with the Android Keystore. Leave empty to keep the current one.</span>
      </label>
      <button className="btn accent" disabled={!url || !token} onClick={() => run(async () => {
        await saveNativeConfig(url.trim(), token.trim());
        setToken("");
        qc.invalidateQueries();
      }, "Saved. Syncing now")}>Save connection</button>

      <h3 style={{ marginTop: 8 }}>Screen-time collector</h3>
      {row(st?.usageAccess, "Usage access", "Which app is in front, screen on/off, unlocks", () => Tracker.openUsageAccess())}
      {row(st?.notificationAccess, "Notification access", "When notifications arrive; never their text", () => Tracker.openNotificationAccess())}
      {row(st?.batteryUnrestricted, "Battery: unrestricted", "So Android doesn't put the collector to sleep", () => Tracker.requestBatteryExemption())}
      {row(st?.postNotifications, "Notifications", "Briefing ready, check-ins, experiments (hidden on the lock screen)",
           () => Tracker.requestNotifications())}
      <div className="spread">
        <span className="tiny muted">
          {st ? `${st.queued} events waiting` : ""}
          {st?.lastUpload ? ` · last upload ${new Date(st.lastUpload).toLocaleString()}` : " · not uploaded yet"}
          {st?.lastError ? ` · last error: ${st.lastError}` : ""}
        </span>
        <button className="btn ghost icon-btn" aria-label="Sync now" title="Sync now"
                onClick={() => run(async () => { await Tracker.syncNow(); await refetch(); }, "Syncing")}>
          <Icon name="refresh" />
        </button>
      </div>
    </section>
  );
}
