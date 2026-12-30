import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { AnnualReview, Employee, SkillAcquired } from "@/lib/types";
import { RATING_SCALE, RATING_LABELS } from "@/lib/types";
import Icon from "@/components/Icon";
import { Badge, Button, EmptyState, Eyebrow, Field, Input, Select, Textarea } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import { fetchBlob, formatDate } from "@/lib/staffFormat";
import SkillsEditor from "@/components/staff/SkillsEditor";
import SelfServiceLinks from "@/components/staff/SelfServiceLinks";
import OneDriveLinkField from "@/components/OneDriveLinkField";

// Annual review ("Jahresgespräch", Session 4b): both sides prepare notes
// independently, release them to each other, then complete in person. The
// employee side arrives via the 4f magic link or is entered on-behalf.
// Since 4g the release gate is real: the backend withholds an open review's
// un-released employee side (employee_input_withheld), and this tab shows a
// covered card instead — revealing it for on-behalf entry is a deliberate
// click, not a side effect of opening the tab. Completion is the only path
// that carries leave days into the next cycle.

function PrepColumn({ side, review, onSave, saving }: {
  side: "employee" | "manager";
  review: AnnualReview;
  onSave: (fields: Record<string, string | boolean | null>) => Promise<void>;
  saving: boolean;
}) {
  const [highlights, setHighlights] = useState(review[`${side}_highlights`] ?? "");
  const [lowlights, setLowlights] = useState(review[`${side}_lowlights`] ?? "");
  const [general, setGeneral] = useState(review[`${side}_general`] ?? "");
  // Punctuality/reliability are the EMPLOYER's assessment (D9), so they live on the
  // manager side only. This is the single place they get entered — the Proof of Work
  // Certificate reads them from here.
  const [punctuality, setPunctuality] = useState(review.punctuality ?? "");
  const [reliability, setReliability] = useState(review.reliability ?? "");
  const [ratingNote, setRatingNote] = useState(review.rating_note ?? "");
  const released = review[`${side}_input_released`];

  const fields = (): Record<string, string | null> => ({
    [`${side}_highlights`]: highlights || null,
    [`${side}_lowlights`]: lowlights || null,
    [`${side}_general`]: general || null,
    ...(side === "manager"
      ? {
          punctuality: punctuality || null,
          reliability: reliability || null,
          rating_note: ratingNote || null,
        }
      : {}),
  });

  const label = side === "employee" ? "Employee side (entered on-behalf)" : "Manager side";

  return (
    <div className="border border-gray-200 rounded-lg p-4 space-y-3 bg-card">
      <div className="flex items-center justify-between">
        <Eyebrow>{label}</Eyebrow>
        {released && <Badge tone="success">Released</Badge>}
      </div>
      <Field label="Highlights">
        <Textarea rows={2} value={highlights} onChange={(e) => setHighlights(e.target.value)} />
      </Field>
      <Field label="Lowlights">
        <Textarea rows={2} value={lowlights} onChange={(e) => setLowlights(e.target.value)} />
      </Field>
      <Field label="General">
        <Textarea rows={2} value={general} onChange={(e) => setGeneral(e.target.value)} />
      </Field>
      {side === "manager" && (
        <div className="pt-2 border-t border-gray-100 mt-2 space-y-3">
          <p className="text-xs text-gray-400">
            Assessment, used on the Proof of Work Certificate. Discussed in the conversation.
          </p>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Punctuality">
              <Select value={punctuality} onChange={(e) => setPunctuality(e.target.value)}>
                <option value="">(not set)</option>
                {RATING_SCALE.map((r) => <option key={r} value={r}>{RATING_LABELS[r]}</option>)}
              </Select>
            </Field>
            <Field label="Reliability">
              <Select value={reliability} onChange={(e) => setReliability(e.target.value)}>
                <option value="">(not set)</option>
                {RATING_SCALE.map((r) => <option key={r} value={r}>{RATING_LABELS[r]}</option>)}
              </Select>
            </Field>
          </div>
          <Field label="Rating note (optional)">
            <Textarea rows={2} value={ratingNote} onChange={(e) => setRatingNote(e.target.value)} />
          </Field>
        </div>
      )}
      <div className="flex items-center justify-end gap-3 pt-1">
        <button
          // Release must SAVE the current text too, not only flip the flag — otherwise
          // typing then clicking Release (without Save first) loses the text. That was
          // the reported data-loss bug.
          onClick={() => onSave({ ...fields(), [`${side}_input_released`]: !released })}
          disabled={saving}
          className="text-xs text-gray-500 hover:text-accent-600"
        >
          {/* The two releases open different doors (the operator’s 2026-07-19 question):
              the employee side unlocks HERE (the authed UI is the employer view),
              the manager side has no online counterpart to unlock — employees hold
              no logins and a used prep link is dead (D14). Releasing it governs
              the printed review sheet only, so the label must say that; an online
              employee view would arrive with session 9 logins. */}
          {released
            ? "Un-release"
            : side === "employee"
              ? "Save & release to employer"
              : "Save & release onto the review sheet"}
        </button>
        <Button variant="primary" size="sm" onClick={() => onSave(fields())} disabled={saving}>
          Save
        </Button>
      </div>
      {side === "manager" && !released && (
        <p className="text-xs text-gray-400">
          Releasing prints this side on the review PDF for the conversation; there is no
          online employee view to unlock (staff have no logins; the prep link is one-time).
        </p>
      )}
    </div>
  );
}

