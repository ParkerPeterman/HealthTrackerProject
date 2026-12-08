// J2: work without the tailnet. Recent read-only data is kept (never the medication endpoints)
// and shown with "last synced"; food, water, journal, tags and check-ins made offline wait in an
// outbox with client UUIDs and are replayed in order when the API answers again. The server
// upserts them, so a replay that already landed is harmless.
import { useSyncExternalStore } from "react";

const CACHE_KEY = "ht_cache_v1";
const OUTBOX_KEY = "ht_outbox_v1";
const MAX_ENTRIES = 80;
const MAX_BYTES = 250_000;

// Medication is fetched on demand and never kept on the phone (J5); notifications carry its lines.
const NEVER_CACHE = [/^\/medication/, /^\/medications/, /^\/notifications/, /^\/devices/, /^\/version/];
// Writes that may wait offline. POSTs get a client_uuid so a replay never doubles an entry.
const QUEUEABLE: [string, RegExp][] = [
  ["POST", /^\/food-entries$/], ["POST", /^\/water$/], ["PUT", /^\/journal\/[\d-]+$/], ["PUT", /^\/tags\/[\d-]+$/],
  ["PUT", /^\/shoulder\/[\d-]+$/], ["PUT", /^\/injuries\/\d+\/checkins\/[\d-]+$/], ["PUT", /^\/food-day\/[\d-]+\/complete$/],
];

interface Cached { at: number; data: unknown }
interface Queued { id: string; method: string; path: string; body: unknown; at: number; error?: string }

function read<T>(key: string, fallback: T): T {
  try { return JSON.parse(localStorage.getItem(key) ?? "") as T; } catch { return fallback; }
}
function write(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage full or blocked */ }
}

// ------------------------------------------------------------------ status store
interface Status { offline: boolean; lastSynced: number | null; pending: number; updateRequired: boolean; needsToken: boolean }
let status: Status = { offline: false, lastSynced: null, pending: read<Queued[]>(OUTBOX_KEY, []).length,
                       updateRequired: false, needsToken: false };
const listeners = new Set<() => void>();
export function setStatus(patch: Partial<Status>) {
  status = { ...status, ...patch };
  listeners.forEach((l) => l());
}
export function useNetStatus(): Status {
  return useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, () => status);
}

// ------------------------------------------------------------------ read cache
export function cacheable(path: string) {
  return !NEVER_CACHE.some((r) => r.test(path));
}
export function remember(path: string, data: unknown) {
  if (!cacheable(path)) return;
  const text = JSON.stringify(data);
  if (text.length > MAX_BYTES) return;
  const all = read<Record<string, Cached>>(CACHE_KEY, {});
  all[path] = { at: Date.now(), data };
  const keys = Object.keys(all).sort((a, b) => all[b].at - all[a].at);
  for (const k of keys.slice(MAX_ENTRIES)) delete all[k];
  write(CACHE_KEY, all);
  setStatus({ offline: false, lastSynced: Date.now() });
}
export function recall(path: string): Cached | null {
  if (!cacheable(path)) return null;
  return read<Record<string, Cached>>(CACHE_KEY, {})[path] ?? null;
}

// ------------------------------------------------------------------ outbox
export function queueable(method: string, path: string) {
  return QUEUEABLE.some(([m, r]) => m === method && r.test(path));
}
export function enqueue(method: string, path: string, body: unknown): Queued {
  const id = crypto.randomUUID();
  const b = method === "POST" && body && typeof body === "object" ? { ...(body as object), client_uuid: id } : body;
  const item = { id, method, path, body: b, at: Date.now() };
  const box = [...read<Queued[]>(OUTBOX_KEY, []), item];
  write(OUTBOX_KEY, box);
  setStatus({ pending: box.length, offline: true });
  return item;
}
export function withClientId(method: string, path: string, body: unknown): unknown {
  // Online POSTs carry an id too: if the reply is lost, the retry from the outbox can't double it.
  return method === "POST" && queueable(method, path) && body && typeof body === "object" && !("client_uuid" in body)
    ? { ...(body as object), client_uuid: crypto.randomUUID() } : body;
}

let flushing = false;
/** Replay the outbox in order. Stops at the first network failure; a rejected item is dropped. */
export async function flush(send: (method: string, path: string, body: unknown) => Promise<Response>): Promise<number> {
  if (flushing) return 0;
  flushing = true;
  let sent = 0;
  try {
    for (;;) {
      const box = read<Queued[]>(OUTBOX_KEY, []);
      if (!box.length) break;
      const item = box[0];
      let res: Response;
      try {
        res = await send(item.method, item.path, item.body);
      } catch {
        break; // still offline
      }
      if (res.status >= 500) break;
      write(OUTBOX_KEY, read<Queued[]>(OUTBOX_KEY, []).filter((q) => q.id !== item.id));
      sent += 1;
    }
  } finally {
    flushing = false;
    setStatus({ pending: read<Queued[]>(OUTBOX_KEY, []).length });
  }
  return sent;
}
