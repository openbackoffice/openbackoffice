import { useState, useMemo, useEffect } from "react";
import { useParams, useNavigate, useSearchParams, Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type {
  Company,
  Invoice,
  InvoiceBitcoinOffer,
  InvoiceMailAccount,
  InvoiceMailResult,
  InvoiceRevision,
  Person,
  RecurringPreviewItem,
  RevisionChange,
  RevisionLine,
} from "@/lib/types";
import {
  INVOICE_TRANSITIONS,
  transitionLabel,
  formatMoney,
  formatDate,
  downloadInvoicePdf,
} from "@/lib/invoiceFormat";
import Icon from "@/components/Icon";
import { useOpenInvoicePdf } from "@/components/finance/useOpenInvoicePdf";
import { formatDateTime } from "@/lib/datetime";
import { textToEditorHtml } from "@/lib/mailFormat";
import AddressField from "@/components/mail/AddressField";
import { InvoiceStatusBadge } from "@/components/finance/StatusBadge";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import PaymentsCard from "@/components/finance/PaymentsCard";
import OneDriveFilingCard from "@/components/finance/OneDriveFilingCard";
import QuickCreateContact from "@/components/finance/QuickCreateContact";
import { Field as ReadField } from "@/components/DetailPrimitives";
import { useTenants } from "@/components/TenantBadge";
import { shortCompanyName } from "@/lib/tenantFormat";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  Input,
  Modal,
  PageHeader,
  PageState,
  Select,
  Textarea,
  ROW_LEAD,
  cx,
} from "@/components/ui";
import { appLocale } from "@/lib/regional";

type LineForm = { description: string; quantity: string; unit_price: string };

// draft -> sent has its own dedicated Send button (status flip + PDF + mail
// draft), so it is never offered as a plain transition here.
function transitionsFor(status: string): string[] {
  return (INVOICE_TRANSITIONS[status] ?? []).filter((s) => !(status === "draft" && s === "sent"));
}

// ── Recipient picker: combined person + company search ───────────
// Cross-tenant by design (contacts are shared between both companies).
// Deactivated contacts stay visible but can't be picked — they must be
// reactivated first (Test-Protokoll 2026-07-13, item A). If nothing matches,
// an inline quick-create form adds the contact to the CRM on the spot (item 4).

function RecipientPicker({ type, label, onChange }: {
  type: "person" | "company" | null;
  label: string;
  onChange: (type: "person" | "company", id: number, label: string) => void;
}) {
  const [search, setSearch] = useState(label);
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState<{ text: string; link?: string } | null>(null);

  useEffect(() => setSearch(label), [label]);

  const hasSearch = search.trim().length > 0;
  // include_archived: search always surfaces deactivated contacts (CRM rule);
  // they just can't be picked until reactivated.
  const { data: persons = [], isFetched: personsFetched } = useQuery<Person[]>({
    queryKey: ["recipient-persons", search],
    queryFn: () => api.get("/persons", { params: { search, include_archived: true } }).then((r) => r.data),
    enabled: open && hasSearch,
  });
  const { data: companies = [], isFetched: companiesFetched } = useQuery<Company[]>({
    queryKey: ["recipient-companies", search],
    queryFn: () => api.get("/companies", { params: { search, include_archived: true } }).then((r) => r.data),
    enabled: open && hasSearch,
  });

  function select(t: "person" | "company", entityId: number, entityLabel: string) {
    onChange(t, entityId, entityLabel);
    setSearch(entityLabel);
    setOpen(false);
    setNotice(null);
  }

  function blockDeactivated(contactUrl: string) {
    setNotice({
      text: "This contact is deactivated; reactivate it on its contact page before invoicing.",
      link: contactUrl,
    });
  }

  const noResults = hasSearch && personsFetched && companiesFetched && persons.length === 0 && companies.length === 0;
  const showDropdown = open && hasSearch && !creating && (persons.length > 0 || companies.length > 0 || noResults);

  return (
    <div className="relative">
      <Input
        type="text"
        value={search}
        onChange={(e) => { setSearch(e.target.value); setOpen(true); setCreating(false); }}
        onFocus={() => setOpen(true)}
        placeholder="Search person or company"
      />
      {type && !open && (
        <span className="absolute right-3 top-2.5 text-xs uppercase text-gray-400">{type}</span>
      )}
      {showDropdown && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute z-20 mt-1 w-full bg-card-raised border border-border rounded-lg shadow-overlay max-h-56 overflow-y-auto divide-y divide-border">
            {persons.slice(0, 6).map((p) => (
              <button
                key={`p${p.id}`}
                onClick={() =>
                  p.is_archived
                    ? blockDeactivated(`/contacts/persons/${p.id}`)
                    : select("person", p.id, `${p.first_name} ${p.last_name}`)
                }
                className={`w-full max-md:min-h-[44px] text-left px-3 py-2 text-sm flex items-center justify-between gap-2 hover:bg-gray-100 ${p.is_archived ? "text-gray-400" : "text-gray-700"}`}
              >
                <span className="flex items-center gap-2 min-w-0 truncate">
                  {p.first_name} {p.last_name}
                  {p.is_archived && <Badge>Deactivated</Badge>}
                </span>
                <span className="text-xs uppercase text-gray-400 flex-shrink-0">Person</span>
              </button>
            ))}
            {companies.slice(0, 6).map((c) => (
              <button
                key={`c${c.id}`}
                onClick={() =>
                  c.status === "archived"
                    ? blockDeactivated(`/contacts/companies/${c.id}`)
                    : select("company", c.id, c.name)
                }
                className={`w-full max-md:min-h-[44px] text-left px-3 py-2 text-sm flex items-center justify-between gap-2 hover:bg-gray-100 ${c.status === "archived" ? "text-gray-400" : "text-gray-700"}`}
              >
                <span className="flex items-center gap-2 min-w-0 truncate">
                  {c.name}
                  {c.status === "archived" && <Badge>Deactivated</Badge>}
                </span>
                <span className="text-xs uppercase text-gray-400 flex-shrink-0">Company</span>
              </button>
            ))}
            {noResults && (
              <div className="px-3 py-2 text-sm text-gray-400 flex items-center justify-between gap-2">
                <span>No contact found.</span>
                <Button size="sm" onClick={() => { setCreating(true); setOpen(false); }}>
                  Create contact
                </Button>
              </div>
            )}
          </div>
        </>
      )}
      {notice && (
        <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mt-1">
          {notice.text}{" "}
          {notice.link && (
            <Link to={notice.link} className="underline">Open contact</Link>
          )}
        </p>
      )}
      {creating && (
        <QuickCreateContact
          initialName={search}
          onCreated={(t, entityId, entityLabel) => { setCreating(false); select(t, entityId, entityLabel); }}
          onCancel={() => setCreating(false)}
        />
      )}
    </div>
  );
}

