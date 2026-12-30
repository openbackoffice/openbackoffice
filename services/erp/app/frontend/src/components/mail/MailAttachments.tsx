import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, isTimeout, TIMEOUT_MESSAGE } from "@/lib/api";
import type { IncomingInvoice, MailAttachment } from "@/lib/types";
import { saveBlob } from "@/lib/blobFile";
import { formatBytes } from "@/lib/mailFormat";
import { useAuth } from "@/contexts/AuthContext";
import { useIsMobile } from "@/lib/useIsMobile";
import { useToast } from "@/components/Toast";
import Icon, { type IconName } from "@/components/Icon";
import { Button, Field, Input, OverflowMenu, SHEET_ROW, Sheet, cx } from "@/components/ui";

/** What the OCR scanner can rasterize (backend: document_scanner.rasterize).
 *  Offering "read as invoice" on a .docx would be a button that always fails. */
const SCANNABLE = ["application/pdf", "image/jpeg", "image/png", "image/webp"];

/** The document scanner's reply, split into the shapes it can take. FB10
 *  made the "not an invoice" case a machine-readable object so the override
 *  buttons unlock on `error_code`, never on the 422 or the message text — a
 *  bare 422 is also FastAPI's own validation status.
 *
 *  ⚠️ A TIMEOUT IS THE FOURTH CASE AND IT HAS NO STATUS CODE (Session HRT,
 *  B.3). The three the scanner can return are 503, 422 and 502, and every one
 *  of them arrives with `error.response`. A request that ran out of patience
 *  never got a response at all, so it used to fall through to the last line and
 *  read as "The attachment could not be read as an invoice." That sentence is
 *  wrong in the way that costs the most: it says the DOCUMENT is the problem,
 *  which sends the reader to re-export the PDF instead of looking at the
 *  server. Given that a hanging scan is the open incident of 2026-08-12, that
 *  is the one misdiagnosis this file must not offer. */
function parseInvoiceError(e: unknown): { code?: string; message: string } {
  if (isTimeout(e)) return { code: "timeout", message: TIMEOUT_MESSAGE };
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const d = detail as { error_code?: string; message?: string };
    return { code: d.error_code, message: d.message || "This document could not be read as an invoice." };
  }
  if (typeof detail === "string" && detail.trim()) return { message: detail };
  return { message: "The attachment could not be read as an invoice." };
}

function todayISO(): string {
  return new Date().toISOString().slice(0, 10);
}

/** The payment-slip confirmation panel's state: the draft that was created, and
 *  the three fields the user confirms before it is recorded as paid. */
interface SlipDraft {
  invoiceId: number;
  amount: string;
  paidOn: string;
  paidBy: string;
  payers: string[];
  reviewReason: string | null;
}

/** Contact details a scan read off an attachment (FB10 Teil 2). Suggestions:
 *  the panel shows them, the CRM form receives them, a person presses Save. */
interface ScannedContact {
  name: string | null;
  address: string | null;
  email: string | null;
  phone: string | null;
  vat_number: string | null;
  registration_no: string | null;
  match: { company_id: number | null; person_id: number | null; name: string; score: number } | null;
}

/** What reading one of the attachments has led to. At most one at a time. */
type Result =
  | { kind: "error"; att: MailAttachment; code?: string; message: string }
  | { kind: "contact"; att: MailAttachment; contact: ScannedContact }
  | { kind: "slip"; att: MailAttachment; slip: SlipDraft; error?: string };

const TITLES = { error: "Could not read it", contact: "Contact details read", slip: "Record as a paid expense" };

function fileIcon(att: MailAttachment): IconName {
  return att.mime_type.startsWith("image/") ? "image" : "file";
}

/** The files of a mail: ONE row under the sender, above the text.
 *
 *  Above since FB10 Teil 2 (the operator): the attachment is usually the reason the mail
 *  is open at all. One row since 2026-12-30: every file brought three buttons
 *  along, and on a phone they stood as four lines between the subject and the
 *  first word. Opening the file is a tap on it, reading an invoice is beside it,
 *  and the two rarer things it can be are behind its dots. */
