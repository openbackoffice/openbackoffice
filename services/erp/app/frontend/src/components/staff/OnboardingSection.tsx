import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  OnboardingDetail,
  OnboardingStatusInfo,
  OnboardingReviewPhoto,
} from "@/lib/types";
import { Badge, Button, Card, CardBody, CardHeader, Textarea } from "@/components/ui";
import { useToast } from "@/components/Toast";
import SelfServiceLinks from "./SelfServiceLinks";
import { formatDate } from "@/lib/staffFormat";

// The HR side of the onboarding link (Session 26). A submission is a PROPOSAL:
// this card is where a person decides, row by row, what becomes part of the
// record. There is no "accept all" that runs without a click.
//
// TWO REQUESTS, DELIBERATELY. `/onboarding/status` is dates and counters and is
// open to a read-only Staff account; `/onboarding` is the contents and needs
// manage. That is what lets the card render in all four states without handing
// an ID number to someone who may only read.

const FIELD_LABELS: Record<string, string> = {
  first_name: "First name",
  last_name: "Last name",
  date_of_birth: "Date of birth",
  gender: "Gender",
  marital_status: "Marital status",
  nationality: "Nationality",
  id_number: "ID / passport number",
  tax_number: "VAT / tax number",
  sars_income_tax_ref: "SARS income tax ref.",
  uif_reference_no: "UIF reference no.",
  address: "Address",
  phone: "Phone",
  email: "Email",
  bank_name: "Bank",
  bank_account_number: "Account number",
  bank_branch_code: "Branch code",
  bank_account_holder: "Account holder",
  work_permit_required: "Work permit required",
  work_permit_number: "Permit number",
  work_permit_expires: "Permit expires",
  emergency_contact_name: "Emergency contact",
  emergency_contact_phone: "Emergency contact phone",
  emergency_contact_relationship: "Emergency contact relationship",
  banking_on_paper: "Banking details to follow on paper",
};

const PHOTO_LABELS: Record<string, string> = {
  id_copy: "ID / passport",
  bank_card: "Bank card",
  work_permit: "Work permit",
  other: "Other document",
};

// Where a submitted value came from. The distinction the table was missing:
// "they entered X" reads the same whether X is the name HR typed and the person
// left alone, a spelling they deliberately corrected, or something OCR guessed
// off a blurry photo. Those call for three different reactions.
const ORIGIN_LABELS: Record<string, string> = {
  office: "from the office",
  scan: "read from the document",
  typed: "typed by them",
};

const STATE_TONES: Record<string, "success" | "neutral" | "warning" | "danger"> = {
  active: "success",
  used: "neutral",
  expired: "warning",
  revoked: "danger",
};

