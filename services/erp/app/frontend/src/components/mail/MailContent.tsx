import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isTimeout, TIMEOUT_MESSAGE } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { IncomingInvoice, MailAccount, MailDetail } from "@/lib/types";
import { formatBytes, formatMailDateTime, senderLabel, visibleAttachments } from "@/lib/mailFormat";
import { sanitizeMailHtml, resolveInlineImages } from "@/components/mail/sanitize";
import ContactLinks from "@/components/mail/ContactLinks";
import BlockSenderDialog from "@/components/mail/BlockSenderDialog";
import MailboxBadge from "@/components/mail/MailboxBadge";
import { useToast } from "@/components/Toast";
import { Badge, Button, cx, Input } from "@/components/ui";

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

interface Props {
  mailId: number;
  onReply: (mail: MailDetail, kind: "reply" | "reply-all") => void;
  onForward: (mail: MailDetail) => void;
  onDeleted: () => void;
}

/** Sanitized HTML body with cid: images resolved through the auth'd endpoint. */
function MailBody({ mail }: { mail: MailDetail }) {
  const [html, setHtml] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let urls: string[] = [];
    if (mail.body_html) {
      const sanitized = sanitizeMailHtml(mail.body_html);
      resolveInlineImages(sanitized, mail.attachments).then((resolved) => {
        if (cancelled) return;
        urls = resolved.objectUrls;
        setHtml(resolved.html);
      });
    } else {
      setHtml(null);
    }
    return () => {
      cancelled = true;
      urls.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [mail.id, mail.body_html, mail.attachments]);

  if (mail.body_html) {
    if (html === null) return <p className="text-xs text-gray-400">Rendering…</p>;
    return (
      <div
        className="mail-body text-sm text-gray-800 max-w-none overflow-x-auto [&_a]:text-accent-600 [&_a]:underline [&_img]:max-w-full [&_blockquote]:border-l-2 [&_blockquote]:border-gray-200 [&_blockquote]:pl-3 [&_blockquote]:text-gray-500 [&_p]:my-2"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    );
  }
  return <pre className="text-sm text-gray-800 whitespace-pre-wrap font-sans">{mail.body_text || "(no content)"}</pre>;
}

/** What the OCR scanner can rasterize (backend: document_scanner.rasterize).
 *  Offering "read as invoice" on a .docx would be a button that always fails. */
const SCANNABLE = ["application/pdf", "image/jpeg", "image/png", "image/webp"];

/** The payment-slip confirmation panel's state: the draft that was created, and
 *  the three fields the user confirms before it is recorded as paid. */
