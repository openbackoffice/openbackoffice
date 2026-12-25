import { useState, FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [loading, setLoading] = useState(false);
  const [sent, setSent] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setLoading(true);
    try {
      await api.post("/auth/forgot-password", { email });
    } catch {
      // Backend always returns 200 for this endpoint; a network/5xx failure here
      // still shows the generic message below rather than leaking which emails exist.
    } finally {
      setLoading(false);
      setSent(true);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-bg p-4">
      <div className="w-full max-w-sm bg-card rounded-xl shadow p-8 space-y-6">
        <div>
          <h1 className="text-2xl font-semibold text-gray-900">Forgot password</h1>
          <p className="text-sm text-gray-500 mt-1">
            Enter your email and we'll send you a reset link.
          </p>
        </div>

        {sent ? (
          <p className="text-sm text-gray-700 bg-gray-50 rounded-lg px-3 py-3">
            If that email is registered, a reset link has been sent. Check your inbox.
          </p>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Email</label>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full bg-card-raised border border-border-strong rounded-lg px-3 py-2 text-sm text-gray-900 focus:outline-none focus:ring-2 focus:ring-accent-500"
              />
            </div>
            <button
              type="submit"
              disabled={loading}
              className="w-full bg-accent-fill text-accent-fg rounded-lg py-2 text-sm font-medium hover:bg-accent-fill-hover transition-colors disabled:opacity-50"
            >
              {loading ? "Sending…" : "Send reset link"}
            </button>
          </form>
        )}

        <p className="text-center">
          <Link to="/login" className="text-xs text-gray-400 hover:text-accent-500 hover:underline">
            Back to sign in
          </Link>
        </p>
      </div>
    </div>
  );
}