export default function OnboardingSection({ employeeId, employeeActive }: {
  employeeId: number;
  employeeActive: boolean;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const [selected, setSelected] = useState<Record<string, boolean> | null>(null);
  const [adopt, setAdopt] = useState<Record<number, boolean>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [noteMode, setNoteMode] = useState<"return" | "reject" | null>(null);

  const statusKey = ["onboarding-status", employeeId];
  const { data: status } = useQuery<OnboardingStatusInfo>({
    queryKey: statusKey,
    queryFn: () => api.get(`/staff/employees/${employeeId}/onboarding/status`).then((r) => r.data),
  });

  // Only fetched once there is something to read, and it 403s for a read-only
  // account — `retry: false` so that refusal is not retried three times.
  const { data: detail } = useQuery<OnboardingDetail>({
    queryKey: ["onboarding-detail", employeeId, status?.status],
    queryFn: () => api.get(`/staff/employees/${employeeId}/onboarding`).then((r) => r.data),
    enabled: !!status?.exists && status.status !== "draft",
    retry: false,
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: statusKey });
    qc.invalidateQueries({ queryKey: ["onboarding-detail", employeeId] });
    qc.invalidateQueries({ queryKey: ["employee", employeeId] });
    qc.invalidateQueries({ queryKey: ["staff-access-tokens", employeeId, "onboarding", null] });
  }

  // Default: tick every row that differs from what is on file. Rows that already
  // match are left alone — transferring them would be a no-op that still writes
  // a change-log line.
  const ticked = selected ?? Object.fromEntries(
    (detail?.fields ?? []).map((f) => [f.field, f.transferable && f.differs]),
  );

  async function act(path: string, body: unknown, done: string) {
    setBusy(true);
    try {
      await api.post(`/staff/employees/${employeeId}/onboarding/${path}`, body);
      toast(done);
      setSelected(null);
      setAdopt({});
      setNote("");
      setNoteMode(null);
      refresh();
    } catch (err) {
      const detailMsg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detailMsg ?? "That did not work.", "error");
    } finally {
      setBusy(false);
    }
  }

  const linkDead = status?.link_state === "expired" || status?.link_state === "revoked";

  // ⚠️ ONE tree, always. This card used to return a different `<Card>` when no
  // submission existed yet — and minting CREATES the submission, so the very
  // first "Create link" flipped the branch, React reconciled a different element
  // at that position, and `SelfServiceLinks` REMOUNTED. Its state went with it,
  // including `freshLink` — the one and only render of the plaintext URL, which
  // the backend cannot show again by design.
  //
  // The symptom was exact: the first link for a new employee vanished before it
  // could be copied, the second one stayed (by then the submission existed, so
  // the branch no longer flipped). Found by the operator in the Session-26
  // click-through.
  //
  // So: the header, the body and the links element keep their positions, and
  // only the content between them varies. Anything mounted below a conditional
  // sibling here is one `useState` away from the same bug.
  return (
    <Card>
      <CardHeader
        title="Onboarding"
        actions={
          status?.status && (
            <Badge tone={
              status.status === "submitted" ? "warning"
                : status.status === "applied" ? "success"
                : status.status === "rejected" ? "danger" : "neutral"
            }>
              {status.status === "draft" ? "in progress" : status.status}
            </Badge>
          )
        }
      />
      <CardBody className="space-y-4">
        {/* ── nothing started yet ─────────────────────────────── */}
        {!status?.exists && (
          <p className="text-sm text-gray-500">
            Send the new employee a link and they complete their own details on their
            phone. You transfer what you want into this record afterwards.
          </p>
        )}

        {/* ── draft ───────────────────────────────────────────── */}
        {status?.status === "draft" && (
          <div className="space-y-2">
            <p className="text-sm text-gray-500">
              {linkDead
                ? "Link expired — nothing submitted."
                : "Onboarding link sent — nothing submitted yet."}
              {status.link_expires_at && !linkDead &&
                ` Valid until ${formatDate(status.link_expires_at)}.`}
            </p>
            <p className="text-xs text-gray-400">
              {status.required_filled} of {status.required_total} required fields filled
              {status.photo_count > 0 && `, ${status.photo_count} photo(s) taken`}
              {status.link_state && (
                <> · link <Badge tone={STATE_TONES[status.link_state] ?? "neutral"}>{status.link_state}</Badge></>
              )}
            </p>
            {linkDead && (
              <Button
                variant="danger-ghost"
                size="sm"
                disabled={busy}
                onClick={() => {
                  // Same purge path as Reject. There is deliberately no timer and
                  // no cleanup job: that would be a host mechanism with its own
                  // acceptance (CLAUDE.md §0). Without this button, ID and
                  // bank-card photos of abandoned drafts would sit on the disk
                  // and in every backup, unseen.
                  if (!confirm("Delete this unfinished onboarding form and its photos?")) return;
                  act("reject", { note: "Discarded — the link expired unused" }, "Draft discarded.");
                }}
              >
                Discard draft and photos
              </Button>
            )}
          </div>
        )}

        {/* ── applied / rejected ──────────────────────────────── */}
        {status?.status === "applied" && (
          <p className="text-sm text-gray-500">
            Applied on {status?.reviewed_at ? formatDate(status.reviewed_at) : "—"}.
          </p>
        )}
        {status?.status === "rejected" && (
          <div className="space-y-1">
            <p className="text-sm text-gray-500">
              Rejected on {status?.reviewed_at ? formatDate(status.reviewed_at) : "—"}. The
              submitted details and photos were deleted.
            </p>
            {detail?.review_note && (
              <p className="text-sm text-gray-700">{detail.review_note}</p>
            )}
          </div>
        )}

        {/* ── submitted: the comparison table ─────────────────── */}
        {status?.status === "submitted" && !detail && (
          <p className="text-sm text-gray-500">
            Submitted on {status?.submitted_at ? formatDate(status.submitted_at) : "—"}.
            Reading the details needs full Staff access.
          </p>
        )}

        {status?.status === "submitted" && detail && (
          <div className="space-y-4">
            <p className="text-sm text-gray-500">
              Submitted on {status?.submitted_at ? formatDate(status.submitted_at) : "—"}.
              Nothing has been written to this record yet — tick what you want to keep.
            </p>

            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase tracking-wider text-gray-500">
                    <th className="py-1.5 pr-3 font-medium">Keep</th>
                    <th className="py-1.5 pr-3 font-medium">Field</th>
                    <th className="py-1.5 pr-3 font-medium">They entered</th>
                    <th className="py-1.5 font-medium">On record</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.fields.map((f) => (
                    <tr key={f.field} className="border-t border-border align-top">
                      <td className="py-1.5 pr-3">
                        {f.transferable ? (
                          <input
                            type="checkbox"
                            checked={!!ticked[f.field]}
                            onChange={(e) =>
                              setSelected({ ...ticked, [f.field]: e.target.checked })
                            }
                            aria-label={`Keep ${FIELD_LABELS[f.field] ?? f.field}`}
                          />
                        ) : (
                          <span className="text-xs text-gray-400">note</span>
                        )}
                      </td>
                      <td className="py-1.5 pr-3 text-gray-500">
                        {FIELD_LABELS[f.field] ?? f.field}
                      </td>
                      <td className={`py-1.5 pr-3 ${f.differs ? "text-gray-900 font-medium" : "text-gray-700"}`}>
                        {f.submitted ?? "—"}
                        {f.origin && (
                          <span className="block text-xs font-normal text-gray-400">
                            {ORIGIN_LABELS[f.origin] ?? f.origin}
                          </span>
                        )}
                      </td>
                      <td className="py-1.5 text-gray-400">{f.current ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {detail.photos.length > 0 && (
              <PhotoStrip
                employeeId={employeeId}
                photos={detail.photos}
                adopt={adopt}
                onToggle={(id, on) => setAdopt({ ...adopt, [id]: on })}
              />
            )}

            {detail.competency_result?.sections && (
              <CompetencyResult result={detail.competency_result} />
            )}

            {noteMode ? (
              <div className="space-y-2">
                <Textarea
                  rows={2}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder={
                    noteMode === "return"
                      ? "What should they check? They will see this on the form."
                      : "Why is this being rejected? Kept on the record; the details are deleted."
                  }
                />
                <div className="flex gap-2">
                  <Button
                    variant={noteMode === "reject" ? "danger" : "primary"}
                    size="sm"
                    disabled={busy || !note.trim()}
                    onClick={() =>
                      act(
                        noteMode,
                        { note: note.trim() },
                        noteMode === "return"
                          ? "Sent back. Create a new link so they can correct it."
                          : "Rejected. The submitted details and photos were deleted.",
                      )
                    }
                  >
                    {noteMode === "return" ? "Send back for correction" : "Reject and delete"}
                  </Button>
                  <Button variant="ghost" size="sm" onClick={() => setNoteMode(null)}>
                    Cancel
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="primary"
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    act(
                      "apply",
                      {
                        fields: Object.entries(ticked).filter(([, on]) => on).map(([f]) => f),
                        photos: detail.photos.map((p) => ({
                          id: p.id,
                          action: adopt[p.id] && p.can_adopt ? "adopt" : "discard",
                        })),
                      },
                      "Transferred. Photos you did not keep were deleted.",
                    )
                  }
                >
                  Apply selected
                </Button>
                <Button variant="secondary" size="sm" disabled={busy} onClick={() => setNoteMode("return")}>
                  Send back for correction
                </Button>
                <Button variant="danger-ghost" size="sm" disabled={busy} onClick={() => setNoteMode("reject")}>
                  Reject
                </Button>
              </div>
            )}
          </div>
        )}

        {/* Always the LAST child of this body, in every state — see the note
            above the return. Moving it, or putting it inside one of the
            conditional blocks, brings back the vanishing link. */}
        <SelfServiceLinks
          employeeId={employeeId}
          purpose="onboarding"
          disabled={!employeeActive}
        />
      </CardBody>
    </Card>
  );
}

function PhotoStrip({ employeeId, photos, adopt, onToggle }: {
  employeeId: number;
  photos: OnboardingReviewPhoto[];
  adopt: Record<number, boolean>;
  onToggle: (id: number, on: boolean) => void;
}) {
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium uppercase tracking-wider text-gray-500">Photos</p>
      <p className="text-xs text-gray-400">
        Everything not kept is deleted when you apply or reject — this folder is a
        corridor, not an archive.
      </p>
      <ul className="flex flex-wrap gap-3">
        {photos.map((p) => (
          <li key={p.id} className="w-40 space-y-1.5">
            <a
              href={`/api/v1/staff/employees/${employeeId}/onboarding/photos/${p.id}`}
              target="_blank"
              rel="noreferrer"
              className="block text-xs text-accent-700 hover:underline"
            >
              Open {PHOTO_LABELS[p.kind] ?? p.kind}
            </a>
            <p className="text-xs text-gray-400">
              {Math.round(p.size_bytes / 1024)} KB · {formatDate(p.created_at)}
            </p>
            {p.can_adopt ? (
              <label className="flex items-center gap-1.5 text-xs text-gray-500">
                <input
                  type="checkbox"
                  checked={!!adopt[p.id]}
                  onChange={(e) => onToggle(p.id, e.target.checked)}
                />
                Add to documents
              </label>
            ) : (
              <p className="text-xs text-gray-400">
                Not filed — a card photo is deleted once the bank fields are transferred.
              </p>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function CompetencyResult({ result }: {
  result: NonNullable<OnboardingDetail["competency_result"]>;
}) {
  const sections = result.sections ?? {};
  // The writing tasks carry no score by construction: a number attached to prose
  // would claim something this system cannot measure.
  const written = result.writing ?? [];
  return (
    <div className="space-y-2 rounded-lg border border-border bg-card-raised p-3">
      <p className="text-xs font-medium uppercase tracking-wider text-gray-500">Skills check</p>
      <ul className="flex flex-wrap gap-4 text-sm text-gray-700">
        {Object.entries(sections).map(([section, score]) => (
          <li key={section}>
            <span className="capitalize text-gray-500">{section}: </span>
            {score.correct} of {score.total}
          </li>
        ))}
      </ul>
      {written.length > 0 && (
        <div className="space-y-2">
          <p className="text-xs text-gray-500">Written answers (not scored):</p>
          {written.map((w) => (
            <div key={w.task_id} className="space-y-0.5">
              <p className="text-xs text-gray-400">{w.prompt}</p>
              <p className="text-sm text-gray-700 whitespace-pre-wrap">{w.answer}</p>
            </div>
          ))}
        </div>
      )}
      <p className="text-xs text-gray-400">
        One data point for the conversation, not a decision.
      </p>
    </div>
  );
}