interface SlipDraft {
  invoiceId: number;
  amount: string;
  paidOn: string;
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

/** Which action is in flight, so buttons disable together and the right one
 *  shows a label. */
type Busy = null | "reading" | "quotation" | "slip" | "settling" | "contact";

function AttachmentChip({ att }: { att: MailDetail["attachments"][number] }) {
  const toast = useToast();
  const navigate = useNavigate();
  const { can } = useAuth();
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<{ code?: string; message: string } | null>(null);
  const [slip, setSlip] = useState<SlipDraft | null>(null);
  const [paidBy, setPaidBy] = useState("");
  const [payers, setPayers] = useState<string[]>([]);
  const [contact, setContact] = useState<ScannedContact | null>(null);

  async function download() {
    try {
      const { data } = await api.get(`/mail/attachments/${att.id}/download`, { responseType: "blob" });
      const url = URL.createObjectURL(data);
      const a = document.createElement("a");
      a.href = url;
      a.download = att.filename;
      a.click();
      URL.revokeObjectURL(url);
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
  async function readAsInvoice(override?: "invoice") {
    setBusy(override ? "quotation" : "reading");
    try {
      const q = override ? `?read_as=${override}` : "";
      const { data } = await api.post<{
        invoice_id: number;
        already_existed: boolean;
        needs_review: boolean;
      }>(`/mail/attachments/${att.id}/read-as-invoice${q}`);
      toast(
        data.already_existed
          ? "This attachment was already read; opening the draft."
          : override === "invoice"
            ? "Filed as a quotation. Check the fields before approving."
            : data.needs_review
              ? "Draft created, with a few fields to check."
              : "Draft incoming invoice created.",
      );
      navigate(`/finance/incoming/${data.invoice_id}`);
    } catch (e) {
      const parsed = parseInvoiceError(e);
      setError(parsed);
      // not_an_invoice shows its own panel with the override buttons; a timeout
      // was already announced centrally by the api interceptor and toasting it
      // again would print the same sentence twice. Everything else is a plain
      // failure the toast should announce. The inline `error` is set in all
      // three cases, so the panel still explains itself.
      if (parsed.code !== "not_an_invoice" && parsed.code !== "timeout") {
        toast(parsed.message, "error");
      }
    } finally {
      setBusy(null);
    }
  }

  /** Start the "record as a paid expense" flow (FB10, IMP2). One scan: it files
   * the slip as a payment_slip draft, then reads it back to pre-fill the amount
   * and date. The user confirms three fields; nothing is paid until they do. */
  async function startPaymentSlip() {
    setBusy("slip");
    try {
      const { data } = await api.post<{ invoice_id: number }>(
        `/mail/attachments/${att.id}/read-as-invoice?read_as=payment_slip`,
      );
      const [draft, payerList] = await Promise.all([
        api.get<IncomingInvoice>(`/incoming-invoices/${data.invoice_id}`),
        api.get<string[]>(`/payments/payers`),
      ]);
      setPayers(payerList.data);
      setPaidBy("");
      setError(null);
      setSlip({
        invoiceId: data.invoice_id,
        amount: draft.data.amount,
        paidOn: draft.data.issue_date || todayISO(),
        reviewReason: draft.data.review_reason,
      });
    } catch (e) {
      setError(parseInvoiceError(e));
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
  async function readAsContact() {
    setBusy("contact");
    setError(null);
    try {
      const { data } = await api.post<ScannedContact>(
        `/mail/attachments/${att.id}/read-as-contact`,
      );
      setContact(data);
    } catch (e) {
      const parsed = parseInvoiceError(e);
      setError(parsed);
      if (parsed.code !== "no_contact_details") toast(parsed.message, "error");
    } finally {
      setBusy(null);
    }
  }

  /** Hand the read fields to the contact form. Company by default: a letterhead
   *  names a business far more often than an individual (the same call the CRM
   *  matcher makes). The person form gets the name split on the last space —
   *  wrong for a few names, and visible in an editable field either way. */
  function createContact(kind: "company" | "person") {
    if (!contact) return;
    const name = (contact.name || "").trim();
    if (kind === "company") {
      navigate("/contacts/companies/new", {
        state: {
          prefill: {
            name,
            primary_address: contact.address || "",
            primary_email: contact.email || "",
            phone: contact.phone || "",
            vat_number: contact.vat_number || "",
            registration: contact.registration_no || "",
          },
        },
      });
      return;
    }
    const cut = name.lastIndexOf(" ");
    navigate("/contacts/persons/new", {
      state: {
        prefill: {
          first_name: cut > 0 ? name.slice(0, cut) : name,
          last_name: cut > 0 ? name.slice(cut + 1) : "",
          address: contact.address || "",
          primary_email: contact.email || "",
          phone: contact.phone || "",
        },
      },
    });
  }

  async function confirmSlip() {
    if (!slip) return;
    setBusy("settling");
    try {
      await api.post(`/incoming-invoices/${slip.invoiceId}/record-payment`, {
        amount: slip.amount,
        paid_on: slip.paidOn,
        paid_by: paidBy.trim() || null,
      });
      toast("Recorded as a paid expense.");
      navigate(`/finance/incoming/${slip.invoiceId}`);
    } catch (e) {
      // Keep the panel open so the amount can be fixed (e.g. a slip whose total
      // the scan could not read comes back as 0).
      setError(parseInvoiceError(e));
    } finally {
      setBusy(null);
    }
  }

  const icon = att.mime_type.startsWith("image/") ? "🖼" : att.mime_type === "application/pdf" ? "📄" : "📎";
  // Hidden without finance:manage rather than failing on click — the backend
  // checks it too (that is the gate; this is the courtesy).
  const canRead = SCANNABLE.includes(att.mime_type) && can("finance", "manage");
  // Its own module gate: reading a document into the address book is a CRM
  // write, and Finance access must not be the key to it (the backend checks
  // this too — that is the gate, this is the courtesy).
  const canFileContact = SCANNABLE.includes(att.mime_type) && can("contacts", "manage");
  const listId = `payers-${att.id}`;

  return (
    <div className="space-y-2">
      <span className="inline-flex items-center gap-1">
        <Button size="sm" onClick={download} title={`Download ${att.filename}`}>
          <span>{icon}</span>
          <span className="max-w-40 truncate">{att.filename}</span>
          <span className="text-gray-400 font-normal">{formatBytes(att.size_bytes)}</span>
        </Button>
        {canRead && (
          <>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => readAsInvoice()}
              disabled={busy !== null}
              title="Read this document and create a draft incoming invoice"
            >
              {busy === "reading" ? "Reading…" : "Read as invoice"}
            </Button>
            {/* Standing door since FB10 Teil 2. It used to live only in the
                rejection panel, which made it reachable exactly when the
                classifier said no — and a proof of payment that LOOKS like an
                invoice (supplier, amounts, VAT) is accepted, files itself as a
                normal draft, and the door never appears. the operator hit precisely
                that with a Builders Warehouse slip. The person knows what they
                are holding before the scan; the button says so. */}
            <Button
              size="sm"
              variant="ghost"
              onClick={startPaymentSlip}
              disabled={busy !== null}
              title="This document is a payment already made — record it as a paid expense"
            >
              {busy === "slip" ? "Reading…" : "Record as paid expense"}
            </Button>
          </>
        )}
        {canFileContact && (
          <Button
            size="sm"
            variant="ghost"
            onClick={readAsContact}
            disabled={busy !== null}
            title="Read the sender's details off this document into a new contact"
          >
            {busy === "contact" ? "Reading…" : "Read as contact"}
          </Button>
        )}
      </span>

      {error && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 space-y-2 text-sm">
          <p className="text-amber-800">{error.message}</p>
          {/* Only the waiver lives here now: "Record as paid expense" moved up
              next to "Read as invoice", where it is reachable without a
              rejection first (FB10 Teil 2). */}
          {error.code === "not_an_invoice" && !slip && (
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => readAsInvoice("invoice")} disabled={busy !== null}>
                {busy === "quotation" ? "Filing…" : "Read as invoice anyway"}
              </Button>
            </div>
          )}
        </div>
      )}

      {contact && (
        <div className="rounded-lg border border-gray-200 bg-card px-3 py-3 space-y-3 text-sm max-w-sm">
          <p className="font-medium text-gray-800">Contact details read</p>
          <dl className="space-y-0.5 text-xs text-gray-600">
            {contact.name && <div><dt className="inline text-gray-400">Name: </dt><dd className="inline">{contact.name}</dd></div>}
            {contact.email && <div><dt className="inline text-gray-400">Email: </dt><dd className="inline">{contact.email}</dd></div>}
            {contact.phone && <div><dt className="inline text-gray-400">Phone: </dt><dd className="inline">{contact.phone}</dd></div>}
            {contact.address && <div><dt className="inline text-gray-400">Address: </dt><dd className="inline">{contact.address}</dd></div>}
            {contact.vat_number && <div><dt className="inline text-gray-400">VAT: </dt><dd className="inline">{contact.vat_number}</dd></div>}
          </dl>
          {/* An existing card beats a new one. Offered, not enforced: a match is
              a name similarity, and only the reader knows whether the two are
              really the same organisation. */}
          {contact.match && (
            <p className="text-xs text-amber-700">
              {contact.match.name} is already in the CRM.{" "}
              <button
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
              .
            </p>
          )}
          <p className="text-xs text-gray-500">Nothing is saved yet — the form opens filled in.</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={() => createContact("company")}>Create company</Button>
            <Button size="sm" variant="ghost" onClick={() => createContact("person")}>Create person</Button>
            <Button size="sm" variant="ghost" onClick={() => setContact(null)}>Cancel</Button>
          </div>
        </div>
      )}

      {slip && (
        <div className="rounded-lg border border-gray-200 bg-card px-3 py-3 space-y-3 text-sm max-w-sm">
          <p className="font-medium text-gray-800">Record as a paid expense</p>
          {slip.reviewReason && slip.reviewReason.includes("looks like incoming invoice") && (
            <p className="text-xs text-amber-700">{slip.reviewReason}</p>
          )}
          <label className="block space-y-1">
            <span className="text-xs text-gray-500">Amount paid</span>
            <Input
              inputMode="decimal"
              value={slip.amount}
              onChange={(e) => setSlip({ ...slip, amount: e.target.value })}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs text-gray-500">Paid on</span>
            <Input
              type="date"
              value={slip.paidOn}
              onChange={(e) => setSlip({ ...slip, paidOn: e.target.value })}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs text-gray-500">Paid by (optional)</span>
            <Input
              list={listId}
              value={paidBy}
              placeholder="e.g. Paid by card"
              onChange={(e) => setPaidBy(e.target.value)}
            />
            <datalist id={listId}>
              {payers.map((p) => <option key={p} value={p} />)}
            </datalist>
          </label>
          <div className="flex gap-2">
            <Button size="sm" onClick={confirmSlip} disabled={busy !== null || !slip.amount.trim()}>
              {busy === "settling" ? "Recording…" : "Record as paid"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setSlip(null)} disabled={busy !== null}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function MailCard({ mail, expanded, onToggle }: { mail: MailDetail; expanded: boolean; onToggle: () => void }) {
  const [showRecipients, setShowRecipients] = useState(false);
  const shown = visibleAttachments(mail.attachments, mail.body_html);
  return (
    <div className={`border rounded-lg bg-card ${expanded ? "border-gray-300" : "border-gray-100"}`}>
      <button onClick={onToggle} className="w-full text-left px-4 py-2.5">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-sm font-medium text-gray-900">{senderLabel(mail)}</span>
          {mail.imap_folder === "Sent" && (
            <Badge tone="success" className="uppercase tracking-wide">Sent</Badge>
          )}
          <span className="text-xs text-gray-400 ml-auto">{formatMailDateTime(mail.received_at)}</span>
        </div>
        {!expanded && <p className="text-xs text-gray-400 truncate mt-0.5">{mail.snippet}</p>}
      </button>
      {expanded && (
        <div className="px-4 pb-3 space-y-3">
          <div className="text-xs text-gray-500">
            <button onClick={() => setShowRecipients(!showRecipients)} className="hover:text-gray-800">
              to {mail.to_addrs.join(", ") || "(none)"}
              {mail.cc_addrs.length > 0 && !showRecipients && ` +${mail.cc_addrs.length} cc`}
              {(mail.cc_addrs.length > 0 || mail.to_addrs.length > 1) && " ▾"}
            </button>
            {showRecipients && mail.cc_addrs.length > 0 && (
              <p className="mt-0.5">cc {mail.cc_addrs.join(", ")}</p>
            )}
          </div>
          {shown.length > 0 && (
            <div className="flex flex-col items-start gap-2 pb-2 border-b border-gray-100">
              {shown.map((a) => <AttachmentChip key={a.id} att={a} />)}
            </div>
          )}
          <MailBody mail={mail} />
        </div>
      )}
    </div>
  );
}

export default function MailContent({ mailId, onReply, onForward, onDeleted }: Props) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [blocking, setBlocking] = useState(false);
  const [threadMode, setThreadMode] = useState(false);
  const [expandedId, setExpandedId] = useState<number | null>(null);

  const { data: mail, isLoading } = useQuery<MailDetail>({
    queryKey: ["mail-detail", mailId],
    queryFn: () => api.get(`/mail/${mailId}`).then((r) => r.data),
  });

  const { data: thread } = useQuery<MailDetail[]>({
    queryKey: ["mail-thread", mail?.thread_id],
    queryFn: () => api.get(`/mail/threads/${mail!.thread_id}`).then((r) => r.data),
    enabled: !!mail,
  });

  // Which mailbox this mail belongs to — worth saying out loud once more than
  // one exists (Session 18): a reply always goes back out through THIS mailbox,
  // never through whichever one the composer last used.
  const { data: accounts } = useQuery<MailAccount[]>({
    queryKey: ["mail-accounts"],
    queryFn: () => api.get("/mail/accounts").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  const account = accounts?.find((a) => a.account_key === mail?.account_key);
  const showMailbox = (accounts?.length ?? 0) > 1;

  /* Opening an unread inbox mail marks it read (S8 spec item 2) — but ONCE per
   * opening (FB10 Teil 2b).
   *
   * Without the guard this effect and the "Mark unread" button fought each
   * other, and the button lost: the click PATCHes {read:false}, that
   * invalidates the detail query, the mail comes back with `read_at === null`,
   * the `mail` dependency changes, and the effect immediately PATCHes
   * {read:true} again. Measured in the browser at ~330ms — fast enough that it
   * looked like the click had simply not registered.
   *
   * The ref records the mail this component has already DECIDED about, and
   * "decided" has to include deciding NOT to mark — that is the whole fix, and
   * the first attempt got it wrong. Storing the id only when it actually
   * patched left the ref empty for a mail that was already read on opening, so
   * the click that turned it unread was the first unread state the effect ever
   * saw, and it dutifully marked it read again. Measured: the bounce survived
   * the "fix" unchanged, at 333ms.
   *
   * Keying on the id rather than a bare boolean keeps the feature intact:
   * re-opening the mail LATER still marks it read. What must not happen is
   * marking it again while the person is still looking at the mail they just
   * marked unread. No reset effect, so there is no effect ordering to get wrong.
   */
  const decidedFor = useRef<number | null>(null);
  useEffect(() => {
    if (!mail || decidedFor.current === mail.id) return;
    decidedFor.current = mail.id;
    if (mail.read_at !== null || mail.imap_folder !== "INBOX") return;
    api.patch(`/mail/${mail.id}`, { read: true }).then(() => {
      queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
      queryClient.invalidateQueries({ queryKey: ["mail-unread-badge"] });
      queryClient.setQueryData(["mail-detail", mail.id], { ...mail, read_at: new Date().toISOString() });
    }).catch(() => {});
  }, [mail, queryClient]);

  useEffect(() => {
    setThreadMode(false);
    setBlocking(false);
    setExpandedId(null);
  }, [mailId]);

  const threadCount = thread?.length ?? 1;

  async function patch(body: Record<string, boolean>, message: string) {
    try {
      await api.patch(`/mail/${mailId}`, body);
      toast(message);
      queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
      queryClient.invalidateQueries({ queryKey: ["mail-detail", mailId] });
    } catch {
      toast("Update failed.", "error");
    }
  }

  async function softDelete() {
    try {
      await api.patch(`/mail/${mailId}`, { soft_deleted: true });
      queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
      // Say who it disappears for. On a shared mailbox the flag sits on the
      // mail row, so this hides it for the whole team — the same way one
      // person's reply marks it answered for everyone.
      toast(
        account?.scope === "personal"
          ? "Moved to Trash. The copy on the server stays."
          : "Moved to Trash, for everyone on this mailbox. The copy on the server stays.",
      );
      onDeleted();
    } catch {
      toast("Delete failed.", "error");
    }
  }

  async function restore() {
    try {
      await api.patch(`/mail/${mailId}`, { soft_deleted: false });
      queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
      queryClient.invalidateQueries({ queryKey: ["mail-detail", mailId] });
      toast("Restored.");
    } catch {
      toast("Restore failed.", "error");
    }
  }

  if (isLoading) return <p className="text-sm text-gray-400 p-6 text-center">Loading…</p>;
  if (!mail) return <p className="text-sm text-gray-400 p-6 text-center">Mail not found.</p>;

  const shownAttachments = visibleAttachments(mail.attachments, mail.body_html);

  return (
    <div className="flex flex-col h-full min-h-0">
      {blocking && (
        <BlockSenderDialog
          mailId={mail.id}
          onClose={() => setBlocking(false)}
          onBlocked={() => { setBlocking(false); onDeleted(); }}
        />
      )}
      {/* Header */}
      <div className="pb-3 border-b border-gray-200">
        <div className="flex items-start gap-2">
          <h2 className="text-base font-semibold text-gray-900 flex-1">{mail.subject || "(no subject)"}</h2>
          {showMailbox && (
            <span className="flex-shrink-0">
              <MailboxBadge account={account} />
            </span>
          )}
          {mail.replied_at && (
            <Badge
              tone="success"
              className="flex-shrink-0"
              title="One of you already answered this mail; the flag is shared across all users"
            >
              ↩ Replied · {formatMailDateTime(mail.replied_at)}
            </Badge>
          )}
          {threadCount > 1 && (
            <button
              onClick={() => setThreadMode(!threadMode)}
              className={cx(
                "inline-flex items-center gap-1.5 h-7 px-2.5 rounded-full border text-xs font-medium flex-shrink-0",
                "transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                threadMode
                  ? "bg-accent-fill text-accent-fg border-accent-500"
                  : "bg-card-raised text-gray-500 border-border hover:text-gray-900",
              )}
            >
              Thread ({threadCount})
            </button>
          )}
        </div>
        {/* D95: the CRM links became editable in Session 18 — attach, detach,
            and create the sender as a contact. Until then they were read-only
            output of the auto-matcher, with no way to correct a wrong guess. */}
        <ContactLinks mail={mail} />
        {/* Actions */}
        <div className="flex flex-wrap gap-1.5 mt-2.5">
          <Button variant="primary" size="sm" onClick={() => onReply(mail, "reply")}>
            Reply
          </Button>
          <Button size="sm" onClick={() => onReply(mail, "reply-all")}>
            Reply all
          </Button>
          <Button size="sm" onClick={() => onForward(mail)}>
            Forward
          </Button>
          <span className="flex-1" />
          <button
            onClick={() => patch({ starred: !mail.starred }, mail.starred ? "Star removed." : "Starred.")}
            className={cx(
              "inline-flex items-center h-7 px-2.5 rounded-full border text-xs font-medium",
              "transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
              mail.starred
                ? "bg-amber-50 text-amber-700 border-amber-200"
                : "bg-card-raised text-gray-500 border-border hover:text-gray-900",
            )}
          >
            ★
          </button>
          {mail.imap_folder === "INBOX" && (
            <Button size="sm" onClick={() => patch({ read: false }, "Marked unread.")} title="Mark unread">
              ✉
            </Button>
          )}
          {mail.imap_folder === "INBOX" && (
            <Button size="sm" onClick={() => setBlocking(true)} title="Stop all mail from this sender">
              Block sender
            </Button>
          )}
          {mail.soft_deleted ? (
            <Button size="sm" onClick={restore} title="Move back to the inbox">
              ↩ Restore
            </Button>
          ) : (
            <Button
              variant="danger-ghost"
              size="sm"
              onClick={softDelete}
              title={
                account?.scope === "personal"
                  ? "Move to Trash (the copy on the mail server is never touched)"
                  : "Move to Trash — hides it for everyone on this shared mailbox (the copy on the mail server is never touched)"
              }
            >
              🗑
            </Button>
          )}
        </div>
      </div>

      {/* Body / thread */}
      <div className="flex-1 overflow-y-auto py-3 space-y-2 min-h-0">
        {threadMode && thread ? (
          thread.map((m) => (
            <MailCard
              key={m.id}
              mail={m}
              expanded={expandedId === m.id || (expandedId === null && m.id === mail.id)}
              onToggle={() => setExpandedId(expandedId === m.id ? null : m.id)}
            />
          ))
        ) : (
          <div className="space-y-3">
            <div className="text-xs text-gray-500">
              <span className="font-medium text-gray-700">{senderLabel(mail)}</span>{" "}
              <span className="text-gray-400">&lt;{mail.from_addr}&gt;</span>
              <span className="mx-1">·</span>
              {formatMailDateTime(mail.received_at)}
              <p className="mt-0.5">
                to {mail.to_addrs.join(", ") || "(none)"}
                {mail.cc_addrs.length > 0 && <> · cc {mail.cc_addrs.join(", ")}</>}
              </p>
            </div>
            {/* Above the body since FB10 Teil 2 (the operator): on a long mail the
                attachments were a scroll away, and the attachment is usually
                the reason the mail is open at all. */}
            {shownAttachments.length > 0 && (
              <div className="flex flex-wrap gap-2 pb-3 border-b border-gray-100">
                {shownAttachments.map((a) => <AttachmentChip key={a.id} att={a} />)}
              </div>
            )}
            <MailBody mail={mail} />
          </div>
        )}
      </div>
    </div>
  );
}