// ── Version history (chain reconstructed client-side via superseded_by_id) ──

function VersionHistorySection({ invoice }: { invoice: Invoice }) {
  const { data: siblings = [] } = useQuery<Invoice[]>({
    queryKey: ["invoice-siblings", invoice.recipient_person_id, invoice.recipient_company_id],
    queryFn: () =>
      api.get("/invoices", {
        params: {
          ...(invoice.recipient_person_id
            ? { recipient_person_id: invoice.recipient_person_id }
            : { recipient_company_id: invoice.recipient_company_id }),
          // The one caller allowed to see replaced rows: reconstructing the
          // chain needs the document that was replaced, which every other list
          // now hides (extra round, 2026-07-29).
          include_superseded: true,
        },
      }).then((r) => r.data),
  });

  const chain = useMemo(() => {
    const byId = new Map(siblings.map((i) => [i.id, i]));
    const predecessorOf = new Map<number, Invoice>();
    for (const i of siblings) {
      if (i.superseded_by_id != null) predecessorOf.set(i.superseded_by_id, i);
    }
    let head = byId.get(invoice.id) ?? invoice;
    while (predecessorOf.has(head.id)) head = predecessorOf.get(head.id)!;
    const list: Invoice[] = [];
    let cur: Invoice | undefined = head;
    while (cur) {
      list.push(cur);
      cur = cur.superseded_by_id != null ? byId.get(cur.superseded_by_id) : undefined;
    }
    return list.length > 1 ? list : null;
  }, [invoice, siblings]);

  if (!chain) return null;

  return (
    <Card>
      {/* Read-only history from the OLD correction model. Nothing new lands here
          since the extra round of 2026-07-29 — corrections keep the invoice and
          its number, and show up in "Change history" below. These rows are the
          documents that were already superseded before that. */}
      <CardHeader
        title="Earlier versions"
        subtitle="From before corrections were made in place. These invoices were replaced by a new document with a new number."
      />
      <CardBody className="p-2 space-y-1">
        {chain.map((v) => (
          <div
            key={v.id}
            className={`flex items-center justify-between gap-2 text-sm py-1.5 px-2 rounded-lg ${v.id === invoice.id ? "bg-accent-50" : ""}`}
          >
            <span className="flex items-center gap-2 min-w-0">
              <span className="text-xs text-gray-400 tabular-nums">v{v.version}</span>
              {v.id === invoice.id ? (
                <span className="font-medium text-gray-900 truncate">{v.invoice_number}</span>
              ) : (
                <Link to={`/finance/invoices/${v.id}`} className="font-medium text-accent-500 hover:underline truncate">
                  {v.invoice_number}
                </Link>
              )}
              <InvoiceStatusBadge status={v.status} />
            </span>
            {v.id !== invoice.id && <span className="text-xs text-gray-400 flex-shrink-0">superseded</span>}
          </div>
        ))}
      </CardBody>
    </Card>
  );
}

// ── Change history (extra round, 2026-07-29) ─────────────────────
//
// The replacement for the supersede model. An invoice keeps its number when it
// is corrected, so this card is what makes that safe to look at: every earlier
// state of the document, with the fields that moved.

function ChangeValue({ change, side, currency }: {
  change: RevisionChange;
  side: "before" | "after";
  currency: string;
}) {
  const value = side === "before" ? change.before : change.after;
  if (change.kind === "date") return <>{value ? formatDate(value) : "—"}</>;
  // The currency is not on the snapshot, and does not need to be: an invoice
  // cannot change company after it is created, so the document's currency is the
  // one that applied then too.
  if (change.kind === "money") return <>{value ? formatMoney(value, currency) : "—"}</>;
  return <>{value || "—"}</>;
}

function LineList({ lines, currency }: { lines: RevisionLine[]; currency: string }) {
  if (lines.length === 0) return <span className="text-gray-400">—</span>;
  return (
    <ul className="space-y-0.5">
      {lines.map((li, idx) => (
        <li key={idx} className="flex justify-between gap-3">
          <span className="min-w-0 truncate">
            <span className="text-gray-400 tabular-nums">{Number(li.quantity)}× </span>
            {li.description}
          </span>
          <span className="tabular-nums shrink-0">{formatMoney(li.line_total, currency)}</span>
        </li>
      ))}
    </ul>
  );
}

