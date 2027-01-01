import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, Property } from "@/lib/types";
import Icon from "@/components/Icon";
import { Badge, Button, EmptyState, Eyebrow, cx, ROW_LEAD } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";
import { BOOKING_SOURCE_LABELS, BOOKING_STATUS_LABELS, channelLabel } from "@/lib/rentalsFormat";
import { PaymentStatusBadge } from "@/components/rentals/PaymentsCard";

// Status → Badge tone. Completed and blocked share the neutral chip (their old
// gray/slate split was near-identical anyway); the label tells them apart.
const BOOKING_STATUS_TONE: Record<Booking["status"], "success" | "neutral" | "danger"> = {
  confirmed: "success",
  completed: "neutral",
  cancelled: "danger",
  blocked: "neutral",
};

export function BookingStatusBadge({ status }: { status: Booking["status"] }) {
  return <Badge tone={BOOKING_STATUS_TONE[status]}>{BOOKING_STATUS_LABELS[status]}</Badge>;
}

function BookingRow({ b }: { b: Booking }) {
  return (
    <Link
      to={`/rentals/bookings/${b.id}`}
      className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2.5 hover:bg-gray-50 rounded-lg -mx-1"
    >
      <div className={ROW_LEAD}>
        <p className="text-base font-medium text-gray-900 truncate md:text-sm">
          {b.status === "blocked" ? (b.ical_summary || "Blocked") : (b.guest_name || "Guest unknown")}
          {b.guests_count != null && b.status !== "blocked" && (
            <span className="font-normal text-gray-400"> · {b.guests_count} guest{b.guests_count !== 1 ? "s" : ""}</span>
          )}
        </p>
        <p className="text-sm text-gray-500 md:text-xs md:text-gray-400">
          {formatDate(b.check_in)} → {formatDate(b.check_out)} · {b.nights} night{b.nights !== 1 ? "s" : ""}
        </p>
      </div>
      {/* One element for all of it: on a phone it goes below the guest and the
          dates together. The next badge belongs in here too. */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        {b.overlap_warning && (
          <span title="Overlaps another booking" className="text-amber-600 text-sm"><Icon name="warning" inline /></span>
        )}
        {/* GS-1: the check-in question at a glance — is the online indemnity in? */}
        {b.indemnity_confirmed_at && (
          <span title="Online indemnity confirmed" className="text-xs text-emerald-700 whitespace-nowrap">
            Indemnity <Icon name="check" inline />
          </span>
        )}
        {/* The business channel beats the capture source when known — "referral"
            says more than "Manual"; for iCal rows the two coincide anyway. */}
        <span className="text-xs text-gray-400">
          {b.channel ? channelLabel(b.channel) : BOOKING_SOURCE_LABELS[b.source]}
        </span>
        {/* RENT-FIN-1: paid, part paid, due, overdue, payout expected. */}
        {b.payment_status && b.payment_status !== "cancelled" && b.payment_status_text && (
          <PaymentStatusBadge money={{ status: b.payment_status, status_text: b.payment_status_text }} />
        )}
        {/* Every stay in its list is confirmed; on a phone that took a line of
            its own under almost each of them. */}
        <span className={cx(b.status === "confirmed" && "max-md:hidden")}><BookingStatusBadge status={b.status} /></span>
      </div>
    </Link>
  );
}

export default function BookingsTab({ property }: { property: Property }) {
  const [showBlocked, setShowBlocked] = useState(false);
  const [showCancelled, setShowCancelled] = useState(false);

  const { data: bookings = [], isLoading, isError } = useQuery<Booking[]>({
    queryKey: ["bookings", property.id],
    queryFn: () => api.get("/bookings", { params: { property_id: property.id } }).then((r) => r.data),
  });

  const today = new Date().toISOString().slice(0, 10);
  // A stay is "current or upcoming" until the departure day is over (check_out
  // is exclusive, so check_out > today keeps today's departures in Past).
  //
  // Blocked entries live in their own group since Session 21 (D125). Both
  // platforms write a block over the current day because same-day booking is
  // impossible, so every single sync produced a fresh "Airbnb (Not available)"
  // row at the top of the list the operator uses to see who is arriving. Booking.com
  // adds 183-night "CLOSED - Not available" spans on top of that. None of it is
  // wrong — the calendar genuinely IS occupied, which is why the import stays
  // untouched and the rows keep existing — but none of it is a guest either,
  // and mixing the two makes the guest list unreadable.
  const isBlock = (b: Booking) => b.status === "blocked";
  const isCancelled = (b: Booking) => b.status === "cancelled";
  const current = bookings.filter((b) => b.check_out > today && !isCancelled(b));
  const upcoming = current.filter((b) => !isBlock(b));
  const blocked = current.filter(isBlock);
  // FB3 — cancelled gets its own collapsed group, same treatment as the blocks
  // and for the same reason: a booking cannot be deleted (the platforms keep
  // sending it, and the record of a cancellation is worth having), so the only
  // place to fix the noise is the presentation. It was being swept into "Past",
  // where a stay cancelled for NEXT March sat below stays that actually
  // happened — filed under the one heading that was certainly wrong for it.
  const cancelled = bookings.filter(isCancelled);
  const past = bookings.filter((b) => b.check_out <= today && !isCancelled(b));

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <Link to={`/rentals/${property.id}/bookings/new`}>
            <Button icon="plus" variant="primary">New booking</Button>
          </Link>
          {/* GS-1 review round (the operator, 2026-10-08): the calendar feed sync
              is off; platform bookings arrive from the NightsBridge mails. */}
          <span className="text-xs text-gray-400">
            Platform bookings arrive on their own from the NightsBridge booking mails.{" "}
            <Link to="/rentals/booking-mails" className="text-accent-600 hover:underline">Booking mails <Icon name="external" inline /></Link>
          </span>
        </div>
      </div>

      {isLoading ? (
        <p className="text-sm text-gray-400 py-6 text-center">Loading…</p>
      ) : isError ? (
        <p className="text-sm text-red-500 py-6 text-center">Could not load bookings.</p>
      ) : bookings.length === 0 ? (
        <EmptyState
          compact
          title="No bookings yet."
          hint="Platform bookings arrive from the NightsBridge mails; direct guests are added here."
          action={
            <Link to={`/rentals/${property.id}/bookings/new`}>
              <Button variant="primary" size="sm">Add a booking</Button>
            </Link>
          }
        />
      ) : (
        <>
          <div>
            <Eyebrow className="mb-1.5">
              Current & upcoming ({upcoming.length})
            </Eyebrow>
            {upcoming.length === 0 ? (
              <p className="text-sm text-gray-400 py-2">Nothing upcoming.</p>
            ) : (
              <div className="divide-y divide-gray-50">
                {/* Soonest first — the list answers "who arrives next?" */}
                {[...upcoming].sort((a, b) => a.check_in.localeCompare(b.check_in)).map((b) => (
                  <BookingRow key={b.id} b={b} />
                ))}
              </div>
            )}
          </div>
          {blocked.length > 0 && (
            <div>
              <button
                type="button"
                onClick={() => setShowBlocked((v) => !v)}
                className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-gray-500 hover:text-gray-900 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
                aria-expanded={showBlocked}
              >
                <span aria-hidden className={cx("transition-transform", showBlocked && "rotate-90")}>
                  <Icon name="next" inline />
                </span>
                Blocked dates ({blocked.length})
              </button>
              {showBlocked ? (
                <div className="divide-y divide-gray-50 mt-1.5">
                  {[...blocked].sort((a, b) => a.check_in.localeCompare(b.check_in)).map((b) => (
                    <BookingRow key={b.id} b={b} />
                  ))}
                </div>
              ) : (
                <p className="text-xs text-gray-400 mt-1.5">
                  Owner and platform blocks from the calendar feeds. They occupy the calendar but
                  have no guest.
                </p>
              )}
            </div>
          )}
          {past.length > 0 && (
            <div>
              <Eyebrow className="mb-1.5">Past ({past.length})</Eyebrow>
              <div className="divide-y divide-gray-50">
                {past.map((b) => <BookingRow key={b.id} b={b} />)}
              </div>
            </div>
          )}
          {cancelled.length > 0 && (
            <div>
              <button
                type="button"
                onClick={() => setShowCancelled((v) => !v)}
                className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-gray-500 hover:text-gray-900 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
                aria-expanded={showCancelled}
              >
                <span aria-hidden className={cx("transition-transform", showCancelled && "rotate-90")}>
                  <Icon name="next" inline />
                </span>
                Cancelled ({cancelled.length})
              </button>
              {showCancelled ? (
                <div className="divide-y divide-gray-50 mt-1.5">
                  {[...cancelled]
                    .sort((a, b) => b.check_in.localeCompare(a.check_in))
                    .map((b) => <BookingRow key={b.id} b={b} />)}
                </div>
              ) : (
                <p className="text-xs text-gray-400 mt-1.5">
                  Kept rather than deleted: the dates are free again, but the record of the
                  cancellation is part of the property's history.
                </p>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
