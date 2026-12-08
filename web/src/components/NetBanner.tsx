// J2/J3/J6: one quiet line above the page: offline with "last synced", changes waiting to
// sync, an app the server no longer supports, or a newer build ready to install.
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { isNative, nativeConfig } from "../native";
import { useNetStatus } from "../offline";

function ago(ms: number) {
  const m = Math.round((Date.now() - ms) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
}

export function NetBanner() {
  const s = useNetStatus();
  const { data: ver } = useQuery({
    queryKey: ["version"], enabled: isNative, staleTime: 6 * 3600_000,
    queryFn: async () => {
      const [v, cfg] = await Promise.all([api.get<{ latest_app: { version_code: number; version_name: string } | null }>("/version"),
                                          nativeConfig()]);
      return { latest: v.latest_app, mine: cfg.versionCode, base: cfg.apiUrl };
    },
  });
  if (s.updateRequired) {
    return (
      <div className="netbar bad" role="alert">
        This app is older than the server needs. Update it (Obtainium, or {ver?.base ?? "the server"}/downloads/).
      </div>
    );
  }
  if (s.needsToken) {
    return <Link className="netbar" to="/more/settings">Connect this phone: Settings &gt; This device</Link>;
  }
  if (s.offline) {
    return (
      <div className="netbar" role="status">
        Offline{s.lastSynced ? `, last synced ${ago(s.lastSynced)}` : ""}.
        {s.pending ? ` ${s.pending} change${s.pending > 1 ? "s" : ""} will sync when Tailscale is back.` : ""}
      </div>
    );
  }
  if (s.pending) return <div className="netbar" role="status">Syncing {s.pending} change{s.pending > 1 ? "s" : ""}…</div>;
  if (ver?.latest && ver.latest.version_code > ver.mine) {
    return (
      <a className="netbar accent" href={`${ver.base}/downloads/`} target="_blank" rel="noreferrer">
        Version {ver.latest.version_name} is available. Tap to download (or update in Obtainium).
      </a>
    );
  }
  return null;
}
