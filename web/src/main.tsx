import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { registerSW } from "virtual:pwa-register";
import { replayOutbox } from "./api";
import App from "./App";
import { isNative } from "./native";
import { ToastProvider } from "./components/ui";
import "@fontsource-variable/geist";
import "@fontsource-variable/domine";
import "@fontsource-variable/geist-mono";
import "./styles.css";

// An installed app on Android is usually resumed rather than reloaded, so the browser's own
// update check (on navigation) rarely runs. Check again whenever the app comes to the front;
// autoUpdate then reloads into the new version. The native app ships its own files (J1), so it
// has no service worker; its updates come as a new APK (J6).
if (!isNative) {
  registerSW({
    immediate: true,
    onRegisteredSW(_url, reg) {
      if (!reg) return;
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") reg.update().catch(() => { /* offline */ });
      });
    },
  });
}
// J2: replay changes made offline as soon as the API can be reached again.
window.addEventListener("online", replayOutbox);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") replayOutbox(); });
setInterval(replayOutbox, 60_000);

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 15_000, retry: 1, refetchOnWindowFocus: true } },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </ToastProvider>
    </QueryClientProvider>
  </StrictMode>,
);