export default function MailAttachments({ attachments }: { attachments: MailAttachment[] }) {
  const toast = useToast();
  const navigate = useNavigate();
  const isMobile = useIsMobile();
  const { can } = useAuth();
  /** The file being read, and what for. */
  const [busy, setBusy] = useState<{ id: number; label: string } | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [menuFor, setMenuFor] = useState<MailAttachment | null>(null);
  if (attachments.length === 0) return null;

  async function download(att: MailAttachment) {
    try {
      const { data } = await api.get(`/mail/attachments/${att.id}/download`, { responseType: "blob" });
      saveBlob(data, att.filename);
    } catch {
      toast("Download failed; the file may be missing on disk.", "error");
    }
  }

  /** Read this attachment into a draft incoming invoice (FB5).
   *
   * Manual by decision: a scan costs a vision call, and only a person looking
   * at the mail knows the PDF is a bill rather than a statement. Lands on the
   * draft either way — including when it was already read once, where the
   * useful answer is "it is over here", not an error.
   *
   * `override` is the FB10 human waiver: when the classifier said "not an
   * invoice" and the person knows the quotation is what they pay from, "invoice"
   * files it as a quotation. */
  async function readAsInvoice(att: MailAttachment, override = false) {
    setBusy({ id: att.id, label: override ? "Filing…" : "Reading…" });
    try {
      const { data } = await api.post<{ invoice_id: number; already_existed: boolean; needs_review: boolean }>(
        `/mail/attachments/${att.id}/read-as-invoice${override ? "?read_as=invoice" : ""}`,
      );
      toast(
        data.already_existed
          ? "This attachment was already read; opening the draft."
          : override
            ? "Filed as a quotation. Check the fields before approving."
            : data.needs_review
              ? "Draft created, with a few fields to check."
              : "Draft incoming invoice created.",
      );
      navigate(`/finance/incoming/${data.invoice_id}`);
    } catch (e) {
      setResult({ kind: "error", att, ...parseInvoiceError(e) });
    } finally {
      setBusy(null);
    }
  }

  /** Start the "record as a paid expense" flow (FB10, IMP2). One scan: it files
   * the slip as a payment_slip draft, then reads it back to pre-fill the amount
   * and date. The user confirms three fields; nothing is paid until they do.
   *
   * It has a door of its own since FB10 Teil 2. It used to appear only when the
   * classifier had said "not an invoice", and a proof of payment that LOOKS like
   * one is accepted, files itself as a normal draft, and the door never showed.
   * The person knows what they are holding before the scan. */
  async function startPaymentSlip(att: MailAttachment) {
    setBusy({ id: att.id, label: "Reading…" });
    try {
      const { data } = await api.post<{ invoice_id: number }>(
        `/mail/attachments/${att.id}/read-as-invoice?read_as=payment_slip`,
      );
      const [draft, payers] = await Promise.all([
        api.get<IncomingInvoice>(`/incoming-invoices/${data.invoice_id}`),
        api.get<string[]>(`/payments/payers`),
      ]);
      setResult({
        kind: "slip",
        att,
        slip: {
          invoiceId: data.invoice_id,
          amount: draft.data.amount,
          paidOn: draft.data.issue_date || todayISO(),
          paidBy: "",
          payers: payers.data,
          reviewReason: draft.data.review_reason,
        },
      });
    } catch (e) {
      setResult({ kind: "error", att, ...parseInvoiceError(e) });
    } finally {
      setBusy(null);
    }
  }

  /** Read the letterhead into a CRM card (FB10 Teil 2, the operator’s addition).
   *
   * Cheap because the scanner already returns the whole address block for
   * invoices — this only points it at the address book instead of the books.
   * Creates nothing: it opens a prefilled contact form, and Save is a person's
   * decision, not a scan's. */
  async function readAsContact(att: MailAttachment) {
    setBusy({ id: att.id, label: "Reading…" });
    try {
      const { data } = await api.post<ScannedContact>(`/mail/attachments/${att.id}/read-as-contact`);
      setResult({ kind: "contact", att, contact: data });
    } catch (e) {
      setResult({ kind: "error", att, ...parseInvoiceError(e) });
    } finally {
      setBusy(null);
    }
  }

  async function confirmSlip(att: MailAttachment, slip: SlipDraft) {
    setBusy({ id: att.id, label: "Recording…" });
    try {
      await api.post(`/incoming-invoices/${slip.invoiceId}/record-payment`, {
        amount: slip.amount,
        paid_on: slip.paidOn,
        paid_by: slip.paidBy.trim() || null,
      });
      toast("Recorded as a paid expense.");
      navigate(`/finance/incoming/${slip.invoiceId}`);
    } catch (e) {
      // Keep the panel open so the amount can be fixed (e.g. a slip whose total
      // the scan could not read comes back as 0).
      setResult({ kind: "slip", att, slip, error: parseInvoiceError(e).message });
    } finally {
      setBusy(null);
    }
  }

  // Hidden without finance:manage rather than failing on click — the backend
  // checks it too (that is the gate; this is the courtesy). Reading a document
  // into the address book is a CRM write and has its own gate: Finance access
  // must not be the key to it.
  const canRead = (att: MailAttachment) => SCANNABLE.includes(att.mime_type) && can("finance", "manage");
  const canFileContact = (att: MailAttachment) => SCANNABLE.includes(att.mime_type) && can("contacts", "manage");
  const more = (att: MailAttachment) => [
    ...(canRead(att) ? [{ label: "Record as a paid expense", onSelect: () => void startPaymentSlip(att) }] : []),
    ...(canFileContact(att) ? [{ label: "Read as contact", onSelect: () => void readAsContact(att) }] : []),
  ];

  const panel = result && (
    <ResultPanel
      result={result}
      busy={busy !== null}
      onClose={() => setResult(null)}
      onSlip={(slip) => result.kind === "slip" && setResult({ ...result, slip })}
      onConfirmSlip={() => result.kind === "slip" && void confirmSlip(result.att, result.slip)}
      onReadAnyway={() => void readAsInvoice(result.att, true)}
    />
  );

  return (
    <div>
      <div
        role="list"
        aria-label="Attachments"
        className={cx("flex gap-2", isMobile ? "-mx-4 overflow-x-auto px-4 py-1 no-scrollbar" : "flex-wrap")}
      >
        {attachments.map((att) => {
          const items = more(att);
          const reading = busy?.id === att.id;
          return (
            <span key={att.id} role="listitem" className="flex flex-shrink-0 items-center">
              <span className="flex h-9 items-center rounded-lg border border-border bg-card text-sm md:h-8 md:text-xs">
                <button
                  type="button"
                  onClick={() => void download(att)}
                  title={`Download ${att.filename}`}
                  className="flex h-full items-center gap-2 rounded-lg pl-2.5 pr-2 hover:bg-card-raised focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                >
                  <Icon name={fileIcon(att)} className="h-4 w-4 text-gray-500" />
                  <span className="max-w-44 truncate text-gray-800">{att.filename}</span>
                  <span className="text-xs text-gray-500">{formatBytes(att.size_bytes)}</span>
                </button>
                {items.length > 0 &&
                  (isMobile ? (
                    <button
                      type="button"
                      aria-haspopup="dialog"
                      aria-label={`More for ${att.filename}`}
                      onClick={() => setMenuFor(att)}
                      className="flex h-full w-9 items-center justify-center border-l border-border text-gray-500"
                    >
                      <Icon name="more" className="h-4 w-4" />
                    </button>
                  ) : (
                    <OverflowMenu quiet label={`More for ${att.filename}`} items={items} />
                  ))}
              </span>
              {canRead(att) && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => void readAsInvoice(att)}
                  disabled={busy !== null}
                  title="Read this document and create a draft incoming invoice"
                >
                  {reading ? busy.label : "Read as invoice"}
                </Button>
              )}
            </span>
          );
        })}
      </div>

      {menuFor && (
        <Sheet title={menuFor.filename} onClose={() => setMenuFor(null)} flush>
          {[
            { label: "Download", icon: "download" as const, onSelect: () => void download(menuFor) },
            ...(canRead(menuFor)
              ? [{ label: "Read as invoice", icon: "file" as const, onSelect: () => void readAsInvoice(menuFor) }]
              : []),
            ...more(menuFor).map((item) => ({
              ...item,
              icon: item.label === "Read as contact" ? ("user" as const) : ("check" as const),
            })),
          ].map((item) => (
            <button
              key={item.label}
              type="button"
              className={SHEET_ROW}
              onClick={() => {
                setMenuFor(null);
                item.onSelect();
              }}
            >
              <Icon name={item.icon} className="h-5 w-5 text-gray-500" />
              {item.label}
            </button>
          ))}
        </Sheet>
      )}

      {result &&
        (isMobile ? (
          <Sheet title={TITLES[result.kind]} onClose={() => setResult(null)}>
            {panel}
          </Sheet>
        ) : (
          <div className="mt-2 max-w-sm space-y-3 rounded-lg border border-border bg-card px-3 py-3">
            <p className="text-sm font-medium text-gray-900">{TITLES[result.kind]}</p>
            {panel}
          </div>
        ))}
    </div>
  );
}

