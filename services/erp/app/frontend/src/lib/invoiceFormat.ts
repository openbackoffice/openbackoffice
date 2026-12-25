import { api } from "@/lib/api";

import type { ComponentProps } from "react";
import type { Badge } from "@/components/ui";
import { appLocale } from "@/lib/regional";

type BadgeTone = NonNullable<ComponentProps<typeof Badge>["tone"]>;

/* Status vocabulary, shared by the finance lists, the two detail pages and the
 * financial section on a contact. Listed in workflow order, which is also the
 * order the filter chips and the "By status" sort use.
 *
 * 'closed' was removed in Session 14-B (D64): it said nothing paid did not
 * already say. Existing rows were merged into paid by migration e8c2f4a17b93. */
/* "partially_paid" is not a workflow status — it comes off the payment sum
 * (D80) and rides in this list purely so the filter chips can offer it. the operator
 * 2026-07-28: "es zeigt die rechnung NICHT als partially paid in der übersicht,
 * man muss reingehen um still outstanding zu finden". The backend accepts it in
 * ?status= for exactly this reason. It sits before "paid" because that is the
 * order money moves in. */
export const INVOICE_STATUSES = ["draft", "sent", "overdue", "reminded", "partially_paid", "paid"] as const;

// Incoming invoices have their own, smaller set (draft → approved → paid).
export const INCOMING_STATUSES = ["draft", "approved", "partially_paid", "paid"] as const;

/* "Open" is the default view (D65, the operator 2026-07-26): everything that still
 * wants work — everything except paid.
 *
 * FB1 NARROWS IT ON THE OUTGOING SIDE: drafts come out of the default.
 *
 * D65's reasoning ("an unsent draft is unfinished work exactly like an unpaid
 * invoice") held while a draft was something you had just made and were about
 * to send. Recurring runs broke that: one twelve-month generation puts eleven
 * drafts dated up to a year ahead into the table, and they are not work — not
 * this month. the operator’s 2026-07-29 mis-send is what it looks like when they are
 * mixed in with the live ones.
 *
 * The drafts did not become invisible, they became quiet: the "Draft" chip is
 * one click away with its count on it, and every generated draft now raises a
 * dated "Send invoice X" task on the day it is due to go out. Hiding them
 * without that reminder would have been a way to forget them.
 *
 * INCOMING KEEPS ITS DRAFTS. There, a draft is a supplier bill that landed in
 * the intake folder and has not been approved yet — the most actionable row on
 * the screen, not a scheduled future one. Same word, opposite meaning. */
export const OPEN_INVOICE_STATUSES: readonly string[] = INVOICE_STATUSES.filter(
  (s) => s !== "paid" && s !== "draft",
);
export const OPEN_INCOMING_STATUSES: readonly string[] = INCOMING_STATUSES.filter((s) => s !== "paid");

export const INVOICE_STATUS_TONE: Record<string, BadgeTone> = {
  draft: "neutral",
  sent: "info",
  overdue: "danger",
  reminded: "warning",
  partially_paid: "info",
  paid: "success",
};

export const INCOMING_STATUS_TONE: Record<string, BadgeTone> = {
  draft: "neutral",
  approved: "warning",
  partially_paid: "info",
  paid: "success",
};

/* Which status a row may move to next, mirroring ALLOWED_TRANSITIONS in
 * app/api/v1/invoices.py. The list and the detail page both offered this menu
 * from their own copy of the map; one copy here so they cannot drift apart.
 * draft -> sent goes through the dedicated /send endpoint, everything else
 * through PUT /status. */
// "paid" left both maps in D80 (2026-07-28): it is no longer a status anyone
// sets, it is what the recorded payments add up to. Settling is a payment now —
// one click on the header for the whole amount, the Payments card for the rest.
export const INVOICE_TRANSITIONS: Record<string, string[]> = {
  draft: ["sent"],
  sent: ["overdue", "reminded"],
  overdue: ["reminded", "sent"],
  reminded: ["overdue", "sent"],
  paid: [],
};

export const INCOMING_TRANSITIONS: Record<string, string[]> = {
  draft: ["approved"],
  approved: ["draft"],
  paid: [],
};

/** Label for a status menu entry. */
export function transitionLabel(from: string, to: string): string {
  if (from === "approved" && to === "draft") return "Back to draft";
  return `Mark as ${to}`;
}

/** How a status reads on screen. Only "partially_paid" needs translating —
 *  every other value is already its own label, and the underscore would
 *  otherwise leak into chips and badges as "Partially_paid". */
const STATUS_LABEL: Record<string, string> = {
  partially_paid: "Part paid",
};

export function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status;
}

export function formatMoney(amount: string, currency: string) {
  return `${currency} ${Number(amount).toLocaleString(appLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatDate(iso: string) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString(appLocale(), { day: "2-digit", month: "short", year: "numeric" });
}

export async function openInvoicePdf(invoiceId: number) {
  const res = await api.get(`/invoices/${invoiceId}/pdf`, { responseType: "blob" });
  const url = URL.createObjectURL(new Blob([res.data], { type: "application/pdf" }));
  window.open(url, "_blank");
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// Saves the PDF as a file (used by the Send flow so it can be attached to the
// prepared email) instead of opening a viewer tab.
export async function downloadInvoicePdf(invoiceId: number, invoiceNumber: string) {
  const res = await api.get(`/invoices/${invoiceId}/pdf`, { responseType: "blob" });
  const url = URL.createObjectURL(new Blob([res.data], { type: "application/pdf" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `${invoiceNumber}.pdf`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** Whether `external_ref` holds something a browser can open.
 *
 * The field carries two shapes since Session 25: a OneDrive web link (picked or
 * pasted by a person) and the rclone-style PATH of a document the folder
 * watcher found (`onedrive:Project OpenBackoffice/…/invoice.pdf`). Both are
 * pointers to the same kind of thing, so they share the column — but rendering
 * the second as an anchor produces a link that goes nowhere.
 */
export function isDocumentUrl(ref: string | null | undefined): boolean {
  return !!ref && /^https?:\/\//i.test(ref.trim());
}

/** The third `external_ref` shape (FB5): a document read out of a mail
 *  attachment, stored as `mail:<mail id>/<filename>`.
 *
 *  Unlike the rclone path this one IS navigable — just inside the app rather
 *  than out on the web, which is why it cannot go through `isDocumentUrl`.
 *  Returns null for the other two shapes, so a caller can fall through to the
 *  OneDrive rendering without a second test. */
export function mailRef(
  ref: string | null | undefined,
): { mailId: number; filename: string } | null {
  const match = /^mail:(\d+)\/(.+)$/.exec((ref ?? "").trim());
  if (!match) return null;
  return { mailId: Number(match[1]), filename: match[2] };
}
