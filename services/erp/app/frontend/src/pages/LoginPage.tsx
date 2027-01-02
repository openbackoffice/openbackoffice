import { useEffect, useState, FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import { useAppliedTheme } from "@/lib/useAppearance";
import { PRODUCT_NAME, useInstanceBranding } from "@/lib/useInstanceBranding";
import { signInErrorMessage } from "@/lib/signInError";
import { api } from "@/lib/api";

/**
 * Sign-in, one or two steps (SEC-2FA).
 *
 * The second step is a separate SCREEN state rather than a field that appears
 * under the password: the two are answered at different moments (one from
 * memory, one from a phone that has to be unlocked first), and a code box
 * sitting there for the majority of accounts that have no second factor would
 * be a question nobody can answer.
 */
export default function LoginPage() {
  const { login, verifyTotp } = useAuth();
  const theme = useAppliedTheme();
  const branding = useInstanceBranding();
  const logo = branding.logoFor(theme);
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  // Second step. `totpToken` being set IS the "we are on step two" flag —
  // there is no separate boolean that could disagree with it.
  const [totpToken, setTotpToken] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [trustDevice, setTrustDevice] = useState(false);

  // NI-2 b: an installation without a single account has nobody to sign in.
  // Ask once (the answer is yes or no) and hand over to the first-run wizard.
  // A failed request is simply ignored: the sign-in form is the right screen
  // for every other state, including a server that is still starting.
  useEffect(() => {
    let cancelled = false;
    api
      .get<{ needed: boolean }>("/setup")
      .then((r) => {
        if (!cancelled && r.data.needed) navigate("/setup", { replace: true });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [navigate]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const result = await login(email, password);
      if (result.status === "totp") {
        setTotpToken(result.totpToken);
        setPassword("");
      } else {
        navigate("/");
      }
    } catch (err) {
      // Not every failure here is a failure of the credentials, and saying so
      // is the whole point: this branch used to answer a dead server with
      // "Invalid email or password". The fallback is what shows when the server
      // sent no sentence of its own; `null` means the timeout toast already
      // spoke and a second line here would repeat it. See signInError.ts.
      setError(signInErrorMessage(err, "Invalid email or password"));
    } finally {
      setLoading(false);
    }
  }

  async function handleVerify(e: FormEvent) {
    e.preventDefault();
    if (!totpToken) return;
    setError(null);
    setLoading(true);
    try {
      await verifyTotp(totpToken, code, trustDevice);
      navigate("/");
    } catch (err: any) {
      // The server distinguishes "wrong code", "already used" and "this sign-in
      // has expired", and each one tells the person something different to do.
      // Flattening them into one message is how a correct-but-spent code reads
      // as a broken second factor.
      //
      // Since 2026-08-24 this runs through the same helper as the password
      // step, which adds the case this branch was missing: a dead server or a
      // severed connection also read as "Incorrect code" here.
      const detail = err?.response?.data?.detail;
      setError(signInErrorMessage(err, "Incorrect code"));
      // Only clear what was typed when the SERVER rejected it. After a
      // transport failure the code may still be inside its window, and wiping
      // it makes the person wait for the next rotation to retry something that
      // was never wrong.
      if (err?.response) setCode("");
      // An expired pending token cannot be retried — send them back to the
      // password step rather than leaving them typing codes at a dead form.
      if (err?.response?.status === 401 && typeof detail === "string" && detail.includes("expired")) {
        setTotpToken(null);
      }
    } finally {
      setLoading(false);
    }
  }

  function backToPassword() {
    setTotpToken(null);
    setCode("");
    setUseRecovery(false);
    setError(null);
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-bg p-4">
      <div className="w-full max-w-sm bg-card rounded-xl border border-border p-8 space-y-6">
        <div>
          {/* Follows the theme that is actually on screen (the operator 2026-08-02:
              im Hellmodus erschien hier noch das Dark-Mode-Logo). There is no
              user to ask on this screen, but index.html has already applied the
              cached preference before the first paint, so <html> knows the
              answer — `useAppliedTheme` reads it from there.
              The logo and the line under the title are the INSTALLATION's
              (NI-2, GET /branding, public). A fresh installation has neither
              and shows just the product name. */}
          {logo && (
            <img src={logo} alt={branding.label} className="h-14 w-auto object-contain mb-5" />
          )}
          <h1 className="text-xl font-semibold text-gray-900">{PRODUCT_NAME}</h1>
          {(totpToken || branding.name) && (
            <p className="text-sm text-gray-500 mt-1">
              {totpToken ? "Two-factor authentication" : branding.name}
            </p>
          )}
        </div>

        {!totpToken ? (
          <>
            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Email
                </label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className="w-full bg-card-raised border border-border-strong rounded-lg px-3 py-2 min-h-[44px] text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-accent-500"
                />
              </div>
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Password
                </label>
                <div className="relative">
                  <input
                    type={showPassword ? "text" : "password"}
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="w-full bg-card-raised border border-border-strong rounded-lg px-3 py-2 min-h-[44px] pr-10 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-accent-500"
                  />
                  {/* 49x20 before 23-B, sitting inside the field it belongs to, so
                      both halves of WCAG 2.5.8 failed at once. It cannot simply
                      grow — a 44px-tall control inside a 44px field would cover it
                      — so the height comes from filling the field's own box and the
                      width from a floor. The login screen is the first thing a
                      phone sees, and it was the only route with a tight target
                      left. */}
                  <button
                    type="button"
                    onClick={() => setShowPassword((v) => !v)}
                    aria-pressed={showPassword}
                    className="absolute right-0 inset-y-0 min-w-[44px] px-3 flex items-center justify-center text-xs text-gray-400 hover:text-gray-700 rounded-r-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                  >
                    {showPassword ? "Hide" : "Show"}
                  </button>
                </div>
              </div>

              {error && (
                <p className="text-sm text-red-600 bg-red-50 rounded px-3 py-2">
                  {error}
                </p>
              )}

              <button
                type="submit"
                disabled={loading}
                className="w-full min-h-[44px] bg-accent-fill text-accent-fg rounded-lg py-2 text-sm font-medium hover:bg-accent-fill-hover transition-colors disabled:opacity-50"
              >
                {loading ? "Signing in…" : "Sign in"}
              </button>
            </form>

            <p className="text-center">
              <Link
                to="/forgot-password"
                className="inline-flex items-center justify-center min-h-[44px] px-3 text-xs text-gray-400 hover:text-accent-500 hover:underline"
              >
                Forgot password?
              </Link>
            </p>
          </>
        ) : (
          <form onSubmit={handleVerify} className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                {useRecovery ? "Recovery code" : "Authentication code"}
              </label>
              <input
                // `text` even for the six digits: `number` brings spinners and
                // strips a leading zero on some browsers, and a code that
                // starts with 0 is one in ten.
                type="text"
                required
                autoFocus
                value={code}
                onChange={(e) => setCode(e.target.value)}
                inputMode={useRecovery ? "text" : "numeric"}
                autoComplete={useRecovery ? "off" : "one-time-code"}
                placeholder={useRecovery ? "XXXXX-XXXXX" : "123456"}
                className="w-full bg-card-raised border border-border-strong rounded-lg px-3 py-2 min-h-[44px] text-sm text-gray-900 tracking-widest focus:outline-none focus:ring-2 focus:ring-accent-500"
              />
              <p className="text-xs text-gray-400 mt-1">
                {useRecovery
                  ? // Says "one" first on purpose: the Copy button in the profile
                    // hands over all ten, and pasting that whole list here is the
                    // mistake the first walkthrough actually made.
                    "Enter one code, not the whole list. Each code works once."
                  : "Open your authenticator app and enter the current code."}
              </p>
            </div>

            {/* The checkbox itself is 16px and can't grow without looking wrong,
                so the LABEL carries the touch target — it owns the hit test
                across its whole row. Measured at 375px: 20px tall before this
                floor, which is the WCAG 2.5.8 failure 23-B spent a session
                clearing off every other route. The login screen is the first
                thing a phone sees. */}
            <label className="flex items-center gap-2 min-h-[44px] text-sm text-gray-700 cursor-pointer">
              <input
                type="checkbox"
                checked={trustDevice}
                onChange={(e) => setTrustDevice(e.target.checked)}
                className="h-4 w-4 rounded border-border-strong accent-accent-500"
              />
              Trust this device for 7 days
            </label>

            {error && (
              <p className="text-sm text-red-600 bg-red-50 rounded px-3 py-2">
                {error}
              </p>
            )}

            <button
              type="submit"
              disabled={loading}
              className="w-full min-h-[44px] bg-accent-fill text-accent-fg rounded-lg py-2 text-sm font-medium hover:bg-accent-fill-hover transition-colors disabled:opacity-50"
            >
              {loading ? "Checking…" : "Verify"}
            </button>

            <div className="flex items-center justify-between">
              <button
                type="button"
                onClick={() => {
                  setUseRecovery((v) => !v);
                  setCode("");
                  setError(null);
                }}
                className="inline-flex items-center min-h-[44px] px-1 text-xs text-gray-400 hover:text-accent-500 hover:underline"
              >
                {useRecovery ? "Use your app instead" : "Use a recovery code"}
              </button>
              <button
                type="button"
                onClick={backToPassword}
                className="inline-flex items-center min-h-[44px] px-1 text-xs text-gray-400 hover:text-accent-500 hover:underline"
              >
                Back
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
