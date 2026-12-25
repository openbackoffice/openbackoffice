import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { Badge, Button, Input } from "@/components/ui";

/**
 * Two-factor authentication, Settings → Profile → Security (SEC-2FA).
 *
 * Voluntary for everyone, admins included (the operator 2026-08-07). Three things
 * about this screen are deliberate rather than incidental:
 *
 *  - **The recovery codes are shown exactly once.** The server stores digests,
 *    so this panel is the only moment they exist in readable form. The dialog
 *    therefore refuses to close itself; the user dismisses it after saving them.
 *  - **Every change asks for the password**, including switching it ON. The
 *    access token lives in localStorage, so without that a hijacked page could
 *    arm somebody else's second factor and lock them out of their own account.
 *  - **There is no admin equivalent of this panel anywhere.** The way back into
 *    a locked-out account is break-glass on the box (docs/recovery.md).
 */

interface TotpStatus {
  enabled: boolean;
  enabled_at: string | null;
  recovery_codes_remaining: number;
  trusted_devices: number;
}

type Stage = "idle" | "password" | "verify" | "codes" | "disable" | "regenerate";

export default function TwoFactorSection() {
  const { refreshUser } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();

  const { data: status } = useQuery({
    queryKey: ["totp-status"],
    queryFn: async () => (await api.get<TotpStatus>("/auth/totp/status")).data,
  });

  const [stage, setStage] = useState<Stage>("idle");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [setupData, setSetupData] = useState<{
    secret: string;
    qr_svg: string;
  } | null>(null);
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);

  function reset() {
    setStage("idle");
    setPassword("");
    setCode("");
    setError(null);
    setSetupData(null);
    setRecoveryCodes(null);
  }

  function failWith(err: any, fallback: string) {
    const detail = err?.response?.data?.detail;
    setError(typeof detail === "string" ? detail : fallback);
  }

  async function startSetup() {
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.post("/auth/totp/setup", { password });
      setSetupData({ secret: data.secret, qr_svg: data.qr_svg });
      setStage("verify");
      setPassword((p) => p); // kept: `enable` needs it again
    } catch (err) {
      failWith(err, "Could not start the setup.");
    } finally {
      setBusy(false);
    }
  }

  async function confirmEnable() {
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.post("/auth/totp/enable", { password, code });
      setRecoveryCodes(data.codes);
      setStage("codes");
      setPassword("");
      setCode("");
      await Promise.all([qc.invalidateQueries({ queryKey: ["totp-status"] }), refreshUser()]);
    } catch (err) {
      failWith(err, "That code is not correct.");
    } finally {
      setBusy(false);
    }
  }

  async function confirmDisable() {
    setBusy(true);
    setError(null);
    try {
      await api.post("/auth/totp/disable", { password, code });
      toast("Two-factor authentication is off.");
      reset();
      await Promise.all([qc.invalidateQueries({ queryKey: ["totp-status"] }), refreshUser()]);
    } catch (err) {
      failWith(err, "Could not turn it off.");
    } finally {
      setBusy(false);
    }
  }

  async function confirmRegenerate() {
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.post("/auth/totp/recovery-codes", { password, code });
      setRecoveryCodes(data.codes);
      setStage("codes");
      setPassword("");
      setCode("");
      await qc.invalidateQueries({ queryKey: ["totp-status"] });
    } catch (err) {
      failWith(err, "Could not create new codes.");
    } finally {
      setBusy(false);
    }
  }

  async function forgetDevices() {
    try {
      await api.delete("/auth/totp/trusted-devices");
      toast("Every device will ask for a code again.");
      await qc.invalidateQueries({ queryKey: ["totp-status"] });
    } catch {
      toast("Could not clear the trusted devices.", "error");
    }
  }

  function copyCodes() {
    if (!recoveryCodes) return;
    navigator.clipboard
      .writeText(recoveryCodes.join("\n"))
      .then(() => toast("Recovery codes copied."))
      .catch(() => toast("Could not copy. Write them down instead.", "error"));
  }

  const enabled = status?.enabled ?? false;

  return (
    <div className="pt-4 mt-4 border-t border-border">
      <div className="flex items-center justify-between gap-3 mb-2">
        <div className="flex items-center gap-2">
          <h4 className="text-sm font-medium text-gray-900">
            Two-factor authentication
          </h4>
          {enabled ? (
            <Badge tone="success">On</Badge>
          ) : (
            <Badge tone="neutral">Off</Badge>
          )}
        </div>
        {stage === "idle" && (
          <button
            onClick={() => setStage(enabled ? "disable" : "password")}
            /* Same shape and the same touch floor as "Change password" above —
               they sit in matching header rows, so they get the same treatment.
               `-my-3` keeps the row from growing. */
            className="inline-flex items-center min-h-[44px] -my-3 px-1 text-xs text-accent-500 hover:underline font-medium"
          >
            {enabled ? "Turn off" : "Set up"}
          </button>
        )}
      </div>

      {stage === "idle" && (
        <>
          <p className="text-xs text-gray-400">
            {enabled
              ? "Signing in asks for a code from your authenticator app."
              : "Ask for a code from an authenticator app when signing in. Optional, and off by default."}
          </p>
          {enabled && status && (
            <div className="mt-3 space-y-2">
              <p className="text-xs text-gray-500">
                {status.recovery_codes_remaining} recovery{" "}
                {status.recovery_codes_remaining === 1 ? "code" : "codes"} left.
                {status.trusted_devices > 0 &&
                  ` ${status.trusted_devices} trusted ${
                    status.trusted_devices === 1 ? "device" : "devices"
                  }.`}
              </p>
              {status.recovery_codes_remaining <= 2 && (
                <p className="text-xs text-amber-700 bg-amber-50 rounded px-3 py-2">
                  Few recovery codes left. Create a new set while you can still
                  sign in, not after.
                </p>
              )}
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="ghost" onClick={() => setStage("regenerate")}>
                  New recovery codes
                </Button>
                {status.trusted_devices > 0 && (
                  <Button size="sm" variant="ghost" onClick={forgetDevices}>
                    Forget trusted devices
                  </Button>
                )}
              </div>
            </div>
          )}
        </>
      )}

      {/* Step 1 of setup: prove it is really this person at the keyboard. */}
      {stage === "password" && (
        <div className="space-y-3 pt-2">
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              Your password
            </label>
            <Input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          {error && (
            <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>
          )}
          <div className="flex items-center justify-end gap-2">
            <Button variant="ghost" onClick={reset}>
              Cancel
            </Button>
            <Button variant="primary" disabled={busy || !password} onClick={startSetup}>
              {busy ? "Working…" : "Continue"}
            </Button>
          </div>
        </div>
      )}

      {/* Step 2: scan, then prove the app really produces our codes BEFORE
          anything is switched on. Without this gate the first typo locks the
          owner out and only break-glass gets them back. */}
      {stage === "verify" && setupData && (
        <div className="space-y-3 pt-2">
          <p className="text-xs text-gray-500">
            Scan this with your authenticator app, then enter the code it shows.
          </p>
          <div
            className="bg-white rounded-lg p-3 w-fit"
            /* The QR is a server-rendered SVG. It needs a white ground in both
               themes to stay scannable, so this is one of the few places that
               names a fixed colour on purpose. */
            dangerouslySetInnerHTML={{ __html: setupData.qr_svg }}
          />
          <details className="text-xs text-gray-400">
            <summary className="cursor-pointer hover:text-gray-700">
              Cannot scan it?
            </summary>
            <p className="mt-1 text-gray-500">
              Enter this key by hand:{" "}
              <code className="text-gray-900 break-all">{setupData.secret}</code>
            </p>
          </details>
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              Code from the app
            </label>
            <Input
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </div>
          {error && (
            <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>
          )}
          <div className="flex items-center justify-end gap-2">
            <Button variant="ghost" onClick={reset}>
              Cancel
            </Button>
            <Button variant="primary" disabled={busy || !code} onClick={confirmEnable}>
              {busy ? "Checking…" : "Turn on"}
            </Button>
          </div>
        </div>
      )}

      {/* The one moment these strings exist in readable form. */}
      {stage === "codes" && recoveryCodes && (
        <div className="space-y-3 pt-2">
          <p className="text-xs text-amber-700 bg-amber-50 rounded px-3 py-2">
            Save these recovery codes now. They are shown once and never again.
            Each one signs you in when your phone is not available, and each one
            works only once. When you need one, enter a single code, not the
            whole list.
          </p>
          <ul className="grid grid-cols-2 gap-x-4 gap-y-1 bg-card-raised rounded-lg border border-border p-3">
            {recoveryCodes.map((c) => (
              <li key={c} className="text-sm font-mono text-gray-900">
                {c}
              </li>
            ))}
          </ul>
          <div className="flex items-center justify-end gap-2">
            {/* Names what it actually does. Labelled just "Copy" it read as
                "copy a code", and the whole list ended up pasted into the login
                field — the first walkthrough's only failure. */}
            <Button variant="ghost" onClick={copyCodes}>
              Copy all {recoveryCodes.length}
            </Button>
            <Button variant="primary" onClick={reset}>
              I have saved them
            </Button>
          </div>
        </div>
      )}

      {(stage === "disable" || stage === "regenerate") && (
        <div className="space-y-3 pt-2">
          <p className="text-xs text-gray-500">
            {stage === "disable"
              ? "Turning it off needs your password and a current code."
              : "A new set retires the old one. Any codes you printed before stop working."}
          </p>
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              Your password
            </label>
            <Input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              Code from the app, or a recovery code
            </label>
            <Input
              type="text"
              autoComplete="one-time-code"
              placeholder="123456"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </div>
          {error && (
            <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>
          )}
          <div className="flex items-center justify-end gap-2">
            <Button variant="ghost" onClick={reset}>
              Cancel
            </Button>
            <Button
              variant={stage === "disable" ? "danger" : "primary"}
              disabled={busy || !password || !code}
              onClick={stage === "disable" ? confirmDisable : confirmRegenerate}
            >
              {busy
                ? "Working…"
                : stage === "disable"
                  ? "Turn off"
                  : "Create new codes"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
