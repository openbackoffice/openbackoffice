import { api } from "@/lib/api";
import { openBlob, saveBlob } from "@/lib/blobFile";
import { formatDateTime as sharedDateTime } from "@/lib/datetime";
import type { LeaveRequestStatus } from "@/lib/types";

// Shared formatting + download helpers for the staff module (Session 4c).

export const EMPLOYMENT_TYPES = ["permanent", "part_time", "casual", "contractor"] as const;

export const EMPLOYMENT_TYPE_LABELS: Record<string, string> = {
  permanent: "Permanent",
  part_time: "Part-time",
  casual: "Casual",
  contractor: "Contractor",
};

export const DOC_TYPES = [
  "contract", "certificate", "UIF", "medical", "SARS", "work_permit",
  "id_copy", "police_clearance", "leave_request", "staff_data_sheet",
  "termination", "other",
] as const;

export const DOC_TYPE_LABELS: Record<string, string> = {
  contract: "Contract",
  certificate: "Certificate",
  UIF: "UIF",
  medical: "Medical",
  SARS: "SARS",
  work_permit: "Work permit",
  id_copy: "ID copy",
  police_clearance: "Police clearance",
  leave_request: "Leave request",
  staff_data_sheet: "Staff data sheet",
  termination: "End of employment",
  other: "Other",
};

export const TERMINATION_REASONS = [
  "mutual_agreement", "resignation", "dismissal", "retrenchment",
  "contract_expired", "retirement", "death", "other",
] as const;

export const TERMINATION_REASON_LABELS: Record<string, string> = {
  mutual_agreement: "Mutual agreement",
  resignation: "Resignation",
  dismissal: "Dismissal",
  retrenchment: "Retrenchment",
  contract_expired: "Contract expired",
  retirement: "Retirement",
  death: "Death",
  other: "Other",
};

export const LOG_TYPES = [
  "note", "warning", "praise", "meeting", "incident",
  "performance_review", "disciplinary", "resignation", "promotion",
] as const;

export const LOG_TYPE_LABELS: Record<string, string> = {
  note: "Note",
  warning: "Warning",
  praise: "Praise",
  meeting: "Meeting",
  incident: "Incident",
  performance_review: "Performance review",
  disciplinary: "Disciplinary",
  resignation: "Resignation",
  promotion: "Promotion",
};

export const LEAVE_STATUS_STYLE: Record<LeaveRequestStatus, string> = {
  draft: "text-gray-600 bg-gray-100 border-gray-200",
  submitted: "text-amber-800 bg-amber-50 border-amber-200",
  approved: "text-emerald-800 bg-emerald-50 border-emerald-200",
  rejected: "text-red-700 bg-red-50 border-red-200",
  cancelled: "text-gray-500 bg-gray-50 border-gray-200",
};

// Color per leave type on the absence calendar (one tenant per view — class 4 —
// so per-type coloring is the discriminating dimension, decision Session 4c).
// Session 14-A: re-stepped for the dark surface, same validated categorical set
// as the property palette in rentalsFormat (see the note there before editing).
// unpaid deliberately keeps a neutral gray — "no colour" is the point.
export const LEAVE_TYPE_COLORS: Record<string, string> = {
  annual: "#3987e5",                 // blue
  sick: "#c98500",                   // yellow
  family_responsibility: "#9085e9",  // violet
  personal: "#d55181",               // magenta
  unpaid: "#8c8c8c",                 // neutral — intentionally not a hue
  other: "#e66767",                  // red
  time_off_in_lieu: "#199e70",       // aqua (4h: spending earned credits)
};

export function leaveTypeColor(code: string): string {
  return LEAVE_TYPE_COLORS[code] ?? "#e66767";
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export { formatDate } from "@/lib/datetime";

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  // Through the shared helper: the API sends naive UTC without a zone suffix,
  // which a bare `new Date()` reads as local time (see lib/datetime.ts).
  return sharedDateTime(iso, {
    year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

// Authenticated blob download (pattern from Session 2.9): a plain <a href> would
// not carry the Bearer token, so fetch as blob and hand the object URL to the
// browser. `open` shows inline (PDFs), otherwise a download is triggered.
export async function fetchBlob(url: string, opts: { filename?: string; open?: boolean } = {}): Promise<void> {
  const load = () => api.get<Blob>(url, { responseType: "blob" }).then((r) => r.data);
  const name = opts.filename ?? "download";
  if (opts.open) await openBlob(load, name);
  else saveBlob(await load(), name);
}

/** Print a generated PDF without the detour through a viewer tab.
 *
 *  `fetchBlob(url, { open: true })` already avoids saving the file — it opens a
 *  tab — but the user still has to press Ctrl+P there and confirm twice, and on
 *  some browser settings the file lands in the download folder anyway. This
 *  loads the same PDF into an off-screen iframe and prints from there, so the
 *  system print dialog comes up on the click itself (DRUCK-1, the operator
 *  2026-09-11: "direkt aus erp drucken, nicht mehr umweg über speichern, dann
 *  drucken").
 *
 *  The frame is positioned off-screen rather than `display:none` or `hidden`:
 *  a frame that is not rendered has no print view in several engines and the
 *  call then does nothing at all — a button that silently does nothing is worse
 *  than the detour it replaced.
 *
 *  EVERY failure path falls back to opening the tab, and the return value says
 *  which way it went, so the caller can word its message honestly instead of
 *  claiming a print that did not happen. Firefox and some mobile engines refuse
 *  `print()` on a `blob:` PDF; that is expected, not an error.
 */
export async function printBlob(url: string): Promise<"printed" | "opened"> {
  const res = await api.get(url, { responseType: "blob" });
  const objectUrl = URL.createObjectURL(new Blob([res.data as BlobPart], { type: "application/pdf" }));

  const openInTab = (frame: HTMLIFrameElement): "opened" => {
    frame.remove();
    window.open(objectUrl, "_blank");
    setTimeout(() => URL.revokeObjectURL(objectUrl), 30_000);
    return "opened";
  };

  return new Promise<"printed" | "opened">((resolve) => {
    const frame = document.createElement("iframe");
    frame.setAttribute("aria-hidden", "true");
    frame.setAttribute("tabindex", "-1");
    frame.style.cssText = "position:fixed;left:-10000px;top:0;width:1px;height:1px;border:0;";
    frame.src = objectUrl;

    let settled = false;
    // If the PDF viewer never reports back, the click must still do something.
    const giveUp = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      resolve(openInTab(frame));
    }, 8_000);

    frame.onload = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(giveUp);
      try {
        const win = frame.contentWindow;
        if (!win) throw new Error("iframe has no content window");
        win.focus();
        win.print();
        // Revoked late and on a timer rather than right after print(): the
        // dialog may still be reading from the object URL, and tearing the
        // frame down underneath it blanks the preview mid-print.
        setTimeout(() => {
          frame.remove();
          URL.revokeObjectURL(objectUrl);
        }, 60_000);
        resolve("printed");
      } catch {
        resolve(openInTab(frame));
      }
    };

    document.body.appendChild(frame);
  });
}
