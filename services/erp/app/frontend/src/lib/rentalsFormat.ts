import type { BedSetup, GuestTouchpoint } from "@/lib/types";
import type { BookingSource, BookingStatus, ChecklistAnchor, ChecklistItemKind, LedgerEntryType } from "@/lib/types";
import { appLocale } from "@/lib/regional";

// Shared formatting helpers for the rentals module (Session 6). Generic
// helpers (formatDate, fetchBlob, …) live in staffFormat and are
// imported from there — no duplicates.

export const BOOKING_SOURCE_LABELS: Record<BookingSource, string> = {
  manual: "Manual",
  ical_airbnb: "Airbnb",
  ical_booking: "Booking.com",
  nightsbridge_mail: "NightsBridge mail",
};

export const BOOKING_STATUS_LABELS: Record<BookingStatus, string> = {
  confirmed: "Confirmed",
  completed: "Completed",
  cancelled: "Cancelled",
  blocked: "Blocked",
};

// Labels for the channel SUGGESTIONS only — channel itself is free text and
// renders verbatim when it is not one of these.
export const BOOKING_CHANNEL_LABELS: Record<string, string> = {
  direct: "Direct",
  airbnb: "Airbnb",
  booking_com: "Booking.com",
  referral: "Referral",
};

export function channelLabel(channel: string): string {
  return BOOKING_CHANNEL_LABELS[channel] ?? channel;
}

export const BOOKING_STATUS_STYLE: Record<BookingStatus, string> = {
  confirmed: "text-emerald-800 bg-emerald-50 border-emerald-200",
  completed: "text-gray-600 bg-gray-100 border-gray-200",
  cancelled: "text-red-700 bg-red-50 border-red-200",
  blocked: "text-slate-700 bg-slate-100 border-slate-300",
};

// Mirror of the backend whitelist (LEDGER_CATEGORIES in property_ledger.py) —
// the category select depends on the chosen entry type.
export const LEDGER_CATEGORIES: Record<LedgerEntryType, string[]> = {
  income: ["airbnb", "booking_com", "direct", "other"],
  expense: [
    "utilities_electricity", "utilities_water",
    "maintenance", "repair", "insurance", "other",
  ],
  investment: ["acquisition", "renovation", "furnishing", "equipment"],
};

export const LEDGER_TYPE_LABELS: Record<LedgerEntryType, string> = {
  investment: "Investment",
  income: "Income",
  expense: "Expense",
};

export const LEDGER_CATEGORY_LABELS: Record<string, string> = {
  airbnb: "Airbnb",
  booking_com: "Booking.com",
  direct: "Direct",
  utilities_electricity: "Electricity",
  utilities_water: "Water",
  maintenance: "Maintenance",
  repair: "Repair",
  insurance: "Insurance",
  acquisition: "Acquisition",
  renovation: "Renovation",
  furnishing: "Furnishing",
  equipment: "Equipment",
  other: "Other",
};

export const CHECKLIST_KIND_LABELS: Record<ChecklistItemKind, string> = {
  generic: "Generic",
  meter_reading_start: "Meter reading (start)",
  meter_reading_end: "Meter reading (end)",
  inventory_check: "Inventory check (print link)",
  // GS-IND-OFF: true with the switch either way. Paper is the rule since
  // 2026-10-10; a matched online form still ticks the item by itself.
  indemnity: "Indemnity (paper at check-in, online ticks itself)",
};

export const CHECKLIST_ANCHOR_LABELS: Record<ChecklistAnchor, string> = {
  check_in: "Check-in",
  check_out: "Check-out",
};

// The per-unit calendar colour moved to lib/calendarColors.ts in GS-2: it is
// data on the unit now, with the old id rule as the fallback.

/** "12.5 kWh × R 3.4567 = R 43.21" — the derived cost preview next to the
 *  meter inputs. PREPAID meters count DOWN (remaining credit), so consumption
 *  = start − end. Returns null while a value is missing or end > start. */
export function meterCost(
  start: string | null, end: string | null, price: string | null,
): { delta: number; cost: number } | null {
  if (start === null || end === null || price === null) return null;
  const s = Number(start);
  const e = Number(end);
  const p = Number(price);
  if (Number.isNaN(s) || Number.isNaN(e) || Number.isNaN(p) || e > s) return null;
  return { delta: s - e, cost: (s - e) * p };
}

// ── The building/unit tree (Session RS) ─────────────────────────

/** How a rentable unit is named on screen — in the list, the calendar, the
 *  booking list and the detail page.
 *
 *  the operator’s answer in the RS scope-sync (2026-08-15): the HOUSE carries the
 *  internal name (`Pumba`, `Dumbo`), and every bookable apartment or room
 *  carries the name it has on the booking platforms (`the town Escape`,
 *  `Feynbos Apartment Bergview`). The unit's OWN name is therefore what a
 *  reader sees — those names identify themselves, and a guest booked under
 *  exactly that one.
 *
 *  This function exists even though it is currently a single field access, and
 *  that is the point: it is the ONE place that decides. Switching to a composed
 *  form ("Dumbo — Feynbos Apartment Bergview") is a change here, plus a twin in
 *  `calendar_aggregator.py`, which labels its entries in the BACKEND. Today
 *  that twin is deliberately NOT built — with the unit's own name the
 *  aggregator needs no change at all, and an unused indirection there would be
 *  a second place to keep in step for nothing.
 *
 *  `root` is accepted so callers can pass what they have without the signature
 *  changing later. */
