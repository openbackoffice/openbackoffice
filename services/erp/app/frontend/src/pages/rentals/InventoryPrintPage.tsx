import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, InventoryItem, Property, PropertyInventory } from "@/lib/types";
import Icon from "@/components/Icon";
import { Button } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";

/** The printable inventory sheet of one unit (GS-1).
 *
 *  Paper first: A4 portrait, three columns grouped by topic, a box per item,
 *  and the three things the operator asked for at the top and bottom — date, who
 *  checked, remarks. `?booking=<id>` prints the stay on the sheet, which is how
 *  the check-out checklist item links here.
 *
 *  Outside the app shell on purpose (no sidebar, no header), and coloured with
 *  plain black on white instead of the theme tokens: the tokens are a screen
 *  palette that flips with the user's theme, paper does not.
 */

function groupItems(items: InventoryItem[]): { section: string; items: InventoryItem[] }[] {
  const order: string[] = [];
  const map = new Map<string, InventoryItem[]>();
  for (const it of items) {
    if (!map.has(it.section)) {
      map.set(it.section, []);
      order.push(it.section);
    }
    map.get(it.section)!.push(it);
  }
  return order.map((section) => ({ section, items: map.get(section)! }));
}

function Blank({ label, value }: { label: string; value?: string }) {
  return (
    <div className="flex items-end gap-2 min-w-0">
      <span className="text-xs font-semibold whitespace-nowrap">{label}</span>
      <span className="flex-1 border-b border-black min-h-5 text-sm truncate">{value ?? ""}</span>
    </div>
  );
}

export default function InventoryPrintPage() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const bookingId = params.get("booking");

  const { data: property } = useQuery<Property>({
    queryKey: ["property", id],
    queryFn: () => api.get(`/properties/${id}`).then((r) => r.data),
  });
  const { data: inventory } = useQuery<PropertyInventory>({
    queryKey: ["property-inventory", Number(id)],
    queryFn: () => api.get(`/properties/${id}/inventory`).then((r) => r.data),
  });
  const { data: booking } = useQuery<Booking>({
    queryKey: ["booking", bookingId],
    queryFn: () => api.get(`/bookings/${bookingId}`).then((r) => r.data),
    enabled: Boolean(bookingId),
  });

  if (!property || !inventory) {
    return <div className="p-8 text-sm text-gray-500">Loading…</div>;
  }

  const groups = groupItems(inventory.items);
  const stay = booking
    ? `${booking.guest_name ?? "Guest"}, ${formatDate(booking.check_in)} to ${formatDate(booking.check_out)}`
    : undefined;

  return (
    <div className="min-h-screen bg-surface print:bg-white py-6 print:py-0">
      {/* Page geometry for the print dialog. Inline because it is a property
          of this one page, not of the app's stylesheet. */}
      <style>{`
        @page { size: A4 portrait; margin: 10mm; }
        @media print { html, body { background: #fff !important; } }
      `}</style>

      <div className="print:hidden max-w-[210mm] mx-auto px-4 mb-4 flex items-center justify-between gap-3">
        <Link to={`/rentals/${property.id}?tab=inventory`} className="text-sm text-accent-600 hover:underline">
          <Icon name="back" inline /> Back to {property.name}
        </Link>
        <Button variant="primary" onClick={() => window.print()} disabled={groups.length === 0}>
          Print
        </Button>
      </div>

      <article
        className={
          "mx-auto bg-white text-black w-full max-w-[210mm] p-[10mm] border border-black/20 " +
          "print:max-w-none print:p-0 print:border-0"
        }
      >
        <header className="mb-3">
          <div className="flex items-baseline justify-between gap-4">
            <h1 className="text-xl font-semibold">Inventory check · {property.name}</h1>
            {inventory.updated_at && (
              <span className="text-xs text-black/60 whitespace-nowrap">
                List as of {formatDate(inventory.updated_at)}
              </span>
            )}
          </div>
          <div className="grid grid-cols-3 gap-4 mt-3">
            <Blank label="Date" />
            <Blank label="Checked by" />
            <Blank label="Stay" value={stay} />
          </div>
          <p className="text-xs text-black/60 mt-2">
            Tick what is there and in order. Write anything missing, broken or worn under Remarks.
          </p>
        </header>

        {groups.length === 0 ? (
          <p className="text-sm">This unit has no inventory list yet.</p>
        ) : (
          <div className="columns-3 gap-6">
            {groups.map((g) => (
              <section key={g.section} className="mb-3 break-inside-avoid-column">
                <h2 className="text-xs font-bold uppercase tracking-wide border-b border-black pb-0.5 mb-1">
                  {g.section}
                </h2>
                <ul>
                  {g.items.map((it) => (
                    <li key={it.id} className="flex items-start gap-1.5 text-xs leading-snug py-px break-inside-avoid">
                      <span aria-hidden className="mt-0.5 h-3 w-3 shrink-0 border border-black" />
                      <span className="flex-1 min-w-0">{it.name}</span>
                      {it.quantity && <span className="tabular-nums whitespace-nowrap">{it.quantity}</span>}
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        )}

        <footer className="mt-4 break-inside-avoid">
          <h2 className="text-xs font-bold uppercase tracking-wide mb-1">Remarks</h2>
          <div className="space-y-5">
            {[0, 1, 2, 3, 4].map((i) => <div key={i} className="border-b border-black/60 h-1" />)}
          </div>
        </footer>
      </article>
    </div>
  );
}
