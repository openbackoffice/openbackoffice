import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import { formatTime } from "@/lib/datetime";
import type { BalanceItem, SelfContext, SelfLeavePreview } from "@/lib/types";
import Icon from "@/components/Icon";
import OnboardingFlow from "@/components/selfservice/OnboardingFlow";

// Public, UNAUTHENTICATED self-service page (Session 4f magic link). The
// employee gets the /self/{token} URL via WhatsApp/mail, opens it on their
// phone and runs exactly ONE process: file a leave request, or fill their
// annual-review prep. No login, no session — the token in the URL is the
// identity, so this page lives OUTSIDE the auth layout and uses bare axios
// (pattern: KioskPage). Mobile-first on purpose: WhatsApp means phone.

const pub = axios.create({ baseURL: "/api/v1" });

function fmt(d: string | null | undefined): string {
  if (!d) return "—";
  const [y, m, day] = d.split("T")[0].split("-");
  return `${day}.${m}.${y}`;
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-bg flex items-start sm:items-center justify-center p-4 sm:p-6">
      <div className="bg-card rounded-2xl shadow-sm border border-gray-200 w-full max-w-lg p-6 sm:p-8 space-y-5">
        {children}
      </div>
    </div>
  );
}

// One line per purpose, not a ternary chain. Session 26 added the third one, and
// a ternary would have made "onboarding" quietly read as a leave request in all
// three places this page branches on purpose.
const USED_TITLES: Record<string, string> = {
  leave_request: "Your request was submitted",
  review_prep: "Your preparation was submitted",
  onboarding: "Your details were submitted",
};
const FLOW_TITLES: Record<string, string> = {
  leave_request: "Leave request",
  review_prep: "Annual review preparation",
  onboarding: "Your details",
};

function DeadLink({ state, purpose }: { state: string; purpose: string | null }) {
  if (state === "used") {
    return (
      <div className="text-center space-y-3 py-6">
        <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
        <h1 className="text-lg font-semibold text-gray-900">
          {(purpose && USED_TITLES[purpose]) ?? "Your form was submitted"}
        </h1>
        <p className="text-sm text-gray-500">
          This link has done its job and can't be used again. The office will take it from here —
          if you need to submit something else, just ask them for a new link.
        </p>
      </div>
    );
  }
  return (
    <div className="text-center space-y-3 py-6">
      <div className="text-4xl">⏳</div>
      <h1 className="text-lg font-semibold text-gray-900">This link is no longer active</h1>
      <p className="text-sm text-gray-500">
        {state === "expired"
          ? "It has expired — links are only valid for a short time."
          : "It has been deactivated."}{" "}
        Please ask the office for a new one.
      </p>
    </div>
  );
}

