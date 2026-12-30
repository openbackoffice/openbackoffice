import { isAuthResponse } from "@/lib/authResponse"; // first: it reads the address
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { api } from "@/lib/api";
import { preloadPage, reloadAfterUpdate } from "@/lib/pages";
import { setRegional } from "@/lib/regional";
import type { InstanceBranding } from "@/lib/types";
import { BRANDING_QUERY_KEY } from "@/lib/useInstanceBranding";
import "./index.css";

/* There used to be an "am I an auth popup?" guard here, and on 2026-08-02 it
 * became the bug it was written to prevent. the operator, on staging: the OneDrive
 * sign-in came back to `https://192.0.2.10:9443/#code=…` and the page sat on
 * "Signing in… this window closes itself." forever, so no OneDrive folder could
 * be added at all.
 *
 * The guard rendered that sentence whenever the window had `window.opener` AND
 * an auth response in the URL, on the theory that booting the SPA inside a
 * sign-in POPUP would let react-router strip the response before the opener
 * could read it (a real failure, observed 2026-07-19).
 *
 * Two things have changed since, and together they turn it from protection into
 * a trap:
 *
 *   1. Sign-in has used a full-page REDIRECT since 4e — we never open an auth
 *      popup. The only window we do open is the file picker, and that one is
 *      form-POSTed straight to Microsoft's origin, so this file never runs in
 *      it. There is therefore no legitimate true positive left.
 *   2. `window.opener` is not evidence of being a popup. Any tab reached from a
 *      link without `rel="noopener"` has one, and then a perfectly ordinary app
 *      window gets a dead end instead of a sign-in.
 *
 * The race it guarded against is closed elsewhere and better:
 * `lib/authResponse.ts` snapshots `window.location.hash` before anything else
 * runs and `onedrivePicker.ts` hands that snapshot to `handleRedirectPromise`, so no router
 * navigation can take the response away. Booting normally is therefore not just
 * safe but the CORRECT thing to do in every window: MSAL consumes the response
 * and caches the account in localStorage, which is shared across windows of the
 * same origin.
 *
 * ⚠️ Not verified against the real Microsoft flow — that needs the operator’s
 * Microsoft session on the staging origin. The diagnosis is certain (that
 * sentence exists in exactly one place and renders under exactly this
 * condition); the fix is reasoned. */
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      retry: 1,
    },
  },
});

/* NI-2 b2: the installation's time zone, currency and number format, BEFORE
 * the first render. Every formatter reads them from lib/regional.ts, and a
 * screen that painted in the fallback first and repainted a moment later would
 * show a Swiss receipt in UTC for one frame and put a wrong date into anything
 * captured in between. The response also seeds the branding query, so the
 * login page does not ask a second time.
 *
 * A failed request does not block the app: it starts on the neutral fallback
 * (UTC, EUR, en-GB) — the same answer an installation that never chose gets. */
reloadAfterUpdate();
// Back from Microsoft: the code that takes the answer comes with the screen that
// needs it, and that may not be the one we return to.
if (isAuthResponse) void import("@/lib/onedrivePicker");
preloadPage(window.location.pathname);

async function boot() {
  try {
    const { data } = await api.get<InstanceBranding>("/branding", { timeout: 5000 });
    setRegional({ timeZone: data.time_zone, currency: data.currency, locale: data.locale });
    queryClient.setQueryData(BRANDING_QUERY_KEY, data);
    const name = data.name?.trim();
    if (name) {
      document.title = name;
      // What the symbol on a phone's home screen is called.
      document.querySelector<HTMLMetaElement>('meta[name="apple-mobile-web-app-title"]')!.content = name;
    }
  } catch {
    setRegional(null);
  }
  ReactDOM.createRoot(document.getElementById("root")!).render(
    <React.StrictMode>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </QueryClientProvider>
    </React.StrictMode>
  );
}

void boot();