function ChangeHistorySection({ invoice }: { invoice: Invoice }) {
  const { data: revisions = [] } = useQuery<InvoiceRevision[]>({
    queryKey: ["invoice", String(invoice.id), "revisions"],
    queryFn: () => api.get(`/invoices/${invoice.id}/revisions`).then((r) => r.data),
    // Only ask when the invoice says there is something to show — the counter
    // rides along on the invoice itself for exactly this.
    enabled: invoice.revision_count > 0,
  });

  if (invoice.revision_count === 0 || revisions.length === 0) return null;

  return (
    <Card>
      <CardHeader
        title="Change history"
        subtitle="This invoice was corrected after it went out. It kept its number; here is what changed."
      />
      <CardBody className="space-y-4">
        {revisions.map((rev) => (
          <div key={rev.id} className="space-y-2">
            <p className="text-xs text-gray-400">
              {formatDateTime(rev.changed_at)}
              {rev.changed_by_name ? ` · ${rev.changed_by_name}` : ""}
            </p>
            {rev.changes.length === 0 ? (
              <p className="text-sm text-gray-400">Saved without changes.</p>
            ) : (
              <div className="space-y-2">
                {/* minmax(0,1fr), not 1fr: a bare 1fr track refuses to shrink
                    below its content's min-content width, so one long line-item
                    description pushed the whole card past the page — caught by
                    the audit's overflow check. */}
                {rev.changes.map((change, idx) => (
                  <div
                    key={idx}
                    className="grid grid-cols-2 lg:grid-cols-[7rem_minmax(0,1fr)_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm items-start"
                  >
                    {/* Below lg the field name takes its own row: three columns
                        inside a half-width card left the descriptions about ten
                        characters wide. */}
                    <span className="col-span-2 lg:col-span-1 text-gray-400">{change.field}</span>
                    <span className="text-gray-500 line-through decoration-gray-300">
                      {change.kind === "lines"
                        ? <LineList lines={change.before_lines} currency={invoice.currency} />
                        : <ChangeValue change={change} side="before" currency={invoice.currency} />}
                    </span>
                    <span className="text-gray-900">
                      {change.kind === "lines"
                        ? <LineList lines={change.after_lines} currency={invoice.currency} />
                        : <ChangeValue change={change} side="after" currency={invoice.currency} />}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        ))}
      </CardBody>
    </Card>
  );
}

// ── Recurring generator modal ─────────────────────────────────────

function RecurringModal({ invoice, onClose, onGenerated }: {
  invoice: Invoice;
  onClose: () => void;
  onGenerated: (created: Invoice[]) => void;
}) {
  // The number counts the SERIES, this invoice included (extra round,
  // 2026-07-29): the operator typed 2 expecting "this one and one more" and got three
  // invoices. The preview below is the other half of the fix — it shows the run
  // before it happens, so a wrong number is visible instead of being discovered
  // in the list afterwards.
  const [totalCount, setTotalCount] = useState(12);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const valid = totalCount >= 2 && totalCount <= 60;

  const { data: preview = [], isFetching } = useQuery<RecurringPreviewItem[]>({
    queryKey: ["invoice", String(invoice.id), "recurring-preview", totalCount],
    queryFn: () =>
      api
        .get(`/invoices/${invoice.id}/recurring-preview`, { params: { total_count: totalCount } })
        .then((r) => r.data),
    enabled: valid,
    placeholderData: (previous) => previous,
  });
  const toCreate = preview.filter((row) => !row.exists).length;

  async function generate() {
    setSaving(true);
    setError(null);
    try {
      const res = await api.post<Invoice[]>("/invoices/bulk-recurring", {
        template_invoice_id: invoice.id,
        total_count: totalCount,
      });
      onGenerated(res.data);
      onClose();
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not generate recurring invoices.",
      );
      setSaving(false);
    }
  }

  return (
    <Modal
      title="Generate recurring invoices"
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={generate} disabled={saving || !valid || toCreate === 0}>
            {saving ? "Generating…" : `Create ${toCreate} draft${toCreate === 1 ? "" : "s"}`}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-gray-500">
          One invoice per month, reusing this invoice's line items.
          {" "}{"{MONTH_YEAR}"}-style placeholders are substituted per month.
        </p>
        <Field
          label="Invoices in the series"
          htmlFor="recurring-count"
          hint="Counting this one. 12 means this invoice plus eleven more."
          error={valid ? null : "Pick a number between 2 and 60."}
        >
          <Input
            id="recurring-count"
            type="number"
            min={2}
            max={60}
            value={totalCount}
            onChange={(e) => setTotalCount(Number(e.target.value))}
          />
        </Field>

        {valid && preview.length > 0 && (
          <div className={`border border-border rounded-lg divide-y divide-border max-h-64 overflow-y-auto ${isFetching ? "opacity-60" : ""}`}>
            {preview.map((row, idx) => (
              <div key={idx} className="px-3 py-2 flex flex-wrap items-baseline justify-between gap-x-3 text-sm">
                <span className="min-w-0 grow basis-40">
                  <span className="text-gray-900">{formatDate(row.issue_date)}</span>
                  <span className="text-gray-400"> · due {formatDate(row.due_date)}</span>
                  <span className="block text-xs text-gray-400 truncate">
                    {row.line_descriptions.join(", ")}
                  </span>
                </span>
                <span className="text-right shrink-0">
                  <span className="block text-xs text-gray-400 tabular-nums">
                    {/* A generated number ends in two digits drawn at insert
                        time, so the preview stops at the part it can know. */}
                    {row.invoice_number_prefix}{row.exists ? "" : "…"}
                  </span>
                  <span className="text-xs">
                    {row.exists
                      ? <span className="text-gray-400">this invoice</span>
                      : <span className="text-accent-500">new draft</span>}
                  </span>
                </span>
              </div>
            ))}
          </div>
        )}
        {error && <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>}
      </div>
    </Modal>
  );
}

// ── Sending the invoice out of the app (extra round, 2026-07-29) ──
//
// Replaces the download + `mailto:` hand-off. That flow left the PDF in the
// Downloads folder for the user to attach themselves, and the app never learned
// whether the invoice actually went anywhere — so nothing about it could reach
// the contact's history either.

function SendMailModal({ invoice, onClose, onSent }: {
  invoice: Invoice;
  onClose: () => void;
  onSent: (result: InvoiceMailResult) => void;
}) {
  const { user } = useAuth();
  const tenants = useTenants();
  const tenantName = tenants.find((t) => t.id === invoice.tenant_id)?.display_name ?? "";

  const { data: accounts = [], isLoading: accountsLoading } = useQuery<InvoiceMailAccount[]>({
    queryKey: ["invoice", String(invoice.id), "mail-accounts"],
    queryFn: () => api.get(`/invoices/${invoice.id}/mail-accounts`).then((r) => r.data),
  });

  const [accountKey, setAccountKey] = useState("");
  const [to, setTo] = useState(invoice.recipient_email ?? "");
  const [cc, setCc] = useState("");
  const [subject, setSubject] = useState(
    `Invoice ${invoice.invoice_number}${tenantName ? `, ${tenantName}` : ""}`,
  );
  const [body, setBody] = useState(
    [
      `Dear ${invoice.recipient_name},`,
      "",
      `Please find attached invoice ${invoice.invoice_number} over ${formatMoney(invoice.total_amount, invoice.currency)}, due on ${formatDate(invoice.due_date)}.`,
      "",
      "Kind regards",
      user?.name ?? "",
    ].join("\n"),
  );
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The backend applies the same default; mirroring it here keeps the select
  // from showing a blank while it is still loading.
  const effectiveKey = accountKey || accounts.find((a) => a.is_invoice_company)?.key || accounts[0]?.key || "";
  const canSend = to.trim().length > 0 && subject.trim().length > 0 && accounts.length > 0;

  async function send() {
    setSending(true);
    setError(null);
    try {
      const res = await api.post<InvoiceMailResult>(`/invoices/${invoice.id}/send-mail`, {
        to,
        cc,
        subject,
        body_html: textToEditorHtml(body),
        account_key: effectiveKey,
      });
      onSent(res.data);
      onClose();
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not send the invoice.",
      );
      setSending(false);
    }
  }

  return (
    <Modal
      title="Send invoice"
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={send} disabled={sending || !canSend}>
            {sending ? "Sending…" : "Send"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {!accountsLoading && accounts.length === 0 && (
          <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
            No mailbox is set up for sending. Add one under Settings, or use "View PDF" and send it
            from your own mail program.
          </p>
        )}
        {accounts.length > 0 && (
          <Field label="From" htmlFor="mail-from" hint="Defaults to the mailbox of the company this invoice belongs to.">
            <Select id="mail-from" value={effectiveKey} onChange={(e) => setAccountKey(e.target.value)}>
              {accounts.map((a) => (
                <option key={a.key} value={a.key}>
                  {a.display_name} ({a.address}){a.is_personal ? " · personal" : ""}
                </option>
              ))}
            </Select>
          </Field>
        )}
        {/* The same CRM-aware field the mail composer uses — the recipient is
            prefilled from the invoice, but a second address (the bookkeeper,
            the office) is one keystroke away. */}
        <Field label="To *" htmlFor="mail-to" hint="Separate several addresses with commas.">
          <AddressField id="mail-to" dense={false} value={to} onChange={setTo} placeholder="name@example.com" />
        </Field>
        <Field label="Cc" htmlFor="mail-cc">
          <AddressField id="mail-cc" dense={false} value={cc} onChange={setCc} placeholder="" />
        </Field>
        <Field label="Subject *" htmlFor="mail-subject">
          <Input id="mail-subject" value={subject} onChange={(e) => setSubject(e.target.value)} />
        </Field>
        <Field label="Message" htmlFor="mail-body">
          <Textarea id="mail-body" rows={7} value={body} onChange={(e) => setBody(e.target.value)} />
        </Field>
        <p className="text-xs text-gray-400">
          {invoice.invoice_number}.pdf is attached automatically, your signature is added, and the
          mail is filed on {invoice.recipient_name}'s contact page.
        </p>
        {error && <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>}
      </div>
    </Modal>
  );
}

// ── Main page ────────────────────────────────────────────────────

export default function InvoiceDetailPage() {
  const { id } = useParams<{ id: string }>();
  const isNew = id === "new";
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { user } = useAuth();
  const tenants = useTenants();
  const [searchParams] = useSearchParams();

  const [editing, setEditing] = useState(isNew);
  const openPdf = useOpenInvoicePdf();
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  // Invoicing tenant is choosable on create (Test-Protokoll 2026-07-13, item 4);
  // "" falls back to the active tenant once the user object is loaded.
  const [tenantId, setTenantId] = useState("");
  /* Same order as the incoming form: this form's own choice, then the company
   * the Finance list was showing when New was clicked, then the Settings
   * default. Without the middle step, switching Finance to tenant A and pressing
   * New produced a tenant B invoice (the operator 2026-07-28). */
  const tenantFromList = searchParams.get("tenant") ?? "";
  const listTenantId = tenants.some((t) => String(t.id) === tenantFromList) ? tenantFromList : "";
  const effectiveTenantId = tenantId || listTenantId || String(user?.default_tenant_id ?? "");

  /* A new invoice can arrive with its recipient already chosen — that is what
   * "New invoice" on a contact page does (extra round, 2026-07-29). Read from
   * the URL rather than passed through navigation state so the link is a link:
   * copyable, bookmarkable, and it survives a reload. */
  const seedPersonId = Number(searchParams.get("person")) || null;
  const seedCompanyId = Number(searchParams.get("company")) || null;
  const [recipientType, setRecipientType] = useState<"person" | "company" | null>(
    isNew ? (seedPersonId ? "person" : seedCompanyId ? "company" : null) : null,
  );
  const [recipientId, setRecipientId] = useState<number | null>(
    isNew ? seedPersonId ?? seedCompanyId : null,
  );
  const [recipientLabel, setRecipientLabel] = useState(
    isNew ? searchParams.get("name") ?? "" : "",
  );
  const [issueDate, setIssueDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [dueDate, setDueDate] = useState("");
  const [customerReference, setCustomerReference] = useState("");
  const [notes, setNotes] = useState("");
  // INV-BTC-1: off unless asked for (the operator: "per default off, aber anwählbar").
  const [bitcoinEnabled, setBitcoinEnabled] = useState(false);
  const [lineItems, setLineItems] = useState<LineForm[]>([{ description: "", quantity: "1", unit_price: "" }]);

  const [showRecurringModal, setShowRecurringModal] = useState(false);
  const [recurringResult, setRecurringResult] = useState<Invoice[] | null>(null);
  const [showSendModal, setShowSendModal] = useState(false);
  const [sentNotice, setSentNotice] = useState<InvoiceMailResult | null>(null);

  const { data: invoice, isLoading, isError } = useQuery<Invoice>({
    queryKey: ["invoice", id],
    queryFn: () => api.get(`/invoices/${id}`).then((r) => r.data),
    enabled: !isNew,
  });

  // INV-BTC-1: whose invoices may offer Bitcoin. One company at most (the
  // BTCPay store is its), and the server refuses the switch everywhere else.
  const { data: bitcoinOffer } = useQuery<InvoiceBitcoinOffer>({
    queryKey: ["invoice-bitcoin-offer"],
    queryFn: () => api.get("/invoices/bitcoin-offer").then((r) => r.data),
  });
  const formTenantId = isNew ? Number(effectiveTenantId) : invoice?.tenant_id;
  const bitcoinOffers = bitcoinOffer?.tenant_id != null && bitcoinOffer.tenant_id === formTenantId;

  function loadFormFromInvoice(inv: Invoice) {
    setRecipientType(inv.recipient_person_id ? "person" : "company");
    setRecipientId(inv.recipient_person_id ?? inv.recipient_company_id);
    setRecipientLabel(inv.recipient_name);
    setIssueDate(inv.issue_date);
    setDueDate(inv.due_date);
    setCustomerReference(inv.customer_reference ?? "");
    setNotes(inv.notes ?? "");
    setBitcoinEnabled(inv.bitcoin_enabled);
    setLineItems(
      inv.line_items.length > 0
        ? inv.line_items.map((li) => ({ description: li.description, quantity: li.quantity, unit_price: li.unit_price }))
        : [{ description: "", quantity: "1", unit_price: "" }]
    );
  }

  function startEdit() {
    if (invoice) loadFormFromInvoice(invoice);
    setEditing(true);
  }

  function updateLine(idx: number, field: keyof LineForm, value: string) {
    setLineItems((items) => items.map((li, i) => (i === idx ? { ...li, [field]: value } : li)));
  }
  function addLine() {
    setLineItems((items) => [...items, { description: "", quantity: "1", unit_price: "" }]);
  }
  function removeLine(idx: number) {
    setLineItems((items) => items.filter((_, i) => i !== idx));
  }

  const subtotal = useMemo(
    () => lineItems.reduce((acc, li) => acc + Number(li.quantity || 0) * Number(li.unit_price || 0), 0),
    [lineItems]
  );

  const validLineItems = lineItems.filter((li) => li.description.trim() && li.unit_price !== "");
  const canSave = Boolean(recipientId) && Boolean(issueDate) && validLineItems.length > 0 && (isNew || Boolean(dueDate));

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const payload = {
        // tenant is fixed after create — the number/VAT/PDF all hang off it
        ...(isNew && effectiveTenantId ? { tenant_id: Number(effectiveTenantId) } : {}),
        recipient_person_id: recipientType === "person" ? recipientId : null,
        recipient_company_id: recipientType === "company" ? recipientId : null,
        issue_date: issueDate,
        due_date: dueDate || null,
        customer_reference: customerReference || null,
        notes: notes || null,
        // Only sent where the switch is shown: an edit elsewhere leaves it as it is.
        ...(bitcoinOffers ? { bitcoin_enabled: bitcoinEnabled } : {}),
        line_items: validLineItems.map((li) => ({
          description: li.description,
          quantity: li.quantity || "1",
          unit_price: li.unit_price,
        })),
      };
      if (isNew) {
        const res = await api.post("/invoices", payload);
        qc.invalidateQueries({ queryKey: ["invoices"] });
        setEditing(false);
        navigate(`/finance/invoices/${res.data.id}`, { replace: true });
      } else {
        await api.put(`/invoices/${id}`, payload);
        qc.invalidateQueries({ queryKey: ["invoice", id] });
        qc.invalidateQueries({ queryKey: ["invoices"] });
        setEditing(false);
      }
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not save invoice."
      );
    } finally {
      setSaving(false);
    }
  }

  /* Marking an invoice as sent WITHOUT mailing it — the fallback for an invoice
   * handed over on paper, or one the user sends from their own mail program.
   * The mail route is the normal one now (extra round, 2026-07-29): the PDF
   * rides along automatically and the Sent copy lands on the contact. */
  async function markAsSent() {
    setError(null);
    try {
      const res = await api.post<Invoice>(`/invoices/${id}/send`);
      qc.invalidateQueries({ queryKey: ["invoice", id] });
      qc.invalidateQueries({ queryKey: ["invoices"] });
      await downloadInvoicePdf(res.data.id, res.data.invoice_number);
    } catch {
      setError("Could not mark the invoice as sent.");
    }
  }

  /* Saving the PDF under its own name (FB10 Teil 2, the operator’s durchspiel finding).
   * "View PDF" opens a blob URL, and a blob URL has no Content-Disposition — so
   * Chrome's viewer names the file after the UUID in `blob:…/<uuid>`, and the
   * one function that names it properly only ever ran as a side effect of
   * "Mark as sent". A person who just wants the file had no way to get it. */
  async function downloadPdf(invoiceId: number, invoiceNumber: string) {
    setError(null);
    try {
      await downloadInvoicePdf(invoiceId, invoiceNumber);
    } catch {
      setError("Could not download the PDF.");
    }
  }

  /* Withdrawing a sent invoice (extra round, 2026-07-29). It does not unsend an
   * email — it says the document is out of play, which is the fact the list has
   * to show once a corrected one has gone out in its place. */
  async function unsend() {
    setError(null);
    try {
      await api.post(`/invoices/${id}/unsend`);
      qc.invalidateQueries({ queryKey: ["invoice", id] });
      qc.invalidateQueries({ queryKey: ["invoices"] });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not withdraw the invoice.",
      );
    }
  }

  async function duplicateInvoice() {
    setError(null);
    try {
      const res = await api.post<Invoice>(`/invoices/${id}/duplicate`);
      qc.invalidateQueries({ queryKey: ["invoices"] });
      navigate(`/finance/invoices/${res.data.id}`);
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not duplicate invoice."
      );
    }
  }

  async function deleteDraft() {
    setError(null);
    try {
      await api.delete(`/invoices/${id}`);
      qc.invalidateQueries({ queryKey: ["invoices"] });
      navigate("/finance");
    } catch (err) {
      setConfirmingDelete(false);
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not delete invoice."
      );
    }
  }

  async function transitionTo(newStatus: string) {
    setError(null);
    try {
      await api.put(`/invoices/${id}/status`, { status: newStatus });
      qc.invalidateQueries({ queryKey: ["invoice", id] });
      qc.invalidateQueries({ queryKey: ["invoices"] });
    } catch {
      setError(`Could not change the invoice to ${newStatus}.`);
    }
  }

  // INV-BTC-1: off kills the pay link at once; on brings the same link back.
  async function setBitcoin(enabled: boolean) {
    setError(null);
    try {
      await api.put(`/invoices/${id}/bitcoin`, { enabled });
      qc.invalidateQueries({ queryKey: ["invoice", id] });
      qc.invalidateQueries({ queryKey: ["invoices"] });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not change the Bitcoin offer.",
      );
    }
  }

  // Settling in one click: a payment for exactly what is left (D80).
  async function payInFull() {
    if (!invoice) return;
    setError(null);
    try {
      await api.post(`/invoices/${id}/payments`, {
        amount: invoice.amount_outstanding,
        paid_on: new Date().toISOString().slice(0, 10),
      });
      qc.invalidateQueries({ queryKey: ["invoice", id] });
      qc.invalidateQueries({ queryKey: ["invoices"] });
      qc.invalidateQueries({ queryKey: ["invoices", Number(id), "payments"] });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not record the payment.",
      );
    }
  }

  // Both branches replace the whole page, so both carry the header (D155, and
  // see `PageState`). The "not found" card used to render a breadcrumb and no
  // header at all — the one screen where someone most wants the help link.
  if (!isNew && isLoading) return <PageState title="Invoice" state="loading" />;

  if (!isNew && (isError || !invoice)) {
    return (
      <PageState
        title="Invoice"
        state="error"
        message="This invoice was not found; it may have been deleted."
        action={
          <Link to="/finance">
            <Button>Back to Finance</Button>
          </Link>
        }
      />
    );
  }

  const inv = invoice;
  const title = isNew ? "New invoice" : inv?.invoice_number ?? "";
  /* A sent invoice is editable since the extra round of 2026-07-29 — it keeps
   * its number and the replaced state goes into the change history. The two
   * doors that stay shut are the server's: money already booked against the
   * document, and rows superseded under the old model. */
  const isCorrection = !isNew && inv != null && inv.status !== "draft";
  const canEdit =
    isNew ||
    (inv != null && inv.superseded_by_id === null && Number(inv.amount_paid) === 0);

  /* Action priority (D57/D60): the one thing you would do next to THIS invoice
   * is the filled button in the header. Everything reachable but rare, undoing
   * a payment, reopening, duplicating, generating a series, sits in its own
   * card at the bottom. Before this the page offered six identically grey
   * buttons in a row and the important one was not findable. */
  const primary: { label: string; run: () => void } | null =
    isNew || editing || !inv
      ? null
      : inv.status === "draft"
        ? { label: "Send", run: () => setShowSendModal(true) }
        : ["sent", "overdue", "reminded"].includes(inv.status)
          // Since D80 this records a payment for the whole remainder instead of
          // setting a status. Deliberately still ONE click: paying in full is
          // the normal case (the operator 2026-07-28) and must not get slower because
          // part payments became possible. Everything else is the Payments card.
          ? { label: "Mark as paid", run: payInFull }
          : null;

  // Whatever the header did not take.
  const otherTransitions = inv && !editing ? transitionsFor(inv.status) : [];

  // An invoice belongs to exactly one company, so the page carries that
  // company's accent — same rule as the list's switcher (the operator 2026-07-27).
  // Without this, opening a tenant B invoice from the orange list flips the
  // accent back to the active company's colour.
  const docTenantSlug = tenants.find((t) => t.id === inv?.tenant_id)?.name;

  // FB3 — say the direction in words, and name both ends.
  //
  // the operator: "the only indicator for a user is 'sent' when outgoing". That is
  // exactly backwards as a cue — the status describes where the document is in
  // its workflow, and a reader was inferring the DIRECTION from it. A draft
  // outgoing invoice has no "sent" to read, so it had no marker at all.
  //
  // Colour cannot carry this either: `data-tenant` above tints the page, but
  // blue-versus-orange only tells you the company once you already know the two
  // colours, and it says nothing about which way the money goes. A sentence
  // does both at once, and it is the same sentence on the incoming page with
  // the ends swapped.
  const ourName = tenants.find((t) => t.id === inv?.tenant_id)?.display_name;
  const direction =
    inv && ourName ? (
      <span className="inline-flex items-center gap-1.5 flex-wrap">
        <Badge tone="info">Outgoing</Badge>
        <span>
          {shortCompanyName(ourName)} →{" "}
          <span className="sr-only">to</span>
          {inv.recipient_name || "no recipient yet"}
        </span>
      </span>
    ) : null;

  return (
    <div className="max-w-4xl space-y-4" data-tenant={docTenantSlug}>

      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {title}
            {inv && <InvoiceStatusBadge status={inv.status} />}
            {/* The "edited" marker the operator asked for: one invoice, one number,
                and a visible sign that it is not the version that first went
                out. The detail sits in the change history card below. */}
            {inv && inv.revision_count > 0 && (
              <Badge tone="neutral" title="Corrected after it was sent — see change history">
                Edited
              </Badge>
            )}
            {inv && inv.version > 1 && <span className="text-sm text-gray-400">v{inv.version}</span>}
          </span>
        }
        subtitle={direction}
        actions={
          !editing && !isNew && inv ? (
            <>
              {canEdit && (
                <Button onClick={startEdit}>{isCorrection ? "Correct" : "Edit"}</Button>
              )}
              <Button onClick={() => openPdf(inv.id)}>View PDF</Button>
              <PrintPdfButton url={`/invoices/${inv.id}/pdf`} label="Print" size="md" />
              <Button onClick={() => downloadPdf(inv.id, inv.invoice_number)}>Download PDF</Button>
              {primary && (
                <Button variant="primary" onClick={primary.run}>
                  {primary.label}
                </Button>
              )}
            </>
          ) : undefined
        }
      />

      {/* Below the header since 23-B: the pinned header paints an opaque strip
          over whatever sits within ~30px above it (the operator found the covered
          breadcrumb on a contact page; this was the same bug). */}
      <Breadcrumb current={title} />

      {recurringResult && (
        <div className="bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2 space-y-1">
          <div className="flex items-center justify-between gap-2">
            <p className="text-sm text-emerald-700 font-medium">
              {recurringResult.length} draft {recurringResult.length === 1 ? "invoice" : "invoices"} created,
              each with a reminder to send it
            </p>
            <Button size="sm" variant="ghost" onClick={() => setRecurringResult(null)} aria-label="Dismiss">
              <Icon name="close" inline />
            </Button>
          </div>
          <div className="flex flex-wrap gap-x-3 gap-y-1">
            {recurringResult.map((r) => (
              <Link key={r.id} to={`/finance/invoices/${r.id}`} className="text-xs text-accent-500 hover:underline">
                {r.invoice_number}
              </Link>
            ))}
          </div>
        </div>
      )}

      {sentNotice && inv && (
        <div className="bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2 flex items-center justify-between gap-2">
          <p className="text-sm text-emerald-700">
            Invoice sent with the PDF attached
            {sentNotice.contact_linked ? `, and filed on ${inv.recipient_name}'s contact page` : ""}.
          </p>
          <Button size="sm" variant="ghost" onClick={() => setSentNotice(null)} aria-label="Dismiss">
            <Icon name="close" inline />
          </Button>
        </div>
      )}

      {error && (
        <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
      )}

      {editing ? (
        <>
          {isCorrection && (
            <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              This invoice has already gone out. Saving keeps its number, {inv?.invoice_number}, and
              records what you changed in the change history. Send the corrected copy afterwards.
            </p>
          )}
          <Card>
            <CardHeader title="Invoice details" />
            <CardBody className="space-y-4">
              {isNew && tenants.length > 0 && (
                <Field
                  label="Invoicing company *"
                  htmlFor="tenant"
                  hint="Sets the invoice number, VAT handling and PDF branding; fixed after saving."
                >
                  <Select id="tenant" value={effectiveTenantId} onChange={(e) => setTenantId(e.target.value)}>
                    {tenants.map((t) => (
                      <option key={t.id} value={t.id}>{t.display_name}</option>
                    ))}
                  </Select>
                </Field>
              )}
              <Field label="Recipient *">
                <RecipientPicker
                  type={recipientType}
                  label={recipientLabel}
                  onChange={(t, i, l) => { setRecipientType(t); setRecipientId(i); setRecipientLabel(l); }}
                />
              </Field>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Field label="Issue date *" htmlFor="issue-date">
                  <Input id="issue-date" type="date" value={issueDate} onChange={(e) => setIssueDate(e.target.value)} />
                </Field>
                <Field
                  label={isNew ? "Due date" : "Due date *"}
                  htmlFor="due-date"
                  hint={isNew ? "Optional; defaults to the company's payment terms." : undefined}
                >
                  <Input id="due-date" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
                </Field>
              </div>
              <Field label="Customer reference" htmlFor="customer-ref">
                <Input
                  id="customer-ref"
                  value={customerReference}
                  onChange={(e) => setCustomerReference(e.target.value)}
                />
              </Field>
              <Field label="Notes" htmlFor="notes">
                <Textarea id="notes" value={notes} onChange={(e) => setNotes(e.target.value)} rows={2} />
              </Field>
              {bitcoinOffers && (
                <label className="flex items-start gap-2 text-sm text-gray-700 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={bitcoinEnabled}
                    onChange={(e) => setBitcoinEnabled(e.target.checked)}
                  />
                  <span>
                    Offer payment in Bitcoin
                    <span className="block text-xs text-gray-400">
                      Adds a pay link and QR code under the bank details on the PDF. The bank details stay.
                    </span>
                  </span>
                </label>
              )}
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Line items"
              actions={<Button size="sm" onClick={addLine}>Add line</Button>}
            />
            <CardBody className="space-y-2 max-md:space-y-4">
              {lineItems.map((li, idx) => (
                <div key={idx} className="flex flex-wrap gap-2 items-start">
                  <Input
                    fluid
                    type="text"
                    placeholder="Description"
                    value={li.description}
                    onChange={(e) => updateLine(idx, "description", e.target.value)}
                    className={ROW_LEAD}
                  />
                  <Input
                    fluid
                    type="number"
                    placeholder="Qty"
                    value={li.quantity}
                    min="0"
                    step="0.01"
                    onChange={(e) => updateLine(idx, "quantity", e.target.value)}
                    className="w-20 flex-shrink-0"
                  />
                  <Input
                    fluid
                    type="number"
                    placeholder="Unit price"
                    value={li.unit_price}
                    min="0"
                    step="0.01"
                    onChange={(e) => updateLine(idx, "unit_price", e.target.value)}
                    className="min-w-0 grow basis-24 md:grow-0 md:basis-32"
                  />
                  <Button
                    variant="ghost"
                    onClick={() => removeLine(idx)}
                    disabled={lineItems.length === 1}
                    aria-label="Remove line"
                    className="flex-shrink-0"
                  >
                    <Icon name="close" inline />
                  </Button>
                </div>
              ))}
              <div className="flex justify-end items-baseline gap-3 pt-1">
                <span className="text-sm text-gray-500">Subtotal</span>
                <span className="text-sm font-medium text-gray-900 tabular-nums w-32 text-right">
                  {subtotal.toLocaleString(appLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                </span>
              </div>
              <p className="text-xs text-gray-400 text-right">
                VAT, if applicable, and the final total are calculated on save.
              </p>
            </CardBody>
          </Card>

          {/* Form footer, right-aligned like Modal. Delete sits on the far left,
              deliberately far from Save. */}
          <div className="flex items-center gap-2 flex-wrap">
            {!isNew && inv?.status === "draft" && (
              confirmingDelete ? (
                <span className="flex items-center gap-2 text-sm">
                  <span className="text-gray-500">Delete this draft?</span>
                  <Button size="sm" variant="danger" onClick={deleteDraft}>Delete</Button>
                  <Button size="sm" variant="ghost" onClick={() => setConfirmingDelete(false)}>Keep</Button>
                </span>
              ) : (
                <Button variant="ghost" onClick={() => setConfirmingDelete(true)}>Delete draft</Button>
              )
            )}
            <span className="ml-auto flex items-center gap-2">
              {!isNew && (
                <Button variant="ghost" onClick={() => { setEditing(false); setConfirmingDelete(false); }}>
                  Cancel
                </Button>
              )}
              <Button variant="primary" onClick={save} disabled={saving || !canSave}>
                {saving ? "Saving…" : "Save"}
              </Button>
            </span>
          </div>
        </>
      ) : inv ? (
        <>
          <Card>
            <CardHeader title="Invoice details" />
            <CardBody>
              <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
                <div>
                  <dt className="text-xs text-gray-400 uppercase tracking-wide">Recipient</dt>
                  <dd className="text-sm mt-0.5">
                    <Link
                      to={inv.recipient_person_id ? `/contacts/persons/${inv.recipient_person_id}` : `/contacts/companies/${inv.recipient_company_id}`}
                      className="text-accent-500 hover:underline"
                    >
                      {inv.recipient_name}
                    </Link>
                  </dd>
                </div>
                {inv.payment_state !== "unpaid" && (
                  <div>
                    <dt className="text-xs text-gray-400 uppercase tracking-wide">
                      {inv.payment_state === "paid" ? "Paid" : "Still outstanding"}
                    </dt>
                    <dd className="text-base text-gray-900 mt-0.5 font-semibold tabular-nums">
                      {formatMoney(
                        inv.payment_state === "paid" ? inv.amount_paid : inv.amount_outstanding,
                        inv.currency,
                      )}
                    </dd>
                  </div>
                )}
                <ReadField label="Reference" value={inv.customer_reference} />
                <ReadField label="Issue date" value={formatDate(inv.issue_date)} />
                <ReadField label="Due date" value={formatDate(inv.due_date)} />
                {inv.deposit_amount && (
                  <ReadField
                    label="Deposit due"
                    value={`${formatMoney(inv.deposit_amount, inv.currency)}${
                      inv.deposit_due_date ? ` by ${formatDate(inv.deposit_due_date)}` : ""
                    }`}
                  />
                )}
                <ReadField label="Notes" value={inv.notes} />
                {/* INV-BTC-1: its own switch, not part of Edit, because it
                    changes no amount: a sent or half-paid invoice can get it
                    too, and a correction trail entry would be noise. */}
                {(bitcoinOffers || inv.bitcoin_enabled) && (
                  <div>
                    <dt className="text-xs text-gray-400 uppercase tracking-wide">Bitcoin</dt>
                    <dd className="text-sm mt-0.5 flex items-center gap-2 flex-wrap">
                      <span className="text-gray-700">
                        {inv.bitcoin_enabled ? "Offered on the PDF" : "Not offered"}
                      </span>
                      {bitcoinOffers && inv.superseded_by_id === null && (
                        <Button size="sm" onClick={() => void setBitcoin(!inv.bitcoin_enabled)}>
                          {inv.bitcoin_enabled ? "Turn off" : "Offer Bitcoin"}
                        </Button>
                      )}
                    </dd>
                  </div>
                )}
              </dl>
            </CardBody>
          </Card>

          <PaymentsCard
            kind="invoice"
            documentId={inv.id}
            canRecord={inv.status !== "draft"}
            currency={inv.currency}
            depositAmount={inv.deposit_amount}
          />

          {inv.status !== "draft" && <OneDriveFilingCard kind="invoice" documentId={inv.id} />}

          <Card>
            <CardHeader title="Line items" />
            {/* A list, not a table: three columns of figures left 79px for the
                description on a phone, and the total ran out of the card. */}
            <ul className="divide-y divide-border border-b border-border text-sm">
              {inv.line_items.map((li) => (
                <li key={li.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 px-4 py-2">
                  <span className={cx(ROW_LEAD, "text-gray-700")}>{li.description}</span>
                  <span className="ml-auto flex flex-wrap items-baseline justify-end gap-x-3 text-right tabular-nums">
                    <span className="min-w-8 text-gray-400">{li.quantity}</span>
                    <span className="min-w-24 text-gray-500 md:min-w-28">{formatMoney(li.unit_price, inv.currency)}</span>
                    <span className="min-w-24 font-medium text-gray-900 md:min-w-28">{formatMoney(li.line_total, inv.currency)}</span>
                  </span>
                </li>
              ))}
            </ul>
            <CardBody className="flex flex-col items-end gap-1">
              <div className="flex gap-4 text-sm">
                <span className="text-gray-400">Subtotal</span>
                <span className="text-gray-700 min-w-32 whitespace-nowrap text-right tabular-nums">{formatMoney(inv.subtotal_amount, inv.currency)}</span>
              </div>
              {Number(inv.vat_amount) > 0 && (
                <div className="flex gap-4 text-sm">
                  <span className="text-gray-400">VAT</span>
                  <span className="text-gray-700 min-w-32 whitespace-nowrap text-right tabular-nums">{formatMoney(inv.vat_amount, inv.currency)}</span>
                </div>
              )}
              <div className="flex gap-4 text-base">
                <span className="text-gray-900 font-semibold">Total</span>
                <span className="text-gray-900 font-semibold min-w-32 whitespace-nowrap text-right tabular-nums">
                  {formatMoney(inv.total_amount, inv.currency)}
                </span>
              </div>
            </CardBody>
          </Card>

          <ChangeHistorySection invoice={inv} />
          <VersionHistorySection invoice={inv} />

          <Card>
            <CardHeader title="Other actions" />
            <CardBody className="flex flex-wrap gap-2">
              {otherTransitions.map((next) => (
                <Button key={next} onClick={() => transitionTo(next)}>
                  {transitionLabel(inv.status, next)}
                </Button>
              ))}
              {inv.status === "draft" ? (
                <Button onClick={markAsSent} title="Flip to sent and download the PDF, without mailing it from here">
                  Mark as sent without mailing
                </Button>
              ) : (
                inv.superseded_by_id === null && Number(inv.amount_paid) === 0 && (
                  <Button onClick={unsend} title="Put this invoice back to draft — for one that went out by mistake">
                    Withdraw to draft
                  </Button>
                )
              )}
              <Button onClick={duplicateInvoice} title="Copy this invoice into a fresh, independent draft">
                Duplicate as draft
              </Button>
              <Button onClick={() => setShowRecurringModal(true)}>Generate recurring</Button>
            </CardBody>
          </Card>
        </>
      ) : null}

      {showRecurringModal && inv && (
        <RecurringModal
          invoice={inv}
          onClose={() => setShowRecurringModal(false)}
          onGenerated={(created) => {
            setRecurringResult(created);
            qc.invalidateQueries({ queryKey: ["invoices"] });
          }}
        />
      )}

      {showSendModal && inv && (
        <SendMailModal
          invoice={inv}
          onClose={() => setShowSendModal(false)}
          onSent={(result) => {
            setSentNotice(result);
            qc.invalidateQueries({ queryKey: ["invoice", id] });
            qc.invalidateQueries({ queryKey: ["invoices"] });
            // The Sent copy shows up on the recipient's contact page.
            qc.invalidateQueries({ queryKey: ["contact-mails"] });
          }}
        />
      )}
    </div>
  );
}

function Breadcrumb({ current }: { current: string }) {
  return (
    <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
      <Link to="/finance" className="hover:text-gray-700 hover:underline">Finance</Link>
      <span aria-hidden>/</span>
      <span className="text-gray-700">{current}</span>
    </nav>
  );
}
