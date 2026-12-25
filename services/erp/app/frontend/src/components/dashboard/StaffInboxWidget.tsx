import { shortCompanyName } from "@/lib/tenantFormat";
import { useNavigate } from "react-router-dom";
import { useInboxSummary } from "@/components/staff/StaffNav";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { cx } from "@/components/ui";
import type { InboxSummaryPerson } from "@/lib/types";

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  const chars = parts.length >= 2 ? [parts[0][0], parts[parts.length - 1][0]] : [parts[0][0]];
  return chars.join("").toUpperCase();
}

// Round head with the person's initials and the notification dot. There is no
// photo yet because employees have no image field; when one exists this is the
// single place that has to learn about it, and everything else keeps working.
function Head({ person, onOpen }: { person: InboxSummaryPerson; onOpen: () => void }) {
  const what = person.kind === "approval" ? "leave request" : "kiosk report";
  return (
    <button
      type="button"
      onClick={onOpen}
      title={`${person.name}, ${what} waiting`}
      aria-label={`${person.name}, ${what} waiting. Open the staff inbox.`}
      className="relative flex-shrink-0 rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500"
    >
      <span
        className={cx(
          "flex items-center justify-center w-9 h-9 rounded-full text-xs font-semibold",
          "border transition-colors",
          person.kind === "approval"
            ? "bg-accent-50 text-accent-700 border-accent-200 hover:bg-accent-100"
            : "bg-gray-100 text-gray-700 border-gray-200 hover:bg-gray-50",
        )}
      >
        {initials(person.name)}
      </span>
      <span
        className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 rounded-full bg-red-500 border-2 border-card"
        aria-hidden
      />
    </button>
  );
}

// Staff pendings tile (D17, widened by D61): counts for BOTH companies plus the
// names behind them. A bare number told nobody who was waiting, which is what
// the operator hit when he used the board (2026-07-26). Clicking a head opens the
// inbox where that request lives.
//
// The leave type and the note deliberately do not travel with it; that part of
// D17 stands, because it is the health information.
export default function StaffInboxWidget() {
  const navigate = useNavigate();
  const { data } = useInboxSummary();
  const tenants = data?.tenants ?? [];
  const total = tenants.reduce((n, t) => n + t.pending_approvals + t.new_kiosk_items, 0);
  const withPeople = tenants.filter((t) => t.people.length > 0);

  return (
    <WidgetCard title="Staff inbox" linkTo="/staff/inbox" linkLabel="Open inbox">
      {!data ? (
        <WidgetNote>Loading…</WidgetNote>
      ) : total === 0 ? (
        <WidgetNote>Nothing waiting.</WidgetNote>
      ) : (
        <div className="space-y-3">
          <div className="flex items-baseline gap-2">
            <span className="text-3xl font-semibold text-red-500 tabular-nums">{total}</span>
            <span className="text-sm text-gray-500">
              waiting for a decision
            </span>
          </div>
          {withPeople.map((t) => (
            <div key={t.tenant_id} className="min-w-0">
              <p className="text-xs text-gray-400 mb-1.5 truncate">
                {shortCompanyName(t.display_name)}
                <span className="text-gray-500">
                  {" · "}
                  {t.pending_approvals} approval{t.pending_approvals === 1 ? "" : "s"}
                  {t.new_kiosk_items > 0 && `, ${t.new_kiosk_items} kiosk`}
                </span>
              </p>
              <div className="flex items-center gap-2 flex-wrap">
                {t.people.map((person, i) => (
                  <Head
                    key={`${person.kind}-${person.employee_id ?? "x"}-${i}`}
                    person={person}
                    onOpen={() => navigate("/staff/inbox")}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </WidgetCard>
  );
}