// Compact balance tiles — the employee's own numbers, with the same derivation
// transparency as the internal UI (the operator’s requirement), phrased for the owner.
function BalanceStrip({ items }: { items: BalanceItem[] }) {
  const [openId, setOpenId] = useState<number | null>(null);
  const tracked = items.filter((i) => i.accrual_mode !== "untracked");
  if (tracked.length === 0) return null;
  return (
    <div className="space-y-2">
      <p className="text-xs font-semibold text-gray-400 uppercase tracking-wide">Your days</p>
      <div className="grid grid-cols-1 gap-2">
        {tracked.map((item) => (
          <div key={item.leave_type_id} className="border border-gray-200 rounded-lg px-3 py-2">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-sm text-gray-700">{item.name_display}</span>
              <span className="text-sm font-semibold text-gray-900">
                {item.remaining_days ?? "—"} <span className="font-normal text-gray-400 text-xs">days left</span>
              </span>
            </div>
            <button
              onClick={() => setOpenId(openId === item.leave_type_id ? null : item.leave_type_id)}
              className="text-xs text-accent-600 hover:underline"
              aria-expanded={openId === item.leave_type_id}
            >
              {openId === item.leave_type_id ? "Hide" : "How is this calculated?"}
            </button>
            {openId === item.leave_type_id && (
              <div className="mt-1 pt-1 border-t border-gray-100 space-y-0.5">
                {item.accrual_basis === "credit_based" ? (
                  <>
                    <p className="text-xs text-gray-500">
                      Earned by working public holidays/Sundays: {item.entitled_days} day(s)
                      {" · "}taken {item.used_days}
                      {Number(item.credit_expired_days ?? 0) > 0 && <> · expired unused {item.credit_expired_days}</>}
                    </p>
                    {item.next_credit_expiry && (
                      <p className="text-xs text-gray-500">
                        Use it or lose it: your next credit expires {fmt(item.next_credit_expiry)}.
                      </p>
                    )}
                  </>
                ) : (
                  <>
                    {item.cycle_start && item.cycle_end && (
                      <p className="text-xs text-gray-500">Your cycle: {fmt(item.cycle_start)} – {fmt(item.cycle_end)}</p>
                    )}
                    <p className="text-xs text-gray-500">
                      Entitlement {item.entitled_days}
                      {Number(item.carry_over) > 0 && <> + {item.carry_over} carried over</>}
                      {" · "}taken {item.used_days}
                    </p>
                    {item.accrual_basis === "sick_accrual_cap" && (
                      <p className="text-xs text-gray-500">
                        In your first 6 months, sick days build up at 1 day per 26 days worked
                        ({item.days_worked} worked → {item.accrual_cap} day(s) so far).
                      </p>
                    )}
                    {item.accrual_basis === "family_qualifying" && item.available_from && (
                      <p className="text-xs text-gray-500">Available from {fmt(item.available_from)} (after 4 months of employment).</p>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

function LeaveFlow({ token, context, onDone }: {
  token: string;
  context: SelfContext;
  onDone: (receipt: { leave_type_name: string; start_date: string; end_date: string; workdays_count: string }) => void;
}) {
  const leave = context.leave!;
  const [typeId, setTypeId] = useState<number>(leave.types.find((t) => t.code === "annual")?.id ?? leave.types[0]?.id ?? 0);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [halfDay, setHalfDay] = useState(false);
  const [reason, setReason] = useState("");
  const [preview, setPreview] = useState<SelfLeavePreview | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 4h: half days spend fractional time-off credits — lieu-only, single-day.
  const isLieu = leave.types.find((t) => t.id === typeId)?.code === "time_off_in_lieu";
  const effectiveHalfDay = halfDay && isLieu;
  const effectiveEnd = effectiveHalfDay ? start : end;
  const complete = typeId && start && effectiveEnd;

  // Live dry-run (debounced): the same checks the submit runs, so surprises
  // happen while picking dates, not after tapping Send.
  useEffect(() => {
    if (!complete) { setPreview(null); return; }
    let cancelled = false;
    setPreviewing(true);
    const t = setTimeout(async () => {
      try {
        const { data } = await pub.post<SelfLeavePreview>(`/self/${token}/leave-preview`, {
          leave_type_id: typeId, start_date: start, end_date: effectiveEnd,
          half_day: effectiveHalfDay,
        });
        if (!cancelled) setPreview(data);
      } catch {
        if (!cancelled) setPreview(null);
      } finally {
        if (!cancelled) setPreviewing(false);
      }
    }, 400);
    return () => { cancelled = true; clearTimeout(t); };
  }, [token, typeId, start, effectiveEnd, effectiveHalfDay, complete]);

  async function submit() {
    if (!complete) return;
    setSubmitting(true);
    setError(null);
    try {
      const { data } = await pub.post(`/self/${token}/leave-request`, {
        leave_type_id: typeId, start_date: start, end_date: effectiveEnd,
        half_day: effectiveHalfDay, reason: reason.trim() || null,
      });
      onDone(data);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Could not submit — please try again or tell the office.");
    } finally {
      setSubmitting(false);
    }
  }

  const inputCls = "w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-accent-500";

  return (
    <div className="space-y-5">
      <BalanceStrip items={leave.balance.items} />

      {leave.upcoming_requests.length > 0 && (
        <div className="space-y-1.5">
          <p className="text-xs font-semibold text-gray-400 uppercase tracking-wide">Already on the books</p>
          {leave.upcoming_requests.map((r, i) => (
            <p key={i} className="text-xs text-gray-500 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2">
              {r.leave_type_name}: {fmt(r.start_date)} – {fmt(r.end_date)} ({r.status})
            </p>
          ))}
        </div>
      )}

      <div className="space-y-3">
        <p className="text-xs font-semibold text-gray-400 uppercase tracking-wide">New request</p>
        <div>
          <label className="block text-xs text-gray-500 mb-1">Type of leave</label>
          <select value={typeId} onChange={(e) => setTypeId(Number(e.target.value))} className={`${inputCls} bg-card`}>
            {leave.types.map((t) => <option key={t.id} value={t.id}>{t.name_display}</option>)}
          </select>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs text-gray-500 mb-1">First day</label>
            <input type="date" value={start} onChange={(e) => setStart(e.target.value)} className={inputCls} />
          </div>
          <div>
            <label className="block text-xs text-gray-500 mb-1">Last day</label>
            <input
              type="date"
              value={effectiveHalfDay ? start : end}
              disabled={effectiveHalfDay}
              onChange={(e) => setEnd(e.target.value)}
              className={`${inputCls} disabled:bg-gray-50 disabled:text-gray-400`}
            />
          </div>
        </div>
        {isLieu && (
          <label className="flex items-center gap-2 text-xs text-gray-600 cursor-pointer select-none">
            <input type="checkbox" checked={halfDay} onChange={(e) => setHalfDay(e.target.checked)} />
            Half day only (uses 0.5 of your credits)
          </label>
        )}
        <div>
          <label className="block text-xs text-gray-500 mb-1">Reason (optional)</label>
          <textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} className={inputCls}
                    placeholder="Anything the office should know" />
        </div>

        {complete && preview && (
          preview.blocking_error ? (
            <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{preview.blocking_error}</p>
          ) : (
            <div className="text-xs text-gray-600 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 space-y-1">
              <p>This counts as <span className="font-semibold">{preview.workdays_count} working day(s)</span> (weekends and public holidays don't count).</p>
              {preview.peak_season_conflict && (
                <p className="text-amber-700"><Icon name="warning" inline /> These dates fall into a busy season — the office will look extra carefully.</p>
              )}
              {preview.accrual_shortfall_days && (
                <p className="text-amber-700"><Icon name="warning" inline /> Part of this ({preview.accrual_shortfall_days} day(s)) is ahead of what you've built up so far — it can still be approved.</p>
              )}
            </div>
          )
        )}

        {error && <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>}

        <button
          onClick={submit}
          disabled={!complete || submitting || previewing || !!preview?.blocking_error}
          className="w-full bg-accent-fill text-accent-fg text-sm py-3 rounded-lg hover:bg-accent-fill-hover disabled:opacity-40 font-medium"
        >
          {submitting ? "Sending…" : "Send request"}
        </button>
        <p className="text-xs text-gray-400 text-center">
          Your request goes to the office for approval — you'll hear back from them directly.
        </p>
      </div>
    </div>
  );
}

function ReviewFlow({ token, context, onDone }: {
  token: string;
  context: SelfContext;
  onDone: () => void;
}) {
  const review = context.review!;
  const [highlights, setHighlights] = useState(review.employee_highlights ?? "");
  const [lowlights, setLowlights] = useState(review.employee_lowlights ?? "");
  const [general, setGeneral] = useState(review.employee_general ?? "");
  const [busy, setBusy] = useState<null | "save" | "complete">(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fields = useMemo(() => ({
    employee_highlights: highlights.trim() || null,
    employee_lowlights: lowlights.trim() || null,
    employee_general: general.trim() || null,
  }), [highlights, lowlights, general]);

  const call = useCallback(async (mode: "save" | "complete") => {
    setBusy(mode);
    setError(null);
    try {
      if (mode === "save") {
        await pub.patch(`/self/${token}/review-prep`, fields);
        setSavedAt(formatTime(new Date().toISOString()));
      } else {
        await pub.post(`/self/${token}/review-prep/complete`, fields);
        onDone();
      }
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Could not save — please try again or tell the office.");
    } finally {
      setBusy(null);
    }
  }, [token, fields, onDone]);

  const areaCls = "w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-accent-500";

  return (
    <div className="space-y-4">
      <p className="text-sm text-gray-600">
        Your yearly conversation for <span className="font-semibold">{review.year}</span> is coming up.
        Take a moment to jot down your side — it's only shared with your manager once you tap
        "I'm done".
      </p>
      <div>
        <label className="block text-xs text-gray-500 mb-1">What went well this year? (highlights)</label>
        <textarea rows={4} className={areaCls} value={highlights} onChange={(e) => setHighlights(e.target.value)} />
      </div>
      <div>
        <label className="block text-xs text-gray-500 mb-1">What was difficult? (lowlights)</label>
        <textarea rows={4} className={areaCls} value={lowlights} onChange={(e) => setLowlights(e.target.value)} />
      </div>
      <div>
        <label className="block text-xs text-gray-500 mb-1">Anything else you want to talk about?</label>
        <textarea rows={4} className={areaCls} value={general} onChange={(e) => setGeneral(e.target.value)} />
      </div>

      {error && <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>}

      {confirming ? (
        <div className="border border-accent-300 bg-accent-50/40 rounded-lg p-3 space-y-2">
          <p className="text-xs text-gray-600">
            Hand your notes to your manager? After this the link is used up — you can't edit them here anymore.
          </p>
          <div className="flex gap-3">
            <button onClick={() => call("complete")} disabled={busy !== null}
                    className="flex-1 bg-accent-fill text-accent-fg text-sm py-2.5 rounded-lg hover:bg-accent-fill-hover disabled:opacity-40 font-medium">
              {busy === "complete" ? "Sending…" : "Yes, I'm done"}
            </button>
            <button onClick={() => setConfirming(false)} className="text-sm text-gray-400 px-3">Not yet</button>
          </div>
        </div>
      ) : (
        <div className="flex items-center gap-3">
          <button onClick={() => call("save")} disabled={busy !== null}
                  className="flex-1 border border-accent-500 text-accent-600 text-sm py-2.5 rounded-lg hover:bg-accent-50 disabled:opacity-40">
            {busy === "save" ? "Saving…" : "Save draft"}
          </button>
          <button onClick={() => setConfirming(true)} disabled={busy !== null}
                  className="flex-1 bg-accent-fill text-accent-fg text-sm py-2.5 rounded-lg hover:bg-accent-fill-hover disabled:opacity-40 font-medium">
            I'm done
          </button>
        </div>
      )}
      <p className="text-xs text-gray-400 text-center">
        {savedAt ? `Draft saved at ${savedAt} — ` : ""}You can come back to this link until it expires.
      </p>
    </div>
  );
}

export default function SelfServicePage() {
  const { token = "" } = useParams<{ token: string }>();
  const [context, setContext] = useState<SelfContext | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ok" | "invalid" | "error">("loading");
  const [receipt, setReceipt] = useState<{ leave_type_name: string; start_date: string; end_date: string; workdays_count: string } | null>(null);
  const [prepDone, setPrepDone] = useState(false);
  const [onboardingDone, setOnboardingDone] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const { data } = await pub.get<SelfContext>(`/self/${token}`);
        if (!cancelled) { setContext(data); setLoadState("ok"); }
      } catch (err) {
        const status = (err as { response?: { status?: number } })?.response?.status;
        if (!cancelled) setLoadState(status === 404 ? "invalid" : "error");
      }
    })();
    return () => { cancelled = true; };
  }, [token]);

  if (loadState === "loading") {
    return <Shell><p className="text-center text-sm text-gray-400 py-8">Loading…</p></Shell>;
  }
  if (loadState === "invalid") {
    return (
      <Shell>
        <div className="text-center space-y-3 py-6">
          <Icon name="link" className="mx-auto h-10 w-10 text-accent-700" />
          <h1 className="text-lg font-semibold text-gray-900">This link is not valid</h1>
          <p className="text-sm text-gray-500">Please check you copied the whole link, or ask the office for a new one.</p>
        </div>
      </Shell>
    );
  }
  if (loadState === "error" || !context) {
    return (
      <Shell>
        <div className="text-center space-y-3 py-6">
          <Icon name="warning" className="mx-auto h-10 w-10 text-accent-700" />
          <h1 className="text-lg font-semibold text-gray-900">Something went wrong</h1>
          <p className="text-sm text-gray-500">Please try again in a minute, or tell the office.</p>
        </div>
      </Shell>
    );
  }

  if (receipt) {
    return (
      <Shell>
        <div className="text-center space-y-3 py-6">
          <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
          <h1 className="text-lg font-semibold text-gray-900">Request sent</h1>
          <p className="text-sm text-gray-600">
            {receipt.leave_type_name}: {fmt(receipt.start_date)} – {fmt(receipt.end_date)} ({receipt.workdays_count} working day(s))
          </p>
          <p className="text-sm text-gray-500">
            The office has been notified and will get back to you. You can close this page.
          </p>
        </div>
      </Shell>
    );
  }
  if (prepDone) {
    return (
      <Shell>
        <div className="text-center space-y-3 py-6">
          <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
          <h1 className="text-lg font-semibold text-gray-900">Thank you!</h1>
          <p className="text-sm text-gray-500">
            Your notes are with your manager now — you'll discuss them together in the conversation.
            You can close this page.
          </p>
        </div>
      </Shell>
    );
  }

  if (onboardingDone) {
    return (
      <Shell>
        <div className="text-center space-y-3 py-6">
          <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
          <h1 className="text-lg font-semibold text-gray-900">Thank you!</h1>
          <p className="text-sm text-gray-500">
            Your details are with the office. They will print your forms for you to sign
            when you come in. You can close this page.
          </p>
        </div>
      </Shell>
    );
  }

  if (context.state !== "active") {
    return <Shell><DeadLink state={context.state} purpose={context.purpose} /></Shell>;
  }

  // The onboarding wizard is several screens and owns its own layout, so it
  // renders instead of the Shell header rather than inside it.
  if (context.purpose === "onboarding" && context.onboarding) {
    return (
      <OnboardingFlow
        token={token}
        context={context.onboarding}
        companyName={context.company_name}
        expiresAt={context.expires_at}
        onDone={() => setOnboardingDone(true)}
      />
    );
  }

  return (
    <Shell>
      <div>
        <h1 className="text-lg font-semibold text-gray-900">Hi {context.employee_first_name}</h1>
        <p className="text-xs text-gray-400 mt-0.5">
          {context.company_name} · {(context.purpose && FLOW_TITLES[context.purpose]) ?? "Form"} ·
          link valid until {fmt(context.expires_at)}
        </p>
      </div>
      {/* Explicit, not a ternary: a fourth purpose must not silently render the
          review flow the way `onboarding` would have. */}
      {context.purpose === "leave_request" && (
        <LeaveFlow token={token} context={context} onDone={setReceipt} />
      )}
      {context.purpose === "review_prep" && (
        <ReviewFlow token={token} context={context} onDone={() => setPrepDone(true)} />
      )}
    </Shell>
  );
}
