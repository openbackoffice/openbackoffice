import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import type { ApiTokenCreated, ApiTokenRow, UserAdmin } from "@/lib/types";
import { Badge, Button, EmptyState, Field, Input, Select } from "@/components/ui";
import { SCOPES, scopeBadge } from "@/lib/tokenScopes";
import { appLocale } from "@/lib/regional";
import { useInstanceBranding } from "@/lib/useInstanceBranding";

/** Long-lived tokens for the the bot Telegram bot (Session 20, scopes in 27).
 *
 *  A token acts AS the user it names — the bot maps a Telegram ID to the right
 *  token, which is how "/tasks" can answer with that person's own tasks. Both
 *  facts are on the screen rather than in a doc, because a credential that reads
 *  someone's private tasks should not be issued from a form that keeps quiet
 *  about it. Session 27 added the same duty for the second scope: the form says
 *  exactly what "propose" opens, because "can write a little" is the kind of
 *  phrase a reader fills in generously.
 */

// What each scope may do, and how an existing one is labelled, both live in
// `@/lib/tokenScopes` since SO-2 Teil C — see that file for what went wrong
// when the list sat inline here.

export default function ApiTokensSection() {
  const qc = useQueryClient();
  const { assistantName } = useInstanceBranding();
  const [userId, setUserId] = useState("");
  const [scope, setScope] = useState("read");
  const [label, setLabel] = useState("");
  const [issued, setIssued] = useState<ApiTokenCreated | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // FB9-2. The backend has carried `include_revoked` since Session 20 and no
  // screen ever asked for it — a revoked token simply vanished. That is more
  // than cosmetics since 27-A: `agent_suggestions.created_by_token_id` exists
  // precisely so "what did that thing do?" stays answerable after an incident,
  // and a row you cannot find is a foreign key pointing at nothing you can see.
  const [showRevoked, setShowRevoked] = useState(false);

  const { data: tokens = [], isLoading } = useQuery<ApiTokenRow[]>({
    queryKey: ["api-tokens", { showRevoked }],
    queryFn: () =>
      api
        .get("/api-tokens", { params: showRevoked ? { include_revoked: true } : {} })
        .then((r) => r.data),
  });

  const { data: users = [] } = useQuery<UserAdmin[]>({
    queryKey: ["users"],
    queryFn: () => api.get("/users").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  const create = useMutation({
    mutationFn: () =>
      api
        .post("/api-tokens", { user_id: Number(userId), label: label.trim(), scope })
        .then((r) => r.data as ApiTokenCreated),
    onSuccess: (data) => {
      setIssued(data);
      setCopied(false);
      setLabel("");
      setUserId("");
      setScope("read");
      setError(null);
      qc.invalidateQueries({ queryKey: ["api-tokens"] });
    },
    onError: (err) =>
      setError(
        axios.isAxiosError(err)
          ? err.response?.data?.detail ?? "Could not create the token."
          : "Could not create the token.",
      ),
  });

  const revoke = useMutation({
    mutationFn: (id: number) => api.post(`/api-tokens/${id}/revoke`).then((r) => r.data),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["api-tokens"] }),
  });

  async function copyToken() {
    if (!issued) return;
    await navigator.clipboard.writeText(issued.token);
    setCopied(true);
  }

  const activeUsers = users.filter((u) => u.is_active);

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-base font-medium text-gray-900">API access ({assistantName} bot)</h3>
        {/* ⚠️ This paragraph said "It can never change an existing record,
            whatever rights the account holds" until SO-2 Teil C, and that
            sentence stopped being true the day `publish` shipped — a token with
            it turns a planned publication row into a published or failed one.
            A screen that vouches for a guarantee the system no longer gives is
            worse than one that says nothing, so what each scope may do now
            comes from the scope list itself (the hint under the selector)
            rather than from a blanket claim up here. */}
        <p className="text-xs text-gray-500 mt-1">
          Tokens for the Telegram bot. A token acts as the person it belongs to, so it reads that
          person's own tasks, including private ones. What it may WRITE is decided entirely by its
          scope, never by the account's rights: each scope opens a fixed, named path and nothing
          else. Pick one below and read what it says before issuing it. Paste the token into
          the bot's secrets file on the server.
        </p>
      </div>

      {issued && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-3 space-y-2">
          <p className="text-xs text-amber-800 font-medium">
            Copy this token now. It is shown once and cannot be recovered.
          </p>
          <div className="flex items-center gap-2">
            <code className="flex-1 min-w-0 truncate text-xs bg-card-raised border border-border rounded px-2 py-1.5 text-gray-900">
              {issued.token}
            </code>
            <Button size="sm" onClick={copyToken}>
              {copied ? "Copied" : "Copy"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setIssued(null)}>
              Done
            </Button>
          </div>
          <p className="text-xs text-amber-700">
            For {issued.user_name} · {issued.label}
          </p>
        </div>
      )}

      {error && <p className="text-xs text-red-600 bg-red-50 rounded-lg px-3 py-2">{error}</p>}

      <div className="space-y-3 max-w-lg border-t border-border pt-4">
        <Field label="Acts as">
          <Select value={userId} onChange={(e) => setUserId(e.target.value)}>
            <option value="">Select a user…</option>
            {activeUsers.map((u) => (
              <option key={u.id} value={u.id}>
                {u.name} ({u.email})
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="What it may do"
          hint={SCOPES.find((s) => s.value === scope)?.hint}
        >
          <Select value={scope} onChange={(e) => setScope(e.target.value)}>
            {SCOPES.map((s) => (
              <option key={s.value} value={s.value}>
                {s.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Label" hint={`What holds this token, e.g. “${assistantName} Telegram”.`}>
          <Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={`${assistantName} Telegram`} />
        </Field>
        <div className="flex justify-end">
          <Button
            variant="primary"
            onClick={() => create.mutate()}
            disabled={create.isPending || !userId || !label.trim()}
          >
            {create.isPending ? "Creating…" : "Create token"}
          </Button>
        </div>
      </div>

      <div className="border-t border-border pt-4 space-y-2">
        {/* FB9-2: revoked tokens stay findable. A checkbox rather than a tab,
            because the revoked ones are an occasional forensic view, not a
            second list somebody works in. */}
        <label className="flex items-center gap-2 text-xs text-gray-500 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={showRevoked}
            onChange={(e) => setShowRevoked(e.target.checked)}
            className="accent-accent-500"
          />
          Show revoked tokens
        </label>
        {isLoading ? (
          <p className="text-xs text-gray-400">Loading…</p>
        ) : tokens.length === 0 ? (
          <EmptyState
            compact
            title={showRevoked ? "No tokens at all yet." : "No active tokens."}
            hint="A token lets the Telegram bot act on your behalf, within its scope."
          />
        ) : (
          <ul className="space-y-2">
            {tokens.map((t) => (
              <li
                key={t.id}
                className="flex items-center justify-between gap-3 py-2 border-b border-border last:border-0"
              >
                <div className="min-w-0">
                  <p
                    className={`text-sm truncate ${
                      t.state === "revoked" ? "text-gray-400 line-through" : "text-gray-900"
                    }`}
                  >
                    {t.label}
                  </p>
                  <p className="text-xs text-gray-400 truncate">
                    {t.user_name} ·{" "}
                    {t.last_used_at ? `last used ${formatDateTime(t.last_used_at)}` : "never used"}
                  </p>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  {/* The scope is the one thing about an existing token that
                      decides what it can do, so the list states it rather than
                      assuming every token is the old kind.

                      ⚠️ This was a ternary on `propose` until SO-2 Teil C, which
                      meant every OTHER value rendered as "read only" — and the
                      scope that shipped that day was the one that writes a
                      domain row. `scopeBadge` cannot fall through to a
                      reassuring label any more. */}
                  {(() => {
                    const badge = scopeBadge(t.scope);
                    return <Badge tone={badge.tone}>{badge.label}</Badge>;
                  })()}
                  {t.state === "revoked" ? (
                    // The date, not just the fact: "revoked" without a when is
                    // half an answer in exactly the situation this exists for.
                    <Badge tone="danger" title={t.revoked_at ? formatDateTime(t.revoked_at) : undefined}>
                      revoked{t.revoked_at ? ` ${new Date(t.revoked_at).toLocaleDateString(appLocale())}` : ""}
                    </Badge>
                  ) : (
                    <Button
                      size="sm"
                      variant="danger-ghost"
                      onClick={() => revoke.mutate(t.id)}
                      disabled={revoke.isPending}
                    >
                      Revoke
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
