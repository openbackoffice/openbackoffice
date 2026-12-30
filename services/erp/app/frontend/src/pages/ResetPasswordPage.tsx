import Icon from "@/components/Icon";
import { useState, FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "@/lib/api";
import { PASSWORD_RULES, passwordMeetsRules } from "@/lib/passwordRules";

export default function ResetPasswordPage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";

  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);

    if (!passwordMeetsRules(newPassword)) {
      setError("Password doesn't meet the requirements below.");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    setLoading(true);
    try {
      await api.post("/auth/reset-password", { token, new_password: newPassword });
      setDone(true);
    } catch (err: any) {
      setError(err?.response?.data?.detail ?? "This reset link is invalid or has expired.");
    } finally {
      setLoading(false);
    }
  }

  if (!token) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-bg p-4">
        <div className="w-full max-w-sm bg-card rounded-xl shadow p-8 space-y-4 text-center">
          <h1 className="text-lg font-semibold text-gray-900">Invalid link</h1>
          <p className="text-sm text-gray-500">
            This reset link is missing its token. Request a new one below.
          </p>
          <Link to="/forgot-password" className="text-sm text-accent-500 hover:underline">
            Request a new link
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-bg p-4">
      <div className="w-full max-w-sm bg-card rounded-xl shadow p-8 space-y-6">
        <div>
          <h1 className="text-2xl font-semibold text-gray-900">Reset password</h1>
          <p className="text-sm text-gray-500 mt-1">Choose a new password for your account.</p>
        </div>

        {done ? (
          <div className="space-y-4">
            <p className="text-sm text-emerald-700 bg-emerald-50 rounded-lg px-3 py-3">
              Your password has been reset. You've been signed out everywhere — sign in with your new password.
            </p>
            <Link
              to="/login"
              className="block text-center w-full bg-accent-fill text-accent-fg rounded-lg py-2 text-sm font-medium hover:bg-accent-fill-hover transition-colors"
            >
              Go to sign in
            </Link>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">New password</label>
              <input
                type="password"
                required
                autoComplete="new-password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="w-full bg-card-raised border border-border-strong rounded-lg px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-accent-500"
              />
              {newPassword && (
                <div className="mt-1.5 space-y-0.5">
                  {PASSWORD_RULES.map((r) => (
                    <p
                      key={r.label}
                      className={`text-xs ${r.test(newPassword) ? "text-emerald-600" : "text-gray-400"}`}
                    >
                      <Icon name="check" inline className={r.test(newPassword) ? "" : "opacity-25"} label={r.test(newPassword) ? "Met" : "Not met yet"} /> {r.label}
                    </p>
                  ))}
                </div>
              )}
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Confirm new password</label>
              <input
                type="password"
                required
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                className="w-full bg-card-raised border border-border-strong rounded-lg px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-accent-500"
              />
            </div>

            {error && <p className="text-sm text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>}

            <button
              type="submit"
              disabled={loading}
              className="w-full bg-accent-fill text-accent-fg rounded-lg py-2 text-sm font-medium hover:bg-accent-fill-hover transition-colors disabled:opacity-50"
            >
              {loading ? "Resetting…" : "Reset password"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
