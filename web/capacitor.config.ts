import type { CapacitorConfig } from "@capacitor/cli";

// J1: the same React app, wrapped for Android. The phone collector (I4) lives in the same
// Android project as native Kotlin, so there is one app and one battery exemption.
const config: CapacitorConfig = {
  appId: "org.healthtracker.app",
  appName: "Training Log",
  webDir: "dist",
  android: {
    allowMixedContent: false,
    webContentsDebuggingEnabled: false,
  },
};

export default config;
