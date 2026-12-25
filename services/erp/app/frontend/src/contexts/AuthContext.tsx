import { createContext, useContext, useState, useEffect, ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { ModuleGrants, ModuleKey, PermissionLevel } from "@/lib/types";
import { APPEARANCE_DEFAULTS, applyAppearance } from "@/lib/useAppearance";
import type { Theme, TextScale } from "@/lib/useAppearance";
import { useSessionKeepAlive } from "@/lib/useSessionKeepAlive";
import { isPublicPath } from "@/lib/publicRoutes";
import { clearAllFormDrafts } from "@/lib/useFormDraft";

interface User {
  id: number;
  email: string;
  name: string;
  role: string;
  default_tenant_id: number | null;
  avatar_url: string | null;
  /** Signature sources — rendered into every outgoing mail by the server. */
  job_title: string | null;
  phone: string | null;
  /** Session 12 — module rights, straight from the rows the API gate reads. */
  modules: ModuleGrants;
  /** NI-2 b — modules this INSTALLATION has switched off (Settings → Instance).
   *  Not a right; lets a page explain a refusal. Optional for older responses. */
  modules_switched_off?: string[];
  /** Companies this user may work in. */
  allowed_tenant_ids: number[];
  /** Personnel records this login IS — non-empty means "My page" exists. */
  employee_ids: number[];
  /** The CRM person this login IS (D52). Null until the user first saves
   *  contact details in Settings → Profile. Distinct from `employee_ids`:
   *  a contact card everyone may read, not a personnel file. */
  person_id: number | null;
  /** Appearance (14-D). Applied to <html> by `useAppearance`. */
  theme: Theme;
  text_scale: TextScale;
  /** Minutes of inactivity before this device signs itself out; null = off. */
  auto_logout_minutes: number | null;
  /** Sidebar order as nav paths (22-B feedback round). Null or empty = the
   *  built-in order. Unknown paths are ignored and missing ones keep their
   *  built-in position, so a saved order survives an entry being added or
   *  removed (fixed in FB6 — it used to push new entries to the end). */
  nav_order: string[] | null;
  /** Sidebar entries this user has HIDDEN, as paths (FB6). **Null does not mean
   *  "none"** — it means the user never decided, so `nav_hidden_default`
   *  applies. An empty array means they decided on everything visible. */
  nav_hidden: string[] | null;
  /** The default for this user's role preset, resolved by the backend. Display
   *  only: hiding an entry is never a permission. */
  nav_hidden_default: string[];
  /** Whether this account has a second factor (SEC-2FA). Voluntary for
   *  everyone, admins included. */
  totp_enabled: boolean;
}

/**
 * What `login` reports back (SEC-2FA).
 *
 * `"signed-in"` is the old behaviour and still the common case. `"totp"` means
 * the password was right and the account has a second factor, so the caller
 * must collect a code and call `verifyTotp` with the token handed over here.
 *
 * A discriminated union rather than a boolean, so a caller cannot forget the
 * second branch and quietly navigate somebody into the app without tokens.
 */
type LoginResult =
  | { status: "signed-in" }
  | { status: "totp"; totpToken: string };

interface AuthContextType {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<LoginResult>;
  /** Second step of a two-factor sign-in. `code` is either the six digits from
   *  the authenticator app or one of the recovery codes. */
  verifyTotp: (
    totpToken: string,
    code: string,
    trustDevice: boolean,
  ) => Promise<void>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  switchTenant: (tenantId: number) => Promise<void>;
  /**
   * May the current user open this module (at this level)?
   *
   * Convenience for hiding nav entries and sections the user cannot use. It is
   * NOT the permission — every route is checked server-side regardless, so a
   * bug here costs a confusing screen, never a data leak.
   */
  can: (module: ModuleKey, level?: PermissionLevel) => boolean;
}

const LEVEL_RANK: Record<PermissionLevel, number> = { view: 1, manage: 2 };

const AuthContext = createContext<AuthContextType | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const queryClient = useQueryClient();

  // Extend the session of someone who is actually working (FB1), and end one
  // nobody is using if this account asked for that (FB10 Teil 2b). Only while
  // signed in — on the login screen there is nothing to keep alive.
  useSessionKeepAlive(user !== null, user?.auto_logout_minutes ?? null);

  useEffect(() => {
    const token = localStorage.getItem("access_token");
    // A public page must not be able to redirect its visitor to /login. It can:
    // this call goes through `api`, whose 401 interceptor ends the session with
    // a hard navigate when the refresh fails — so a browser that once held ERP
    // tokens bounced off a magic link instead of opening it (the operator, Session-26
    // click-through; the bug is older and applies to /kiosk and every 4f link).
    // Nothing on these pages reads `user` anyway: the token in the URL is the
    // identity there.
    if (!token || isPublicPath(window.location.pathname)) {
      setLoading(false);
      return;
    }
    api
      .get<User>("/auth/me")
      .then((r) => setUser(r.data))
      .catch(() => {
        localStorage.removeItem("access_token");
        localStorage.removeItem("refresh_token");
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    // Appearance follows the ACCOUNT (14-D). Applied here rather than in Layout
    // so it also covers the screens outside the app shell — login, password
    // reset, the public self-service form an employee opens from a magic link.
    //
    // The `!user` guard is the whole point, and the first version got it wrong:
    // applying the DEFAULTS whenever there is no user yet means every reload
    // stamps dark/125 over the cached preference that index.html had just
    // applied before the first paint, and then corrects itself a round trip
    // later. That is precisely the flash the bootstrap exists to prevent — and
    // worse, it destroyed the cache of anyone whose token had merely expired.
    //
    // So: while nobody is loaded, whatever the bootstrap put on <html> stands.
    // A logged-out screen keeps the last person's theme on purpose — it is
    // their laptop, and the next /auth/me corrects it if it is not.
    if (!user) return;
    applyAppearance(
      user.theme ?? APPEARANCE_DEFAULTS.theme,
      user.text_scale ?? APPEARANCE_DEFAULTS.text_scale,
    );
  }, [user?.theme, user?.text_scale]);

  useEffect(() => {
    // Tabs share localStorage: logging in as another user in tab 2 silently
    // swaps the token tab 1 sends, while tab 1 still SHOWS the old user —
    // the operator’s test round caught a tick recorded as the wrong person that way.
    // A cross-tab token change reloads the tab so UI identity and token can
    // never diverge; a cross-tab logout drops straight to the login page.
    function onStorage(e: StorageEvent) {
      if (e.key !== "access_token" || e.newValue === e.oldValue) return;
      window.location.reload();
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  async function login(email: string, password: string): Promise<LoginResult> {
    const form = new URLSearchParams();
    form.append("username", email);
    form.append("password", password);
    const { data } = await api.post("/auth/login", form, {
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
    });
    // A second factor turns this into two requests. Nothing has failed here —
    // the password was accepted — so this is a normal return, not a thrown
    // error the caller has to unpack.
    if (data.totp_required) {
      return { status: "totp", totpToken: data.totp_token };
    }
    await adoptTokens(data);
    return { status: "signed-in" };
  }

  async function verifyTotp(
    totpToken: string,
    code: string,
    trustDevice: boolean,
  ) {
    const { data } = await api.post("/auth/login/totp", {
      totp_token: totpToken,
      code,
      trust_device: trustDevice,
    });
    await adoptTokens(data);
  }

  /** Store the pair and load who we are. Shared by both sign-in paths so a
   *  two-factor session can never end up half-established. */
  async function adoptTokens(data: {
    access_token: string;
    refresh_token: string;
  }) {
    localStorage.setItem("access_token", data.access_token);
    localStorage.setItem("refresh_token", data.refresh_token);
    const me = await api.get<User>("/auth/me");
    setUser(me.data);
  }

  async function logout() {
    await api.post("/auth/logout").catch(() => {});
    localStorage.removeItem("access_token");
    localStorage.removeItem("refresh_token");
    // Mail drafts may quote mail content — they must not survive into another
    // user's session on a shared machine (S8 constraint: clean on logout).
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith("mail-draft-")) localStorage.removeItem(key);
    }
    clearAllFormDrafts();
    setUser(null);
  }

  /* The idle timer asks for a logout through an event rather than calling in
   * directly — the timer lives in a module this context imports, so the arrow
   * only points one way (FB10 Teil 2b).
   *
   * It is the ORDINARY logout, drafts and all. the operator’s call, and the setting
   * says so in plain words instead of quietly promising otherwise: a session
   * that ends because nobody was there is still a session ending on a machine
   * somebody may walk away from, and the FB1 draft net exists for interrupted
   * work, not for abandoned work. */
  useEffect(() => {
    if (user === null) return;
    const onIdle = () => { void logout(); };
    window.addEventListener("bf2:idle-logout", onIdle);
    return () => window.removeEventListener("bf2:idle-logout", onIdle);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user]);

  async function refreshUser() {
    const { data } = await api.get<User>("/auth/me");
    setUser(data);
  }

  async function switchTenant(tenantId: number) {
    const { data } = await api.patch<User>("/users/me/tenant", { tenant_id: tenantId });
    setUser(data);
    // Every tenant-scoped view (cockpit, contacts, invoices, ...) needs to refetch —
    // the backend filters purely on user.default_tenant_id, so nothing in the cache
    // is valid for the new tenant.
    await queryClient.invalidateQueries();
  }

  function can(module: ModuleKey, level: PermissionLevel = "view"): boolean {
    const held = user?.modules?.[module];
    return held ? LEVEL_RANK[held] >= LEVEL_RANK[level] : false;
  }

  return (
    <AuthContext.Provider
      value={{ user, loading, login, verifyTotp, logout, refreshUser, switchTenant, can }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be inside AuthProvider");
  return ctx;
}