// The employee side while it is withheld by the release gate. Two ways in:
// the magic link (rendered above this card), or a deliberate reveal for
// on-behalf entry. The reveal is per-card local state — collapsing the card
// or reloading covers the side again.
function CoveredEmployeePrep({ review, onRefresh }: {
  review: AnnualReview;
  onRefresh: () => void;
}) {
  const [revealed, setRevealed] = useState(false);

  if (!revealed) {
    return (
      <div className="border border-dashed border-gray-300 rounded-lg p-4 bg-gray-50 space-y-2">
        <div className="flex items-center justify-between">
          <Eyebrow>Employee side, hidden until released</Eyebrow>
          <Badge tone="neutral">Not released</Badge>
        </div>
        <p className="text-xs text-gray-500">
          The employee prepares via the magic link above; completing it releases their
          side here. It stays out of sight until then, so the employer side is written
          unanchored; that is the point of the two-step design.
        </p>
        <button
          onClick={() => setRevealed(true)}
          className="text-xs text-accent-600 font-medium hover:underline"
        >
          Reveal &amp; enter on-behalf…
        </button>
      </div>
    );
  }
  return <RevealedEmployeePrep review={review} onRefresh={onRefresh} />;
}

function RevealedEmployeePrep({ review, onRefresh }: {
  review: AnnualReview;
  onRefresh: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [saving, setSaving] = useState(false);

  // The un-released side is fetched only on this explicit path — the list
  // query stays gated, so the notes never ride along in its responses.
  const { data: revealed, isLoading } = useQuery<AnnualReview>({
    queryKey: ["review-revealed", review.id],
    queryFn: () =>
      api.get(`/staff/reviews/${review.id}?reveal_employee=true`).then((r) => r.data),
  });

  async function patch(fields: Record<string, string | boolean | null>) {
    setSaving(true);
    try {
      await api.patch(`/staff/reviews/${review.id}?reveal_employee=true`, fields);
      qc.invalidateQueries({ queryKey: ["review-revealed", review.id] });
      onRefresh();
      toast("Saved.");
    } catch {
      toast("Could not save.", "error");
    } finally {
      setSaving(false);
    }
  }

  if (isLoading || !revealed) {
    return <div className="py-4 text-center text-xs text-gray-400">Loading…</div>;
  }
  return (
    <PrepColumn
      key={`e-revealed-${revealed.id}-${revealed.employee_highlights}-${revealed.employee_input_released}`}
      side="employee"
      review={revealed}
      onSave={patch}
      saving={saving}
    />
  );
}

function CompleteForm({ review, onDone }: { review: AnnualReview; onDone: () => void }) {
  const toast = useToast();
  const [carryOver, setCarryOver] = useState("");
  const [paidOut, setPaidOut] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);

  async function complete() {
    setSaving(true);
    try {
      await api.post(`/staff/reviews/${review.id}/complete`, {
        carry_over_days: carryOver || null,
        days_paid_out: paidOut || null,
        outcome_note: note || null,
      });
      toast("Review completed.");
      onDone();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not complete the review.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="border border-accent-300 rounded-lg p-4 space-y-3 bg-accent-50/40">
      <Eyebrow>Complete review, negotiated leave outcome</Eyebrow>
      <p className="text-xs text-gray-500">
        Unused days from the cycle ending {formatDate(review.cycle_start)} would otherwise be forfeited. This is the
        only way to keep them; either carried into the cycle starting {formatDate(review.cycle_start)}, or paid out.
        The 13th cheque is decided separately in the December round.
      </p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field label={`Days carried into the cycle from ${formatDate(review.cycle_start)}`}>
          <Input type="number" min="0" step="0.5" value={carryOver} onChange={(e) => setCarryOver(e.target.value)} />
        </Field>
        <Field label="Days paid out (debited from the ending cycle)">
          <Input type="number" min="0" step="0.5" value={paidOut} onChange={(e) => setPaidOut(e.target.value)} />
        </Field>
      </div>
      <Field label="Outcome note">
        <Textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      <p className="text-xs text-gray-400">
        Carry-over + paid-out days both come out of the remaining {review.year} annual balance. Completing is final; the review becomes read-only.
      </p>
      <div className="flex justify-end">
        <Button variant="primary" onClick={complete} disabled={saving}>
          {saving ? "Completing…" : "Complete review"}
        </Button>
      </div>
    </div>
  );
}

// Inline editor for the OneDrive link to the signed, filed review (4e: link, not
// upload). Kept tiny — one link per review, edited in place.
function ReviewDocLink({ review, onSave }: {
  review: AnnualReview;
  onSave: (url: string | null) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [url, setUrl] = useState(review.document_url ?? "");

  if (editing) {
    return (
      <span className="inline-flex gap-2 items-center">
        <OneDriveLinkField className="w-72" placeholder="OneDrive link to the signed copy"
                           value={url} onChange={setUrl} />
        <button onClick={async () => { await onSave(url || null); setEditing(false); }}
                className="text-xs text-accent-500 hover:underline">Save</button>
        <button onClick={() => setEditing(false)} className="text-xs text-gray-400">Cancel</button>
      </span>
    );
  }
  return review.document_url ? (
    <>
      <a href={review.document_url} target="_blank" rel="noreferrer" className="text-xs text-accent-500 hover:underline">Signed copy <Icon name="external" inline /></a>
      {" · "}
      <button onClick={() => setEditing(true)} className="text-xs text-accent-500 hover:underline">edit link</button>
    </>
  ) : (
    <Button type="button" variant="ghost" size="sm" icon="plus" onClick={() => setEditing(true)}>Link signed copy</Button>
  );
}

function ReviewCard({ review, employeeId }: { review: AnnualReview; employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { can } = useAuth();
  // Closing a review is `staff: manage`, not admin (2026-09-18 round).
  const canComplete = can("staff", "manage");
  const [saving, setSaving] = useState(false);
  const [showComplete, setShowComplete] = useState(false);
  const [expanded, setExpanded] = useState(review.status === "open");

  function refresh() {
    qc.invalidateQueries({ queryKey: ["employee-reviews", employeeId] });
    qc.invalidateQueries({ queryKey: ["leave-balance", employeeId] });
  }

  async function patch(fields: Record<string, string | boolean | null>) {
    setSaving(true);
    try {
      await api.patch(`/staff/reviews/${review.id}`, fields);
      refresh();
      toast("Saved.");
    } catch {
      toast("Could not save.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="border border-gray-200 rounded-lg bg-card">
      <button
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center justify-between px-4 py-3 text-left"
      >
        <span className="text-sm font-medium text-gray-900">
          Review {review.year}
          <span className="ml-2 text-xs font-normal text-gray-400">
            opens the cycle {formatDate(review.cycle_start)} → {formatDate(review.cycle_end)}
          </span>
        </span>
        <span className="flex items-center gap-2">
          <Badge tone={review.status === "completed" ? "success" : "warning"}>
            {review.status === "completed" ? "Completed" : "Open"}
          </Badge>
          <span className="text-gray-400 text-xs">{expanded ? <Icon name="up" inline /> : <Icon name="down" inline />}</span>
        </span>
      </button>

      {expanded && (
        <div className="px-4 pb-4 space-y-3">
          {/* The sheet for the conversation itself: printed, marked up, signed, filed.
              It respects the release gate — an unreleased side prints as withheld. */}
          <button
            onClick={async () => {
              try {
                await fetchBlob(`/staff/reviews/${review.id}/pdf`, { open: true });
              } catch {
                toast("Could not open the review PDF.", "error");
              }
            }}
            className="text-xs text-accent-500 hover:underline"
          >
            Review PDF <Icon name="external" inline />
          </button>
          <PrintPdfButton url={`/staff/reviews/${review.id}/pdf`} label="" title="Print the review sheet" />
          <span className="text-gray-400"> · </span>
          <ReviewDocLink review={review} onSave={(url) => patch({ document_url: url })} />
          {review.status === "completed" ? (
            <div className="space-y-2 text-sm text-gray-700">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs text-gray-500">
                <p>Carried over: <span className="text-gray-900 font-medium">{review.carry_over_days ?? "0"} days</span></p>
                <p>Paid out: <span className="text-gray-900 font-medium">{review.days_paid_out ?? "0"} days</span></p>
              </div>
              {review.outcome_note && <p className="text-xs text-gray-500">Outcome: {review.outcome_note}</p>}
              <p className="text-xs text-gray-400">
                Completed {formatDate(review.completed_at)}, read-only.
              </p>
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 pt-1">
                {(["employee", "manager"] as const).map((side) => (
                  <div key={side} className="border border-gray-100 rounded-lg p-3 text-xs text-gray-600 space-y-1">
                    <Eyebrow>{side === "employee" ? "Employee" : "Manager"} notes</Eyebrow>
                    {review[`${side}_highlights`] && <p>Highlights: {review[`${side}_highlights`]}</p>}
                    {review[`${side}_lowlights`] && <p>Lowlights: {review[`${side}_lowlights`]}</p>}
                    {review[`${side}_general`] && <p>General: {review[`${side}_general`]}</p>}
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <>
              <p className="text-xs text-gray-500">
                Each side prepares on its own, then releases to the other; you discuss and
                complete the review in person. Two separate steps, not filled in together.
              </p>
              {/* Stacked, not side by side (the operator: "das wollten wir trennen") — two
                  distinct stages rather than two columns filled in at once. */}
              <div className="space-y-3">
                <div>
                  <Eyebrow className="mb-1">Step 1. Employee prepares</Eyebrow>
                  {/* 4f: instead of typing on-behalf, hand the employee a magic
                      link — finishing it releases their side automatically. */}
                  <div className="mb-2">
                    <SelfServiceLinks employeeId={employeeId} purpose="review_prep" reviewId={review.id} />
                  </div>
                  {review.employee_input_withheld ? (
                    <CoveredEmployeePrep review={review} onRefresh={refresh} />
                  ) : (
                    <PrepColumn key={`e-${review.id}-${review.employee_highlights}-${review.employee_input_released}`} side="employee" review={review} onSave={patch} saving={saving} />
                  )}
                </div>
                <div className="border-t border-dashed border-gray-200 pt-3">
                  <Eyebrow className="mb-1">Step 2. Employer prepares</Eyebrow>
                  <PrepColumn key={`m-${review.id}-${review.manager_highlights}-${review.manager_input_released}`} side="manager" review={review} onSave={patch} saving={saving} />
                </div>
              </div>
              {canComplete && (
                showComplete ? (
                  <CompleteForm review={review} onDone={() => { setShowComplete(false); refresh(); }} />
                ) : (
                  <button onClick={() => setShowComplete(true)} className="text-xs text-accent-600 font-medium hover:underline">
                    Complete review (outcomes: 13th cheque / carry-over / payout)…
                  </button>
                )
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

// Skills the person learned here — moved out of master data (the operator: "gehört zu
// Reviews & Skills"). It is review material, not a registration field. Loads and saves
// on the employee record (skills_acquired) independently of the reviews below.
function SkillsSection({ employeeId }: { employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [skills, setSkills] = useState<SkillAcquired[] | null>(null);
  const [saving, setSaving] = useState(false);

  const { data: employee } = useQuery<Employee>({
    queryKey: ["employee", String(employeeId)],
    queryFn: () => api.get(`/staff/employees/${employeeId}`).then((r) => r.data),
  });
  // Local editable copy, seeded from the employee once loaded.
  const value = skills ?? employee?.skills_acquired ?? [];

  async function save() {
    setSaving(true);
    try {
      await api.put(`/staff/employees/${employeeId}`, {
        skills_acquired: value
          .filter((s) => s.skill.trim())
          .map((s) => ({ skill: s.skill.trim(), acquired_on: s.acquired_on || null, note: s.note || null })),
      });
      qc.invalidateQueries({ queryKey: ["employee", String(employeeId)] });
      setSkills(null);
      toast("Skills saved.");
    } catch (e: any) {
      toast(e?.response?.data?.detail ?? "Could not save skills.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="border border-gray-200 rounded-lg bg-card p-4 space-y-2">
      <Eyebrow>Skills acquired here</Eyebrow>
      <SkillsEditor skills={value} onChange={setSkills} />
      <div className="flex justify-end">
        <Button variant="primary" size="sm" onClick={save} disabled={saving || skills === null}>
          {saving ? "Saving…" : "Save skills"}
        </Button>
      </div>
    </div>
  );
}

export default function ReviewsTab({ employeeId }: { employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [newYear, setNewYear] = useState(String(new Date().getFullYear()));
  const [creating, setCreating] = useState(false);

  const reviewsKey = ["employee-reviews", employeeId];
  const { data: reviews = [], isLoading } = useQuery<AnnualReview[]>({
    queryKey: reviewsKey,
    queryFn: () => api.get(`/staff/employees/${employeeId}/reviews`).then((r) => r.data),
  });

  async function createReview() {
    setCreating(true);
    try {
      await api.post(`/staff/employees/${employeeId}/reviews`, { year: Number(newYear) });
      qc.invalidateQueries({ queryKey: reviewsKey });
      toast(`Review ${newYear} created.`);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not create the review.", "error");
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="space-y-4">
      <SkillsSection employeeId={employeeId} />

      <div className="flex items-center gap-3">
        <Eyebrow className="flex-1">Annual reviews</Eyebrow>
        <Input
          dense
          fluid
          className="w-20"
          type="number"
          value={newYear}
          onChange={(e) => setNewYear(e.target.value)}
          aria-label="Review year"
        />
        <Button icon="plus" variant="primary" size="sm" onClick={createReview} disabled={creating}>
          New review
        </Button>
      </div>

      {isLoading ? (
        <EmptyState title="Loading…" />
      ) : reviews.length === 0 ? (
        <EmptyState title="No reviews yet" hint="Create one to prepare the annual conversation." />
      ) : (
        <div className="space-y-2">
          {reviews.map((r) => <ReviewCard key={r.id} review={r} employeeId={employeeId} />)}
        </div>
      )}
    </div>
  );
}
