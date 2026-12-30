import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { StaffAccessTokenCreated, StaffAccessTokenInfo, TokenPurpose } from "@/lib/types";
import Icon from "@/components/Icon";
import { Badge, Button, Select } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { formatDate } from "@/lib/staffFormat";

// Self-service magic links (Session 4f): mint a link here, send it yourself via
// WhatsApp/mail (no auto-mail to employees — deliberate), watch/revoke it. The
// plaintext link exists exactly once, in the creation response — the backend
// stores only a hash, so it can never be shown again, only replaced.

const VALIDITY_CHOICES = [
  { hours: 24, label: "1 day" },
  { hours: 48, label: "2 days" },
  { hours: 168, label: "7 days" },
];

const STATE_TONES: Record<string, "success" | "neutral" | "warning" | "danger"> = {
  active: "success",
  used: "neutral",
  expired: "warning",
  revoked: "danger",
};

export default function SelfServiceLinks({ employeeId, purpose, reviewId, disabled }: {
  employeeId: number;
  purpose: TokenPurpose;
  /** Required for review_prep — the link is pinned to one review. */
  reviewId?: number;
  disabled?: boolean;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const [expanded, setExpanded] = useState(false);
  const [hours, setHours] = useState(48);
  const [creating, setCreating] = useState(false);
  const [freshLink, setFreshLink] = useState<StaffAccessTokenCreated | null>(null);
  // Onboarding only: pinned onto the link at creation, because there is no role
  // master to derive it from — `position` is free text.
  const [withCheck, setWithCheck] = useState(false);

  const tokensKey = ["staff-access-tokens", employeeId, purpose, reviewId ?? null];
  const { data: tokens = [] } = useQuery<StaffAccessTokenInfo[]>({
    queryKey: tokensKey,
    queryFn: () =>
      api.get(`/staff/employees/${employeeId}/access-tokens`, { params: { purpose } })
        .then((r) => r.data),
    enabled: expanded,
  });
  // review_prep tokens are pinned per review; only show this card's.
  const relevant = purpose === "review_prep"
    ? tokens.filter((t) => t.annual_review_id === reviewId)
    : tokens;

  async function create() {
    setCreating(true);
    try {
      const { data } = await api.post<StaffAccessTokenCreated>(
        `/staff/employees/${employeeId}/access-tokens`,
        {
          purpose,
          expires_hours: hours,
          ...(purpose === "review_prep" ? { review_id: reviewId } : {}),
          ...(purpose === "onboarding" ? { include_competency_check: withCheck } : {}),
        },
      );
      setFreshLink(data);
      qc.invalidateQueries({ queryKey: tokensKey });
      // The onboarding card above shows the submission's state, and minting can
      // create or re-point it.
      if (purpose === "onboarding") {
        qc.invalidateQueries({ queryKey: ["onboarding-status", employeeId] });
      }
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not create the link.", "error");
    } finally {
      setCreating(false);
    }
  }

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      toast("Link copied; send it via WhatsApp or mail.");
    } catch {
      toast("Could not copy; select and copy the link text manually.", "error");
    }
  }

  async function revoke(id: number) {
    try {
      await api.post(`/staff/access-tokens/${id}/revoke`);
      qc.invalidateQueries({ queryKey: tokensKey });
      if (freshLink?.id === id) setFreshLink(null);
      toast("Link revoked.");
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not revoke the link.", "error");
    }
  }

  const LABELS: Record<TokenPurpose, string> = {
    leave_request: "Self-service link (leave request)",
    review_prep: "Self-service prep link",
    onboarding: "Onboarding link",
  };
  const DESCRIPTIONS: Record<TokenPurpose, string> = {
    leave_request:
      "The employee opens the link on their phone (no login) and files the request themselves. It lands in the approval queue as usual.",
    review_prep:
      "The employee opens the link on their phone (no login) and fills in their own preparation for this review. Finishing releases it to the manager side.",
    onboarding:
      "The new employee opens the link on their phone (no login) and completes their own details, with photos of their documents. Nothing is written to this record: you transfer what you want, field by field, once they submit.",
  };
  const label = LABELS[purpose];

  return (
    <div className="border border-dashed border-gray-300 rounded-lg px-3 py-2 bg-gray-50/50">
      <button
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center justify-between text-left"
        aria-expanded={expanded}
      >
        <span className="text-xs font-medium text-gray-600"><Icon name="link" inline /> {label}</span>
        <span className="text-gray-400 text-xs">{expanded ? <Icon name="up" inline /> : <Icon name="down" inline />}</span>
      </button>

      {expanded && (
        <div className="pt-2 space-y-2">
          <p className="text-xs text-gray-500">
            {DESCRIPTIONS[purpose]}
            {" "}The final submission uses the link up; you send it yourself (WhatsApp/mail).
          </p>

          {freshLink ? (
            <div className="border border-emerald-200 bg-emerald-50 rounded-lg p-2.5 space-y-1.5">
              <p className="text-xs font-medium text-emerald-900">
                Link created, valid until {formatDate(freshLink.expires_at)}. Copy it NOW: it cannot be shown again.
              </p>
              <p className="text-xs text-emerald-800 break-all font-mono bg-card/60 rounded px-1.5 py-1">{freshLink.url}</p>
              <div className="flex gap-3">
                <button onClick={() => copy(freshLink.url)} className="text-xs font-medium text-emerald-700 hover:underline">Copy link</button>
                <button onClick={() => setFreshLink(null)} className="text-xs text-gray-400 hover:text-gray-600">Done</button>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              {purpose === "onboarding" && (
                <label className="flex items-start gap-2 text-xs text-gray-500">
                  <input
                    type="checkbox"
                    checked={withCheck}
                    onChange={(e) => setWithCheck(e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    Include a skills check (short reading, numeracy and writing tasks
                    drawn from the job).{" "}
                    <span className="text-gray-400">
                      Decided per link, not per role. The result is one data point for the
                      conversation, never an automatic decision.
                    </span>
                  </span>
                </label>
              )}
              <div className="flex items-center gap-2 flex-wrap">
                <Select dense value={hours} onChange={(e) => setHours(Number(e.target.value))}>
                  {VALIDITY_CHOICES.map((v) => <option key={v.hours} value={v.hours}>Valid {v.label}</option>)}
                </Select>
                <Button variant="primary" size="sm" onClick={create} disabled={creating || disabled}>
                  {creating ? "Creating…" : "Create link"}
                </Button>
                {disabled && <span className="text-xs text-gray-400">Employee is inactive.</span>}
              </div>
            </div>
          )}

          {relevant.length > 0 && (
            <ul className="space-y-1">
              {relevant.map((t) => (
                <li key={t.id} className="flex items-center gap-2 text-xs text-gray-500">
                  <Badge tone={STATE_TONES[t.state] ?? "neutral"}>{t.state}</Badge>
                  <span>created {formatDate(t.created_at)}</span>
                  <span>· expires {formatDate(t.expires_at)}</span>
                  {t.include_competency_check && <span>· with skills check</span>}
                  {t.used_at && <span>· used {formatDate(t.used_at)}</span>}
                  {t.state === "active" && (
                    <Button variant="danger-ghost" size="sm" className="ml-auto" onClick={() => revoke(t.id)}>
                      Revoke
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
