// J1/J3: the bridge to the Android app's native side. In a browser every call is a no-op and
// `isNative` is false, so the web dashboard keeps working from the same code.
import { Capacitor, registerPlugin } from "@capacitor/core";

export interface CollectorStatus {
  usageAccess: boolean;
  notificationAccess: boolean;
  batteryUnrestricted: boolean;
  postNotifications: boolean;
  queued: number;
  oldestUnsentHours: number;
  lastUpload: number;
  lastError: string | null;
}

interface TrackerPlugin {
  getConfig(): Promise<{ apiUrl: string | null; token: string | null; versionCode: number; versionName: string }>;
  setConfig(o: { apiUrl: string; token: string }): Promise<void>;
  status(): Promise<CollectorStatus>;
  openUsageAccess(): Promise<void>;
  openNotificationAccess(): Promise<void>;
  requestBatteryExemption(): Promise<void>;
  requestNotifications(): Promise<{ granted: boolean }>;
  syncNow(): Promise<void>;
  unlock(o: { title: string }): Promise<{ unlocked: boolean; available: boolean }>;
}

export const isNative = Capacitor.isNativePlatform();
export const Tracker = registerPlugin<TrackerPlugin>("Tracker");

export interface NativeConfig { apiUrl: string | null; token: string | null; versionCode: number; versionName: string }
let config: Promise<NativeConfig> | null = null;

/** The API base URL, token and app version (native only), read once and refreshed on save. */
export function nativeConfig(): Promise<NativeConfig> {
  if (!isNative) return Promise.resolve({ apiUrl: null, token: null, versionCode: 0, versionName: "" });
  config ??= Tracker.getConfig().catch(() => ({ apiUrl: null, token: null, versionCode: 0, versionName: "" }));
  return config;
}

export async function saveNativeConfig(apiUrl: string, token: string): Promise<void> {
  await Tracker.setConfig({ apiUrl, token });
  config = null;
}