function ResultPanel({
  result,
  busy,
  onClose,
  onSlip,
  onConfirmSlip,
  onReadAnyway,
}: {
  result: Result;
  busy: boolean;
  onClose: () => void;
  onSlip: (slip: SlipDraft) => void;
  onConfirmSlip: () => void;
  onReadAnyway: () => void;
}) {
  const navigate = useNavigate();

  /** Hand the read fields to the contact form. Company by default: a letterhead
   *  names a business far more often than an individual (the same call the CRM
   *  matcher makes). The person form gets the name split on the last space —
   *  wrong for a few names, and visible in an editable field either way. */
  function createContact(contact: ScannedContact, kind: "company" | "person") {
    const name = (contact.name || "").trim();
    const cut = name.lastIndexOf(" ");
    const shared = { primary_email: contact.email || "", phone: contact.phone || "" };
    navigate(kind === "company" ? "/contacts/companies/new" : "/contacts/persons/new", {
      state: {
        prefill:
          kind === "company"
            ? {
                ...shared,
                name,
                primary_address: contact.address || "",
                vat_number: contact.vat_number || "",
                registration: contact.registration_no || "",
              }
            : {
                ...shared,
                first_name: cut > 0 ? name.slice(0, cut) : name,
                last_name: cut > 0 ? name.slice(cut + 1) : "",
                address: contact.address || "",
              },
      },
    });
  }

  if (result.kind === "error") {
    return (
      <div className="space-y-3 text-sm">
        <p className="text-gray-700">{result.message}</p>
        <div className="flex flex-wrap gap-2">
          {result.code === "not_an_invoice" && (
            <Button onClick={onReadAnyway} disabled={busy}>
              Read as invoice anyway
            </Button>
          )}
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
        </div>
      </div>
    );
  }

  if (result.kind === "contact") {
    const { contact } = result;
    const read: [string, string | null][] = [
      ["Name", contact.name],
      ["Email", contact.email],
      ["Phone", contact.phone],
      ["Address", contact.address],
      ["VAT", contact.vat_number],
    ];
    return (
      <div className="space-y-3 text-sm">
        <dl className="space-y-1">
          {read.map(([label, value]) =>
            value ? (
              <div key={label} className="flex gap-3">
                <dt className="w-16 flex-shrink-0 text-gray-500">{label}</dt>
                <dd className="min-w-0 text-gray-800 [overflow-wrap:anywhere]">{value}</dd>
              </div>
            ) : null,
          )}
        </dl>
        {/* An existing card beats a new one. Offered, not enforced: a match is
            a name similarity, and only the reader knows whether the two are
            really the same organisation. */}
        {contact.match && (
          <p className="text-amber-700">
            {contact.match.name} is already in the CRM.{" "}
            <button
              type="button"
              className="underline"
              onClick={() =>
                navigate(
                  contact.match?.company_id
                    ? `/contacts/companies/${contact.match.company_id}`
                    : `/contacts/persons/${contact.match?.person_id}`,
                )
              }
            >
              Open that contact
            </button>
          </p>
        )}
        <p className="text-xs text-gray-500">Nothing is saved yet. The form opens filled in.</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" onClick={() => createContact(contact, "company")}>
            Create company
          </Button>
          <Button onClick={() => createContact(contact, "person")}>Create person</Button>
        </div>
      </div>
    );
  }

  const { slip } = result;
  const listId = `payers-${result.att.id}`;
  return (
    <div className="space-y-3 text-sm">
      {slip.reviewReason?.includes("looks like incoming invoice") && (
        <p className="text-amber-700">{slip.reviewReason}</p>
      )}
      <div className="grid grid-cols-2 gap-3">
        <Field label="Amount paid">
          <Input
            inputMode="decimal"
            value={slip.amount}
            onChange={(e) => onSlip({ ...slip, amount: e.target.value })}
          />
        </Field>
        <Field label="Paid on">
          <Input type="date" value={slip.paidOn} onChange={(e) => onSlip({ ...slip, paidOn: e.target.value })} />
        </Field>
      </div>
      <Field label="Paid by (optional)">
        <Input
          list={listId}
          value={slip.paidBy}
          placeholder="e.g. Paid by card"
          onChange={(e) => onSlip({ ...slip, paidBy: e.target.value })}
        />
      </Field>
      <datalist id={listId}>
        {slip.payers.map((p) => (
          <option key={p} value={p} />
        ))}
      </datalist>
      {result.error && <p className="text-red-700">{result.error}</p>}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose} disabled={busy}>
          Cancel
        </Button>
        <Button variant="primary" onClick={onConfirmSlip} disabled={busy || !slip.amount.trim()}>
          {busy ? "Recording…" : "Record as paid"}
        </Button>
      </div>
    </div>
  );
}