export function unitLabel(
  prop: { name: string },
  _root?: { name: string } | null,
): string {
  return prop.name;
}

/** Human wording for the five inheritable fields, for the "inherited from the
 *  building" markers on a unit's master data. Keys mirror
 *  `services/property_tree.INHERITED_FIELDS`. */
export const INHERITED_FIELD_LABELS: Record<string, string> = {
  address: "Address",
  google_maps_url: "Map link",
  guest_booklet_url: "Guest booklet",
  electricity_meter_number: "Meter no.",
  electricity_price_per_kwh: "Price / kWh",
};

export function formatPct(value: string | null): string {
  if (value === null) return "—";
  const n = Number(value);
  if (Number.isNaN(n)) return value;
  return `${n.toLocaleString(appLocale(), { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;
}

// ── Guest-communication automation (Session 9) ──────────────────

export const TOUCHPOINT_LABELS: Record<GuestTouchpoint, string> = {
  // "(on request)" was "(sent by hand)" until GUEST-COMM-2, when "sent by hand"
  // came to mean a message pasted into a chat and marked as sent.
  on_booking: "Booking confirmed (on request)",
  before_7d: "7 days before arrival",
  before_1d: "Day before arrival",
  during_stay: "During the stay",
  after_3d: "3 days after departure",
  review_7d: "Review request, 7 days after departure",
  indemnity_reminder: "Indemnity reminder (on request)",
  bitcoin_payment: "Bitcoin payment link (on request)",
  // RENT-FIN-3
  before_7d_beds: "7 days before arrival, with the bed question (automatic)",
  balance_reminder: "Payment reminder (sent by you, with a fresh card link)",
};

/** RENT-FIN-3: the guest's bed answer, as the week sheet and the calendar
 *  print it. Null = not answered yet: the unit is made up as a double. */
export const BED_SETUP_LABELS: Record<BedSetup, string> = {
  double: "double",
  two_singles: "two singles",
};

export function bedsLine(setup: BedSetup | null): string {
  return setup ? `Beds: ${BED_SETUP_LABELS[setup]}` : "Beds: not confirmed (double)";
}

export const AUTOMATION_MODE_LABELS: Record<string, string> = {
  off: "Off",
  full_series: "Full series",
  custom: "Custom",
};

/** HK-1b: "15:00:00" → "15:00". A stay's agreed time, or the house rule. */
export function hhmm(value: string | null | undefined): string {
  return value ? value.slice(0, 5) : "";
}

/** "15:00" for an agreed time, "15:00 (standard)" for the house rule. */
export function stayTimeLabel(effective: string, isSet: boolean): string {
  return isSet ? hhmm(effective) : `${hhmm(effective)} (standard)`;
}

/** RENT-FIN-3: touchpoints that send the repo's suggested text while nobody
 *  has saved one (`SUGGESTED_FALLBACK` in services/guest_automation.py). */
export const SUGGESTED_FALLBACK: readonly GuestTouchpoint[] = ["before_7d_beds", "balance_reminder"];

/** The unit's initials, for a bar too narrow for its name (CAL-DENSE-1).
 *
 *  "Mountain Side Studio" → "MSS", "Nature Retreat (Cottage)" → "NR". The
 *  parenthetical is dropped: it qualifies the unit and is the first thing a
 *  human leaves out when short of room. Colour carries the unit anyway — this
 *  is the reminder, not the identifier. */
export function unitShort(name: string | null | undefined): string {
  const base = (name ?? "?").replace(/\([^)]*\)/g, " ").trim();
  const words = base.split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0].slice(0, 4);
  return words.map((w) => w[0]).join("").toUpperCase().slice(0, 3);
}

/** "Jonas Brugnoli" → "Jonas B." — a name that still names someone in the
 *  width a one-night bar has. */
export function shortName(name: string | null | undefined): string {
  const parts = (name ?? "").trim().split(/\s+/).filter(Boolean);
  if (parts.length <= 1) return parts[0] ?? "";
  return `${parts[0]} ${parts[parts.length - 1][0]}.`;
}

/** Whether this unit is read per guest at all (OWN-ELEC, 2026-12-21).
 *
 *  the operator’s studios now draw their electricity through our own connection, so
 *  nothing is read off a prepaid meter per stay any more. Rather than tear the
 *  feature out of the product, the meter NUMBER on the unit is the switch: no
 *  number, no reading inputs and no reading reminders. `PropertyOut` already
 *  carries the EFFECTIVE value (a unit inherits its building's number), so a
 *  building-wide meter still switches its units on.
 *
 *  The price per kWh is deliberately NOT part of the test: a unit can carry a
 *  tariff for the yearly bill without anyone reading its meter per guest. */
export function hasPrepaidMeter(property: { electricity_meter_number: string | null } | null | undefined): boolean {
  return Boolean(property?.electricity_meter_number?.trim());
}
