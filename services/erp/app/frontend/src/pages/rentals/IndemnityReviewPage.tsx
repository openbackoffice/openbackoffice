import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, IndemnityStatus, IndemnitySubmission } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import { Badge, Button, Card, CardBody, EmptyState, Segmented, Select } from "@/components/ui";
import { formatDate, formatDateTime } from "@/lib/staffFormat";

/** Online indemnities from the guest site (GS-1).
 *
 *  Every submission mail in info@tenant B becomes a row here. Most match their
 *  stay on their own (unit + arrival ±1 day) and never need this page; it is
 *  for the rest: two stays fit (ambiguous), none fits yet (unmatched — often the
 *  stay is simply not in the ERP yet, and the row matches by itself once it is),
 *  or the mail could not be read. */

type View = "review" | "matched" | "all";

const STATUS_TONE: Record<IndemnityStatus, "success" | "warning" | "danger" | "neutral" | "info"> = {
  matched: "success",
  ambiguous: "warning",
  unmatched: "info",
  test: "neutral",
  unreadable: "danger",
};

const STATUS_LABEL: Record<IndemnityStatus, string> = {
  matched: "Matched",
  ambiguous: "Two stays fit",
  unmatched: "No stay yet",
  test: "Test",
  unreadable: "Unreadable",
};

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

function AssignControl({ sub, onDone }: { sub: IndemnitySubmission; onDone: () => void }) {
  const toast = useToast();
  const [choice, setChoice] = useState("");
  // Candidates are offered first; any stay of the unit around the arrival as
  // a fallback, for the "arrived a few days off" case the ±1 rule misses.
  const { data: nearby = [] } = useQuery<Booking[]>({
    queryKey: ["indemnity-nearby", sub.property_id, sub.arrival],
    enabled: Boolean(sub.property_id && sub.arrival),
    queryFn: () => {
      const day = new Date(`${sub.arrival}T00:00:00`);
      const from = new Date(day); from.setDate(from.getDate() - 14);
      const to = new Date(day); to.setDate(to.getDate() + 14);
      const iso = (d: Date) => d.toISOString().slice(0, 10);
      return api.get("/bookings", {
        params: { property_id: sub.property_id, date_from: iso(from), date_to: iso(to) },
      }).then((r) => r.data);
    },
  });
  const options = [
    ...sub.candidates.map((c) => ({ id: c.id, label: `${c.guest_name ?? "Guest"}, ${formatDate(c.check_in)} (fits)` })),
    ...nearby
      .filter((b) => b.status === "confirmed" || b.status === "completed")
      .filter((b) => !sub.candidates.some((c) => c.id === b.id))
      .map((b) => ({ id: b.id, label: `${b.guest_name ?? "Guest"}, ${formatDate(b.check_in)}` })),
  ];

  async function assign(bookingId: number | null) {
    try {
      await api.patch(`/indemnities/${sub.id}`, { booking_id: bookingId });
      toast(bookingId ? "Linked to the stay." : "Handed back to automatic matching.");
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not link."), "error");
    }
  }

  if (sub.status === "matched") {
    return sub.matched_manually ? (
      <Button size="sm" variant="ghost" onClick={() => assign(null)}>Undo manual link</Button>
    ) : null;
  }
  if (options.length === 0) {
    return <span className="text-xs text-gray-400">No stay of this unit near that date yet.</span>;
  }
  return (
    <div className="flex items-center gap-2 flex-wrap">
      <Select dense value={choice} onChange={(e) => setChoice(e.target.value)} aria-label="Stay">
        <option value="">Choose the stay…</option>
        {options.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
      </Select>
      <Button size="sm" variant="primary" disabled={!choice} onClick={() => assign(Number(choice))}>
        Link
      </Button>
    </div>
  );
}

export default function IndemnityReviewPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const view = (params.get("view") as View) ?? "review";
  const { data, isLoading } = useQuery<IndemnitySubmission[]>({
    queryKey: ["indemnities", view],
    queryFn: () => api.get("/indemnities", { params: { status: view } }).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["indemnities"] });
  }

  async function scan() {
    try {
      const res = await api.post("/indemnities/scan");
      toast(res.data.new ? `${res.data.new} new submission(s) read.` : "Nothing new in the mailbox.");
      refresh();
    } catch (err) {
      toast(errorText(err, "Could not read the mailbox."), "error");
    }
  }

  return (
    <RentalsShell actions={<Button size="sm" onClick={scan}>Check mailbox now</Button>}>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <Segmented<View>
          value={view}
          onChange={(v) => setParams((p) => { if (v === "review") p.delete("view"); else p.set("view", v); return p; })}
          options={[
            { value: "review", label: "Needs review" },
            { value: "matched", label: "Matched" },
            { value: "all", label: "All" },
          ]}
        />
        <p className="text-xs text-gray-400">
          From the indemnity form on the guest site, read from the synced company mailboxes. Anonymised after three years.
        </p>
      </div>
      {/* the operator, review round: "verstehe needs review und matched noch nicht". */}
      <Card>
        <CardBody>
          <ul className="text-xs text-gray-500 space-y-1">
            <li>
              <strong className="text-gray-700">Matched</strong>: the form was linked to its stay on its
              own (same unit, arrival within a day). The stay shows “Indemnity confirmed <Icon name="check" inline />”. Nothing to do.
            </li>
            <li>
              <strong className="text-gray-700">Needs review</strong>: the ERP could not decide.
              “No stay yet” usually means the booking is not in the ERP yet; it links itself once it is.
              “Two stays fit” needs you to choose the stay with Link.
            </li>
          </ul>
        </CardBody>
      </Card>

      {isLoading || !data ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : data.length === 0 ? (
        <Card>
          <CardBody>
            <EmptyState
              title={view === "review" ? "Nothing to review" : "No submissions"}
              hint={view === "review" ? "Every submission is matched to its stay." : undefined}
            />
          </CardBody>
        </Card>
      ) : (
        <div className="space-y-3">
          {data.map((s) => (
            <Card key={s.id}>
              <CardBody>
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-medium text-gray-900">{s.guest_name ?? "Unknown guest"}</span>
                      <Badge tone={STATUS_TONE[s.status]}>{STATUS_LABEL[s.status]}</Badge>
                      {s.matched_manually && <Badge>Linked by hand</Badge>}
                    </div>
                    <p className="text-xs text-gray-500 mt-1">
                      {s.property_name ?? s.unit_slug ?? "Unknown unit"}
                      {s.arrival && <> · arrival {formatDate(s.arrival)}</>}
                      {s.departure && <> to {formatDate(s.departure)}</>}
                      {s.adults != null && <> · {s.adults} adult(s)</>}
                      {s.children ? <> · {s.children} child(ren)</> : null}
                    </p>
                    <p className="text-xs text-gray-400 mt-0.5 break-words">
                      {s.guest_email ?? "no email"}{s.guest_phone && <> · {s.guest_phone}</>}
                      {s.submitted_at && <> · submitted {formatDateTime(s.submitted_at)}</>}
                      {s.text_version && <> · text {s.text_version}{s.text_language && ` (${s.text_language.toUpperCase()})`}</>}
                    </p>
                    {s.other_adults && (
                      <p className="text-xs text-gray-500 mt-1">Travelling with: {s.other_adults}</p>
                    )}
                    {s.error && <p className="text-xs text-red-700 mt-1">{s.error}</p>}
                    {s.booking && (
                      <p className="text-xs mt-1">
                        <Link to={`/rentals/bookings/${s.booking.id}`} className="text-accent-600 hover:underline">
                          {s.booking.property_name}: {s.booking.guest_name ?? "Guest"}, {formatDate(s.booking.check_in)} <Icon name="external" inline />
                        </Link>
                      </p>
                    )}
                  </div>
                  <div className="flex items-center gap-2 flex-wrap">
                    {s.person_id && (
                      <Link to={`/contacts/persons/${s.person_id}`} className="text-xs text-accent-600 hover:underline">
                        CRM contact <Icon name="external" inline />
                      </Link>
                    )}
                    {s.mail_id && (
                      <Link to={`/mail?mail=${s.mail_id}`} className="text-xs text-accent-600 hover:underline">
                        Mail <Icon name="external" inline />
                      </Link>
                    )}
                  </div>
                </div>
                {s.status !== "test" && s.status !== "unreadable" && (
                  <div className="mt-3">
                    <AssignControl sub={s} onDone={refresh} />
                  </div>
                )}
              </CardBody>
            </Card>
          ))}
        </div>
      )}
    </RentalsShell>
  );
}
