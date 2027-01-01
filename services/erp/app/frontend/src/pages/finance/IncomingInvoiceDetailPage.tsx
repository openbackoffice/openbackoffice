import { useState, useEffect, useMemo } from "react";
import { useParams, useNavigate, useSearchParams, Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import type {
  IncomingInvoice,
  Person,
  Company,
  Property,
  LedgerEntryType,
  ExpenseCategoryOption,
} from "@/lib/types";
import {
  LEDGER_CATEGORIES,
  LEDGER_CATEGORY_LABELS,
  LEDGER_TYPE_LABELS,
} from "@/lib/rentalsFormat";
import {
  INCOMING_TRANSITIONS,
  transitionLabel,
  formatMoney,
  formatDate,
  mailRef,
} from "@/lib/invoiceFormat";
import { DocumentKindBadge, IncomingStatusBadge } from "@/components/finance/StatusBadge";
import { Field as ReadField } from "@/components/DetailPrimitives";
import ScanFromOneDrive, { type ScanResult } from "@/components/finance/ScanFromOneDrive";
import { OneDriveDocumentLink } from "@/components/OneDriveLinkField";
import PaymentsCard from "@/components/finance/PaymentsCard";
import { defaultPaymentDate, todayLocal } from "@/components/finance/paymentDate";
import OneDriveFilingCard, { filingQueryKey, uploadFiling } from "@/components/finance/OneDriveFilingCard";
import type { AccountingFilingState } from "@/lib/types";
import QuickCreateContact, { type ContactPrefill } from "@/components/finance/QuickCreateContact";
import { useTenantCurrency, useTenants } from "@/components/TenantBadge";
import { shortCompanyName } from "@/lib/tenantFormat";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  FilePicker,
  Input,
  Modal,
  PageHeader,
  PageState,
  Select,
  Td,
  ROW_LEAD,
} from "@/components/ui";
import { appLocale } from "@/lib/regional";

type LineForm = { description: string; amount: string };

/* The one move the workflow wants next; everything else is a correction and
 * lives further down the page (same action priority as the outgoing detail). */
/* Only the workflow move lives here since D80. Settling is not a status change
 * any more, so "Mark as paid" is handled separately below — it records a payment
 * for the whole outstanding amount, which keeps the operator’s usual case (pay it all,
 * one click) exactly as fast as it was. */
const PRIMARY_NEXT: Record<string, string> = { draft: "approved" };

const PRIMARY_LABEL: Record<string, string> = { approved: "Approve" };

/** Copy this invoice's letterhead into the linked contact's EMPTY fields (D171).
 *
 *  The third scan gap. Filing a NEW supplier has carried the address and the
 *  numbers across since the prefill above; a supplier already in the CRM as a
 *  bare name stayed bare, and re-reading them off the paper was exactly the
 *  typing the scanner exists to remove.
 *
 *  Lives in view mode, not the editor, and that is the point: it acts on what
 *  is SAVED. Offering it beside half-typed fields would let it write a value
 *  the invoice does not carry.
 *
 *  Hidden when there is nothing to give, so it never appears as a button that
 *  does nothing. Whether the contact still has room for it is the backend's
 *  call — asking here would need the contact loaded just to draw a button. */
function FillContactAction({ invoice }: { invoice: IncomingInvoice }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);

  const linked = invoice.counterparty_company_id ?? invoice.counterparty_person_id;
  const hasLetterhead = Boolean(
    invoice.counterparty_address ||
      invoice.counterparty_vat_number ||
      invoice.counterparty_registration_no ||
      invoice.counterparty_email ||
      invoice.counterparty_phone
  );
  if (!linked || !hasLetterhead) return null;

  async function fill() {
    setBusy(true);
    try {
      const res = await api.post<{ filled: string[]; skipped: string[] }>(
        `/incoming-invoices/${invoice.id}/fill-contact`
      );
      const { filled, skipped } = res.data;
      if (filled.length === 0) {
        toast(
          skipped.length > 0
            ? "Nothing to add: this contact already has those details."
            : "Nothing on this invoice to copy across.",
          "error"
        );
      } else {
        toast(`Added ${filled.length === 1 ? "1 field" : `${filled.length} fields`} to the contact`);
        qc.invalidateQueries({ queryKey: ["company"] });
        qc.invalidateQueries({ queryKey: ["person"] });
        qc.invalidateQueries({ queryKey: ["companies"] });
      }
    } catch (err) {
      toast(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not update the contact.",
        "error"
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <button
      type="button"
      onClick={fill}
      disabled={busy}
      className="text-xs text-accent-500 hover:underline mt-1 disabled:text-gray-400"
    >
      {busy ? "Adding…" : "Fill in contact details from this invoice"}
    </button>
  );
}

// ── Counterparty CRM link picker (optional — supplier may not be in the CRM) ──

function CounterpartyPicker({ type, label, suggestedName, prefill, tenantId, onChange, onClear }: {
  type: "person" | "company" | null;
  label: string;
  /* The supplier name from the form next door — typed, or read off the invoice
   * by the scanner. Without it the "add to the CRM" button hung on THIS box's
   * own search text, which after a scan is empty: the name had landed in the
   * field beside it. So the one moment you most want to file a new supplier was
   * the one moment the button was invisible (the operator 2026-07-28: "ich konnte
   * jetzt keinen crm kontakt anlegen, obwohl der ocr schön alle firmeninfos
   * geliefert hat"). */
  suggestedName?: string;
  prefill?: ContactPrefill;
  tenantId?: string;
  onChange: (type: "person" | "company", id: number, label: string) => void;
  onClear: () => void;
}) {
  const [search, setSearch] = useState(label);
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState<{ text: string; link: string } | null>(null);

  useEffect(() => setSearch(label), [label]);

  // include_archived: search always surfaces deactivated contacts (CRM rule);
  // they just can't be picked until reactivated — same as the outgoing picker.
  const { data: persons = [] } = useQuery<Person[]>({
    queryKey: ["counterparty-persons", search],
    queryFn: () => api.get("/persons", { params: { search, include_archived: true } }).then((r) => r.data),
    enabled: open && search.trim().length > 0,
  });
  const { data: companies = [] } = useQuery<Company[]>({
    queryKey: ["counterparty-companies", search],
    queryFn: () => api.get("/companies", { params: { search, include_archived: true } }).then((r) => r.data),
    enabled: open && search.trim().length > 0,
  });

  function select(t: "person" | "company", entityId: number, entityLabel: string) {
    onChange(t, entityId, entityLabel);
    setSearch(entityLabel);
    setOpen(false);
    setNotice(null);
  }

  function blockDeactivated(contactUrl: string) {
    setNotice({
      text: "This contact is deactivated; reactivate it on its contact page before linking it.",
      link: contactUrl,
    });
  }

  const showDropdown = open && search.trim().length > 0 && (persons.length > 0 || companies.length > 0);
  // What you typed here wins; otherwise the name from the invoice itself.
  const nameToCreate = search.trim() || (suggestedName ?? "").trim();

  return (
    <div className="relative">
      <Input
        type="text"
        value={search}
        onChange={(e) => {
          setSearch(e.target.value);
          setOpen(true);
          if (e.target.value === "") onClear();
        }}
        onFocus={() => setOpen(true)}
        placeholder="Search the CRM, optional"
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
                className={`w-full max-md:min-h-[44px] text-left px-3 py-2 text-sm hover:bg-gray-100 flex items-center justify-between gap-2 ${p.is_archived ? "text-gray-400" : "text-gray-700"}`}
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
                className={`w-full max-md:min-h-[44px] text-left px-3 py-2 text-sm hover:bg-gray-100 flex items-center justify-between gap-2 ${c.status === "archived" ? "text-gray-400" : "text-gray-700"}`}
              >
                <span className="flex items-center gap-2 min-w-0 truncate">
                  {c.name}
                  {c.status === "archived" && <Badge>Deactivated</Badge>}
                </span>
                <span className="text-xs uppercase text-gray-400 flex-shrink-0">Company</span>
              </button>
            ))}
          </div>
        </>
      )}
      {/* A supplier you have never billed before is the normal case here, so the
          way to add one has to be right where you notice it is missing (the operator
          2026-07-28: "Ich habe bei der rechnung eigentlich auch gleich den crm
          kontakt anlegen wollen. Gibt aber nicht, also übersprungen."). Same
          component as the outgoing recipient picker. */}
      {creating ? (
        <QuickCreateContact
          initialName={nameToCreate}
          prefill={prefill}
          tenantId={tenantId}
          onCreated={(t, entityId, entityLabel) => {
            setCreating(false);
            select(t, entityId, entityLabel);
          }}
          onCancel={() => setCreating(false)}
        />
      ) : (
        nameToCreate.length > 0 && !type && (
          <Button type="button" variant="ghost" size="sm" icon="plus"
            onClick={() => { setCreating(true); setOpen(false); }}>
            Add “{nameToCreate}” to the CRM
          </Button>
        )
      )}
      {notice && (
        <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mt-1">
          {notice.text} <Link to={notice.link} className="underline">Open contact</Link>
        </p>
      )}
    </div>
  );
}

// ── Main page ────────────────────────────────────────────────────

export default function IncomingInvoiceDetailPage() {
  const { id } = useParams<{ id: string }>();
  const isNew = id === "new";
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const qc = useQueryClient();
  const { user, can } = useAuth();
  const tenants = useTenants();

  const [editing, setEditing] = useState(isNew);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Billed tenant is choosable on create only (mirrors the outgoing invoice form,
  // decision 2026-07-13); "" falls back to the active tenant once user is loaded.
  const [tenantId, setTenantId] = useState("");
  /* Which company a new document starts on, in falling order of how specific
   * the answer is: what you picked in this form, then the company the Finance
   * list was showing when you clicked New, then your default from Settings.
   *
   * The middle step is the fix for the operator’s 2026-07-28 report: switching Finance
   * to tenant A and pressing New gave a tenant B form, because only the last step
   * existed. Guarded against a stale or forbidden id in the URL — an unknown
   * value would leave the Select showing nothing at all. */
  const tenantFromList = searchParams.get("tenant") ?? "";
  const listTenantId = tenants.some((t) => String(t.id) === tenantFromList) ? tenantFromList : "";
  const effectiveTenantId = tenantId || listTenantId || String(user?.default_tenant_id ?? "");
  const homeCurrency = useTenantCurrency()(effectiveTenantId ? Number(effectiveTenantId) : null);

  /* What kind of document this row is being filed from (FB10 Teil 2). Only a
   * scan that waived the classifier changes it, and only on a new row — an
   * existing row's label comes from the server and is never edited. */
  const [documentKind, setDocumentKind] =
    useState<IncomingInvoice["document_kind"]>("invoice");

  const [counterpartyName, setCounterpartyName] = useState("");
  const [crmType, setCrmType] = useState<"person" | "company" | null>(null);
  const [crmId, setCrmId] = useState<number | null>(null);
  const [crmLabel, setCrmLabel] = useState("");
  const [bankName, setBankName] = useState("");
  const [accountNumber, setAccountNumber] = useState("");
  const [branchCode, setBranchCode] = useState("");
  const [swiftBic, setSwiftBic] = useState("");
  const [referenceToUse, setReferenceToUse] = useState("");
  const [amount, setAmount] = useState("");
  const [issueDate, setIssueDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [dueDate, setDueDate] = useState("");
  const [externalRef, setExternalRef] = useState("");
  const [depositAmount, setDepositAmount] = useState("");
  const [depositDueDate, setDepositDueDate] = useState("");
  /* What the scanner read ABOUT the supplier, as opposed to about the invoice.
   * Held here rather than saved anywhere: it exists only to prefill the CRM
   * quick-create, and it is discarded with the page if nobody uses it. */
  const [scannedContact, setScannedContact] = useState<ContactPrefill | null>(null);
  const [lineItems, setLineItems] = useState<LineForm[]>([]);

  const { data: invoice, isLoading, isError } = useQuery<IncomingInvoice>({
    queryKey: ["incoming-invoice", id],
    queryFn: () => api.get(`/incoming-invoices/${id}`).then((r) => r.data),
    enabled: !isNew,
  });

  /* An expense rather than a supplier invoice (EXP-1: the same row with
   * `document_kind = "payment_slip"`). Read this high up because the paying
   * handlers below need it as well as the cards further down — what it changes
   * on screen is spelled out where those cards are built. */
  const isSlip = invoice?.document_kind === "payment_slip";

  /* The category labels, for a slip only. Up here with the other hooks, NOT
   * beside the card that renders them: this component returns early while the
   * invoice loads and when it is missing, and a hook below an early return
   * runs on some renders and not others. React calls that "Rendered more hooks
   * than during the previous render" and takes the whole page down to the
   * error boundary, which is precisely what the first version of this did. */
  const { data: expenseCategories = [] } = useQuery<ExpenseCategoryOption[]>({
    queryKey: ["expense-categories"],
    queryFn: () => api.get("/expenses/categories").then((r) => r.data),
    staleTime: 5 * 60_000,
    // Only this one kind of document has a category, so only it pays for it.
    enabled: isSlip,
  });

  function loadForm(inv: IncomingInvoice) {
    setCounterpartyName(inv.counterparty_name);
    setCrmType(inv.counterparty_person_id ? "person" : inv.counterparty_company_id ? "company" : null);
    setCrmId(inv.counterparty_person_id ?? inv.counterparty_company_id);
    setCrmLabel(inv.counterparty_person_id || inv.counterparty_company_id ? inv.counterparty_name : "");
    setBankName(inv.counterparty_bank_name ?? "");
    setAccountNumber(inv.counterparty_account_number ?? "");
    setBranchCode(inv.counterparty_branch_code ?? "");
    setSwiftBic(inv.counterparty_swift_bic ?? "");
    setReferenceToUse(inv.counterparty_reference_to_use ?? "");
    // The letterhead now lives on the document (D171). Reading it back here is
    // what makes "add this supplier to the CRM" work on a reloaded page and on
    // a draft the automatic intake created — before, it only ever existed for
    // the few seconds after a scan in this tab.
    setScannedContact({
      email: inv.counterparty_email,
      address: inv.counterparty_address,
      vatNumber: inv.counterparty_vat_number,
      registration: inv.counterparty_registration_no,
      phone: inv.counterparty_phone,
    });
    setAmount(inv.amount);
    setIssueDate(inv.issue_date);
    setDueDate(inv.due_date);
    setExternalRef(inv.external_ref ?? "");
    setDepositAmount(inv.deposit_amount ?? "");
    setDepositDueDate(inv.deposit_due_date ?? "");
    setLineItems(inv.line_items.map((li) => ({ description: li.description, amount: li.amount })));
  }

  function startEdit() {
    if (invoice) loadForm(invoice);
    setEditing(true);
  }

  function updateLine(idx: number, field: keyof LineForm, value: string) {
    setLineItems((items) => items.map((li, i) => (i === idx ? { ...li, [field]: value } : li)));
  }

  // When a known CRM contact is picked, prefill bank details ("da bekannt" —
  // Test-Protokoll 2026-07-13, Frage B). The contact's OWN card is the first
  // source since FB5: the sentence this comment used to carry ("the CRM records
  // themselves carry no bank fields") stopped being true in FB2, and the operator hit
  // the gap immediately — bank details filed on the contact, form stayed empty.
  // The contact's most recent incoming invoice remains the fallback, and the
  // only source for the payment reference, which the card does not carry.
  // Best-effort and non-destructive: only empty fields are filled, never overwritten.
  const [prefillNote, setPrefillNote] = useState<string | null>(null);
  async function applyKnownBankDetails(type: "person" | "company", entityId: number) {
    try {
      const base = type === "person" ? "persons" : "companies";
      let fromCard = false;
      let fromInvoice = false;
      const fill = (
        cur: string,
        next: string | null | undefined,
        setter: (v: string) => void,
        mark: (v: boolean) => void,
      ) => {
        if (!cur.trim() && next) { setter(next); mark(true); }
      };
      const cardMark = (v: boolean) => { fromCard = v || fromCard; };
      const invMark = (v: boolean) => { fromInvoice = v || fromInvoice; };

      const contact: Person | Company = await api.get(`/${base}/${entityId}`).then((r) => r.data);
      fill(bankName, contact.bank_name, setBankName, cardMark);
      fill(accountNumber, contact.bank_account_number, setAccountNumber, cardMark);
      fill(branchCode, contact.bank_branch_code, setBranchCode, cardMark);
      fill(swiftBic, contact.bank_swift_bic, setSwiftBic, cardMark);

      const list: IncomingInvoice[] = await api.get(`/${base}/${entityId}/incoming-invoices`).then((r) => r.data);
      const src = list.find((inv) =>
        inv.counterparty_bank_name || inv.counterparty_account_number || inv.counterparty_branch_code ||
        inv.counterparty_swift_bic || inv.counterparty_reference_to_use
      );
      if (src) {
        fill(bankName, src.counterparty_bank_name, setBankName, invMark);
        fill(accountNumber, src.counterparty_account_number, setAccountNumber, invMark);
        fill(branchCode, src.counterparty_branch_code, setBranchCode, invMark);
        fill(swiftBic, src.counterparty_swift_bic, setSwiftBic, invMark);
        fill(referenceToUse, src.counterparty_reference_to_use, setReferenceToUse, invMark);
      }
      setPrefillNote(
        fromCard
          ? "Bank details prefilled from the contact."
          : fromInvoice
            ? "Bank details prefilled from this contact's last invoice."
            : null,
      );
    } catch {
      /* prefill is best-effort — never block the picker on it */
    }
  }

  // Apply what the scanner read (Session 15). Overwrites rather than only filling
  // gaps, unlike applyKnownBankDetails above: that one fires as a side effect of
  // picking a contact, this one is an explicit "read this document" click, so the
  // document is what the user asked to see. Fields the model could not read stay
  // untouched, and every field remains editable before saving.
  function applyScan(result: ScanResult, kind: IncomingInvoice["document_kind"]) {
    const f = result.fields;
    setDocumentKind(kind);
    if (f.counterparty_name) setCounterpartyName(f.counterparty_name);
    if (f.amount !== null) setAmount(f.amount);
    if (f.issue_date) setIssueDate(f.issue_date);
    if (f.due_date) setDueDate(f.due_date);
    if (f.deposit_amount !== null) setDepositAmount(f.deposit_amount);
    if (f.deposit_due_date !== null) setDepositDueDate(f.deposit_due_date);
    if (f.line_items.length > 0) setLineItems(f.line_items.map((li) => ({ ...li })));
    if (f.counterparty_bank_name) setBankName(f.counterparty_bank_name);
    if (f.counterparty_account_number) setAccountNumber(f.counterparty_account_number);
    if (f.counterparty_branch_code) setBranchCode(f.counterparty_branch_code);
    if (f.counterparty_swift_bic) setSwiftBic(f.counterparty_swift_bic);
    if (f.counterparty_reference_to_use) setReferenceToUse(f.counterparty_reference_to_use);
    setScannedContact({
      email: f.counterparty_email,
      address: f.counterparty_address,
      vatNumber: f.counterparty_vat_number,
      registration: f.counterparty_registration_no,
      phone: f.counterparty_phone,
    });
    if (result.contact_match) {
      const match = result.contact_match;
      setCrmType(match.company_id ? "company" : "person");
      setCrmId(match.company_id ?? match.person_id);
      setCrmLabel(match.name);
      setPrefillNote(null); // the document's own bank details win over the contact's last invoice
    }
  }

  const validLineItems = lineItems.filter((li) => li.description.trim() && li.amount !== "");
  const lineSum = useMemo(
    () => validLineItems.reduce((acc, li) => acc + Number(li.amount || 0), 0),
    [validLineItems]
  );

  const canSave = Boolean(counterpartyName.trim()) && amount !== "" && Boolean(issueDate) && Boolean(dueDate);

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const payload = {
        // tenant is fixed after create — only sent on the initial POST
        ...(isNew && effectiveTenantId ? { tenant_id: Number(effectiveTenantId) } : {}),
        // Same rule, same reason: the document label is settled at create time,
        // and the edit form must never send it back (the schema forbids it).
        ...(isNew && documentKind !== "invoice" ? { document_kind: documentKind } : {}),
        counterparty_name: counterpartyName.trim(),
        counterparty_person_id: crmType === "person" ? crmId : null,
        counterparty_company_id: crmType === "company" ? crmId : null,
        counterparty_bank_name: bankName.trim() || null,
        counterparty_account_number: accountNumber.trim() || null,
        counterparty_branch_code: branchCode.trim() || null,
        counterparty_swift_bic: swiftBic.trim() || null,
        counterparty_reference_to_use: referenceToUse.trim() || null,
        // Carried through unchanged rather than shown as five more inputs: this
        // is what the DOCUMENT said, and the place to correct it is the contact
        // it gets filed into, not a second copy of a letterhead.
        counterparty_address: scannedContact?.address || null,
        counterparty_vat_number: scannedContact?.vatNumber || null,
        counterparty_registration_no: scannedContact?.registration || null,
        counterparty_email: scannedContact?.email || null,
        counterparty_phone: scannedContact?.phone || null,
        amount,
        // No currency (NI-2 b2): a new invoice gets its company's, an edit
        // keeps the one it has. Until b2 this sent "ZAR" on every save.
        issue_date: issueDate,
        due_date: dueDate,
        line_items: validLineItems,
        external_ref: externalRef.trim() || null,
        deposit_amount: depositAmount === "" ? null : depositAmount,
        // A date without an amount would be a due date for nothing.
        deposit_due_date: depositAmount === "" ? null : depositDueDate || null,
      };
      if (isNew) {
        const res = await api.post("/incoming-invoices", payload);
        qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
        setEditing(false);
        navigate(`/finance/incoming/${res.data.id}`, { replace: true });
      } else {
        await api.put(`/incoming-invoices/${id}`, payload);
        qc.invalidateQueries({ queryKey: ["incoming-invoice", id] });
        qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
        setEditing(false);
      }
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not save incoming invoice."
      );
    } finally {
      setSaving(false);
    }
  }

  async function transitionTo(newStatus: string) {
    setError(null);
    try {
      await api.put(`/incoming-invoices/${id}/status`, { status: newStatus });
      qc.invalidateQueries({ queryKey: ["incoming-invoice", id] });
      qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : `Could not change the invoice to ${newStatus}.`
      );
    }
  }

  // "Mark as paid" is now a payment for the whole remainder, in one click
  // (the operator 2026-07-28: paying in full is the usual case and must not get
  // slower). Part payments go through the Payments card instead.
  const [payingInFull, setPayingInFull] = useState(false);
  // Sits next to the button rather than behind a dialog: a colleague already knows
  // who paid at the moment he clicks, and a prompt would turn the one-click
  // case the operator asked to keep fast into two. Empty is fine.
  const [paidBy, setPaidBy] = useState("");
  const { data: payers = [] } = useQuery<string[]>({
    queryKey: ["payment-payers"],
    queryFn: () => api.get("/payments/payers").then((r) => r.data),
  });

  // FIN-FILE-1: files chosen next to "Mark as paid" / in "Already paid". The
  // invoice picker only appears when the ERP has no copy of its own (not from
  // "Invoices to be paid", not from a mail) — otherwise that copy is filed.
  const toast = useToast();
  const [payInvoiceFile, setPayInvoiceFile] = useState<File | null>(null);
  const [payPopFile, setPayPopFile] = useState<File | null>(null);
  const { data: filing } = useQuery<AccountingFilingState>({
    queryKey: filingQueryKey("incoming", Number(id)),
    queryFn: () => api.get(`/accounting-filings/incoming/${id}`).then((r) => r.data),
    enabled: !!id && id !== "new",
  });
  const offerFiling = !!filing?.enabled && !!filing.root_configured;
  const offerInvoiceFile =
    offerFiling &&
    !filing?.document_source &&
    !filing?.filings.some((f) => f.kind !== "proof_of_payment" && f.status !== "failed");

  /** After the payment is in: hand over what was chosen. A failed upload does
   *  not undo the payment — it says so, and the filing card offers it again. */
  async function fileChosen(paidOn: string) {
    const jobs: [File, boolean][] = [];
    if (payInvoiceFile && offerInvoiceFile) jobs.push([payInvoiceFile, false]);
    if (payPopFile && offerFiling) jobs.push([payPopFile, true]);
    for (const [file, pop] of jobs) {
      try {
        await uploadFiling(Number(id), file, { proofOfPayment: pop, paidOn });
      } catch (err) {
        toast(
          axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
            ? `Paid, but ${file.name} was not filed: ${err.response.data.detail}`
            : `Paid, but ${file.name} was not filed.`,
          "error",
        );
      }
    }
    setPayInvoiceFile(null);
    setPayPopFile(null);
    qc.invalidateQueries({ queryKey: filingQueryKey("incoming", Number(id)) });
  }

  function refreshMoney() {
    qc.invalidateQueries({ queryKey: filingQueryKey("incoming", Number(id)) });
    qc.invalidateQueries({ queryKey: ["incoming-invoice", id] });
    qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
    qc.invalidateQueries({ queryKey: ["incoming-invoices", Number(id), "payments"] });
    qc.invalidateQueries({ queryKey: ["payment-payers"] });
    qc.invalidateQueries({ queryKey: ["dashboard-cashflow"] });
    qc.invalidateQueries({ queryKey: ["dashboard-outstanding"] });
  }

  async function payInFull() {
    if (!invoice) return;
    setPayingInFull(true);
    setError(null);
    try {
      /* Today for a supplier invoice, the slip's own date for an expense.
       * `paymentDate.ts` carries the reasoning and the measured case; this
       * path and the Payments card below both read it from there, because
       * three places deciding it is how two of them came to be wrong. */
      const paidOn = defaultPaymentDate({
        documentKind: invoice.document_kind,
        issueDate: invoice.issue_date,
        today: new Date(),
      });
      await api.post(`/incoming-invoices/${id}/payments`, {
        amount: invoice.amount_outstanding,
        paid_on: paidOn,
        paid_by: paidBy.trim() || null,
      });
      await fileChosen(paidOn);
      refreshMoney();
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not record the payment.",
      );
    } finally {
      setPayingInFull(false);
    }
  }

  /* "This is already paid" — settling a draft in one step (FB10 Teil 2).
   *
   * The mail attachment has its own door, but every OTHER way a document gets
   * in — the OneDrive scan, the folder watcher, plain typing — ends at a draft
   * with no shortcut, and the operator’s proof of payment came in through one of them.
   * The endpoint behind this is generic on purpose, so this ONE panel serves
   * all of those instead of a slip UI per intake path. */
  const [settling, setSettling] = useState(false);
  const [settleAmount, setSettleAmount] = useState("");
  const [settlePaidOn, setSettlePaidOn] = useState("");
  const [settleBusy, setSettleBusy] = useState(false);

  function startSettle() {
    if (!invoice) return;
    setError(null);
    setSettleAmount(invoice.amount);
    // The document's own date beats today, whatever kind it is: "Already paid"
    // means the money moved before the document reached us, and the payment
    // date is the fact being recorded. (Not `defaultPaymentDate`, which asks
    // the narrower question for a form that records a payment NOW.)
    setSettlePaidOn(invoice.issue_date || todayLocal(new Date()));
    setSettling(true);
  }

  async function confirmSettle() {
    setSettleBusy(true);
    setError(null);
    try {
      await api.post(`/incoming-invoices/${id}/record-payment`, {
        amount: settleAmount,
        paid_on: settlePaidOn,
        paid_by: paidBy.trim() || null,
      });
      await fileChosen(settlePaidOn);
      setSettling(false);
      refreshMoney();
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not record this as paid.",
      );
    } finally {
      setSettleBusy(false);
    }
  }

  /* "Assign to rental" (FB10, IMP3) — a paid bill counts towards a property.
   *
   * Only on a fully paid invoice: the rentals ledger records money that moved,
   * and an unpaid bill is an intention. Investment is the default because the
   * case that prompted this is furnishing — CapEx, which raises the ROI's
   * denominator — and `furnishing` already existed as a category. */
  const [assigning, setAssigning] = useState(false);
  const [assignProperty, setAssignProperty] = useState("");
  const [assignType, setAssignType] = useState<LedgerEntryType>("investment");
  const [assignCategory, setAssignCategory] = useState("furnishing");
  const [assignBusy, setAssignBusy] = useState(false);

  const canAssignRental = can("rentals", "manage");
  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
    // Only fetched where the button can appear — a finance-only login has no
    // business pulling the property list.
    enabled:
      canAssignRental && invoice?.payment_state === "paid" && !invoice?.rental_assignment,
  });

  async function assignToRental() {
    if (!assignProperty) return;
    setAssignBusy(true);
    setError(null);
    try {
      await api.post(`/incoming-invoices/${id}/assign-rental`, {
        property_id: Number(assignProperty),
        entry_type: assignType,
        category: assignCategory,
      });
      setAssigning(false);
      qc.invalidateQueries({ queryKey: ["incoming-invoice", id] });
      // The property's own screens read the ledger and the ROI it feeds.
      qc.invalidateQueries({ queryKey: ["property-ledger"] });
      qc.invalidateQueries({ queryKey: ["property-roi"] });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not assign this invoice to a rental.",
      );
    } finally {
      setAssignBusy(false);
    }
  }

  // D123 — the way back from a payment recorded by mistake. Before this, an
  // incoming invoice that read as paid offered no action at all: "paid" is not
  // a key in the transition map, so the header lost Edit and every status
  // button, and the only door was the Remove button on each row of the Payments
  // card further down.
  // FB5 — throwing away a draft nobody wants. Same rule the outgoing side has
  // had since E6: drafts only, because everything past draft is the accounting
  // trail. Navigates away rather than re-rendering a page whose subject is gone.
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  async function deleteInvoice() {
    setDeleting(true);
    setError(null);
    try {
      await api.delete(`/incoming-invoices/${id}`);
      // Navigate BEFORE invalidating. The other order refetches the queries
      // this page still has mounted — including the payments of the invoice
      // that no longer exists — and puts a 404 in the console for a request
      // whose answer nobody was going to read.
      navigate("/finance?tab=incoming");
      qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not delete this draft.",
      );
      setConfirmDelete(false);
    } finally {
      setDeleting(false);
    }
  }

  const [confirmCorrect, setConfirmCorrect] = useState(false);
  const [correcting, setCorrecting] = useState(false);
  async function correctInvoice() {
    setCorrecting(true);
    setError(null);
    try {
      await api.post(`/incoming-invoices/${id}/correct`);
      refreshMoney();
      setConfirmCorrect(false);
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not correct this invoice.",
      );
    } finally {
      setCorrecting(false);
    }
  }

  // See `PageState` — a page-replacing return keeps the bell and the `?`.
  if (!isNew && isLoading) return <PageState title="Incoming invoice" state="loading" />;

  if (!isNew && (isError || !invoice)) {
    return (
      <PageState
        title="Incoming invoice"
        state="error"
        message="This incoming invoice was not found; it may have been deleted."
        action={
          <Link to="/finance?tab=incoming">
            <Button>Back to Finance</Button>
          </Link>
        }
      />
    );
  }

  const inv = invoice;
  const title = isNew ? "New incoming invoice" : inv?.counterparty_name ?? "";

  /* This page is built for a supplier invoice, and an expense is the same row
   * with a different meaning (EXP-1: `document_kind = "payment_slip"`). Four
   * things read wrong on a till slip if nothing distinguishes the two, and all
   * four were measured on 2026-12-11 while correcting three real receipts:
   *
   *   · the card said "Invoice details" over a Checkers slip,
   *   · "Due date" was shown and held the same day as the issue date — an
   *     expense is paid at the till, so the field is a copy by construction
   *     and a reader has to work out that it means nothing,
   *   · "Issue date" is the date ON the slip, and calling it that invites the
   *     reading that cost us two wrong months in the first place,
   *   · the category, what it was paid with and who paid were nowhere, though
   *     they are the three facts that decide which column of the year's sheet
   *     the amount lands in.
   *
   * Nothing is hidden that carries information: the bank details, line items
   * and payment-reference blocks already hide themselves when empty, which on
   * a slip they are.
   *
   * (`isSlip` and the category query are read up where the invoice query is.
   * They cannot live here: this page returns early while it loads and when the
   * invoice is missing, so a hook below those returns runs on some renders and
   * not others — "Rendered more hooks than during the previous render", which
   * is what the page did on the first try at this.) */
  const expenseCategoryLabel = inv?.expense_category
    ? expenseCategories.find((c) => c.key === inv.expense_category)?.label ?? inv.expense_category
    : null;
  const canEdit = isNew || inv?.status === "draft";
  const hasBankDetails = Boolean(
    inv && (inv.counterparty_bank_name || inv.counterparty_account_number || inv.counterparty_branch_code || inv.counterparty_swift_bic || inv.counterparty_reference_to_use)
  );

  const primaryNext = inv && !editing ? PRIMARY_NEXT[inv.status] : undefined;
  const otherTransitions =
    inv && !editing ? (INCOMING_TRANSITIONS[inv.status] ?? []).filter((s) => s !== primaryNext) : [];
  // Any money recorded can be taken back, not only a fully paid invoice: a part
  // payment entered against the wrong document is the same mistake.
  const canCorrect = Boolean(inv && !editing && inv.payment_state !== "unpaid");
  // Drafts only, and never one with money against it — the backend enforces
  // both; hiding the button keeps someone from meeting the rule as an error.
  const canDelete = Boolean(
    inv && !editing && inv.status === "draft" && inv.payment_state === "unpaid",
  );

  // Same rule as the outgoing detail page: the document's company colours the
  // page (the operator 2026-07-27).
  const docTenantSlug = tenants.find((t) => t.id === inv?.tenant_id)?.name;

  // FB3 — the same sentence as the outgoing page with the ends swapped, so the
  // two pages are told apart by reading rather than by remembering which route
  // you clicked. The tone differs too (warning vs info): money leaving and money
  // arriving should not look identical at a glance.
  const ourName = tenants.find((t) => t.id === inv?.tenant_id)?.display_name;
  const direction =
    inv && ourName ? (
      <span className="inline-flex items-center gap-1.5 flex-wrap">
        <Badge tone="warning">Incoming</Badge>
        <span>
          {inv.counterparty_name || "unknown supplier"} →{" "}
          <span className="sr-only">to</span>
          {shortCompanyName(ourName)}
        </span>
      </span>
    ) : null;

  return (
    <div className="max-w-4xl space-y-4" data-tenant={docTenantSlug}>

      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {title}
            {inv && <IncomingStatusBadge status={inv.status} />}
            {inv && <DocumentKindBadge kind={inv.document_kind} />}
          </span>
        }
        subtitle={direction}
        actions={
          !editing && !isNew && inv ? (
            <>
              {/* The way back. A slip is reached from the Expenses tab, and
                  the browser's back button is the only other route there —
                  which is gone the moment somebody opens the page from a
                  search result or a link in Telegram. */}
              {isSlip && (
                <Link to="/finance?tab=expenses">
                  <Button>All expenses</Button>
                </Link>
              )}
              {canEdit && <Button onClick={startEdit}>Edit</Button>}
              {inv.status === "draft" && !settling && (
                <Button onClick={startSettle}>Already paid</Button>
              )}
              {primaryNext && (
                <Button variant="primary" onClick={() => transitionTo(primaryNext)}>
                  {PRIMARY_LABEL[primaryNext] ?? `Mark as ${primaryNext}`}
                </Button>
              )}
              {/* One click for the whole amount, which is what nearly every
                  invoice needs. Anything else is the Payments card below. */}
              {inv.status === "approved" && inv.payment_state !== "paid" && (
                <>
                  <Input
                    dense
                    fluid
                    className="w-40"
                    list="incoming-payer-options"
                    aria-label="Paid by"
                    placeholder="Paid by (optional)"
                    value={paidBy}
                    onChange={(e) => setPaidBy(e.target.value)}
                  />
                  <datalist id="incoming-payer-options">
                    {payers.map((p) => (
                      <option key={p} value={p} />
                    ))}
                  </datalist>
                  {offerInvoiceFile && (
                    <FilePicker
                      file={payInvoiceFile}
                      onChange={setPayInvoiceFile}
                      accept="application/pdf,image/*"
                      buttonLabel="Invoice file…"
                      emptyLabel="none"
                    />
                  )}
                  {offerFiling && (
                    <FilePicker
                      file={payPopFile}
                      onChange={setPayPopFile}
                      accept="application/pdf,image/*"
                      buttonLabel="Proof of payment…"
                      emptyLabel="optional"
                    />
                  )}
                  <Button variant="primary" onClick={payInFull} disabled={payingInFull}>
                    {payingInFull ? "Recording…" : "Mark as paid"}
                  </Button>
                </>
              )}
            </>
          ) : undefined
        }
      />

      {/* Below the header — see InvoiceDetailPage. */}
      <Breadcrumb current={title} />

      {error && (
        <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
      )}

      {/* What this bill paid for, once it is paid (FB10, IMP3). Shown to
          everyone who can see the invoice; only a rentals writer gets the
          button, and the backend checks that too. */}
      {inv?.rental_assignment && !editing && (
        <p className="text-sm text-gray-600 bg-card-raised border border-border rounded-lg px-3 py-2">
          Assigned to rental{" "}
          {inv.rental_assignment.property_name ? (
            <Link
              to={`/rentals/${inv.rental_assignment.property_id}`}
              className="text-accent-600 underline"
            >
              {inv.rental_assignment.property_name}
            </Link>
          ) : (
            <span className="text-gray-400">(a property you cannot see)</span>
          )}{" "}
          as {LEDGER_TYPE_LABELS[inv.rental_assignment.entry_type].toLowerCase()} ·{" "}
          {LEDGER_CATEGORY_LABELS[inv.rental_assignment.category] ?? inv.rental_assignment.category}.
          <span className="text-gray-400"> Remove the ledger entry on the property to undo this.</span>
        </p>
      )}

      {inv?.payment_state === "paid" && !inv.rental_assignment && canAssignRental && !editing && (
        assigning ? (
          <Card>
            <CardHeader title="Assign to a rental" />
            <CardBody className="space-y-3">
              <p className="text-sm text-gray-500">
                Books the amount paid against a property, so it counts towards
                that property's figures. Investment raises the capital base and
                moves the ROI; expense reduces the net result.
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <Field label="Property *" htmlFor="assign-property">
                  <Select
                    id="assign-property"
                    value={assignProperty}
                    onChange={(e) => setAssignProperty(e.target.value)}
                  >
                    <option value="">Choose…</option>
                    {properties.map((p) => (
                      <option key={p.id} value={String(p.id)}>{p.name}</option>
                    ))}
                  </Select>
                </Field>
                <Field label="Type *" htmlFor="assign-type">
                  <Select
                    id="assign-type"
                    value={assignType}
                    onChange={(e) => {
                      const t = e.target.value as LedgerEntryType;
                      setAssignType(t);
                      // The category list depends on the type — keeping a stale
                      // one would send a combination the backend rejects with a 422.
                      setAssignCategory(LEDGER_CATEGORIES[t][0]);
                    }}
                  >
                    {/* Income is omitted on purpose: a supplier bill is not income. */}
                    <option value="investment">{LEDGER_TYPE_LABELS.investment}</option>
                    <option value="expense">{LEDGER_TYPE_LABELS.expense}</option>
                  </Select>
                </Field>
                <Field label="Category *" htmlFor="assign-category">
                  <Select
                    id="assign-category"
                    value={assignCategory}
                    onChange={(e) => setAssignCategory(e.target.value)}
                  >
                    {LEDGER_CATEGORIES[assignType].map((c) => (
                      <option key={c} value={c}>{LEDGER_CATEGORY_LABELS[c] ?? c}</option>
                    ))}
                  </Select>
                </Field>
              </div>
              <p className="text-xs text-gray-400">
                The amount paid and the date of the last payment are used.
              </p>
              <div className="flex gap-2">
                <Button
                  variant="primary"
                  onClick={assignToRental}
                  disabled={assignBusy || !assignProperty}
                >
                  {assignBusy ? "Assigning…" : "Assign"}
                </Button>
                <Button variant="ghost" onClick={() => setAssigning(false)} disabled={assignBusy}>
                  Cancel
                </Button>
              </div>
            </CardBody>
          </Card>
        ) : (
          <p className="text-sm text-gray-500">
            Was this for one of the rentals?{" "}
            <button className="text-accent-600 underline" onClick={() => setAssigning(true)}>
              Assign to a rental
            </button>
          </p>
        )
      )}

      {settling && inv && (
        <Card>
          <CardHeader title="Record as a paid expense" />
          <CardBody className="space-y-3">
            <p className="text-sm text-gray-500">
              This files the document as approved and fully paid in one step. The
              amount you confirm becomes both the total and the payment.
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <Field label="Amount paid *" htmlFor="settle-amount">
                <Input
                  id="settle-amount"
                  inputMode="decimal"
                  value={settleAmount}
                  onChange={(e) => setSettleAmount(e.target.value)}
                />
              </Field>
              <Field label="Paid on *" htmlFor="settle-paid-on">
                <Input
                  id="settle-paid-on"
                  type="date"
                  value={settlePaidOn}
                  onChange={(e) => setSettlePaidOn(e.target.value)}
                />
              </Field>
              <Field label="Paid by" htmlFor="settle-paid-by">
                <Input
                  id="settle-paid-by"
                  list="settle-payer-options"
                  placeholder="Optional"
                  value={paidBy}
                  onChange={(e) => setPaidBy(e.target.value)}
                />
              </Field>
            </div>
            {/* Its own id: the header carries a second payer datalist for the
                approved case, and two elements sharing an id is one status
                change away from being genuinely broken. */}
            <datalist id="settle-payer-options">
              {payers.map((p) => (
                <option key={p} value={p} />
              ))}
            </datalist>
            {offerFiling && (
              <div className="flex flex-wrap items-center gap-4">
                {offerInvoiceFile && (
                  <FilePicker
                    file={payInvoiceFile}
                    onChange={setPayInvoiceFile}
                    accept="application/pdf,image/*"
                    buttonLabel="Document file…"
                    emptyLabel="none"
                  />
                )}
                <FilePicker
                  file={payPopFile}
                  onChange={setPayPopFile}
                  accept="application/pdf,image/*"
                  buttonLabel="Proof of payment…"
                  emptyLabel="optional"
                />
              </div>
            )}
            <div className="flex gap-2">
              <Button
                variant="primary"
                onClick={confirmSettle}
                disabled={settleBusy || !settleAmount.trim() || !settlePaidOn}
              >
                {settleBusy ? "Recording…" : "Record as paid"}
              </Button>
              <Button variant="ghost" onClick={() => setSettling(false)} disabled={settleBusy}>
                Cancel
              </Button>
            </div>
          </CardBody>
        </Card>
      )}

      {/* The automatic intake created this draft but could not read everything.
          It says WHAT it could not read rather than just flagging the row —
          "check this" without a reason is a task, not information. Editing or
          approving the draft clears it. */}
      {inv?.needs_review && !editing && (
        <div className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
          <strong className="font-medium">Imported automatically, not checked yet.</strong>
          {/* The reason is partly the model's own note, which usually ends in a
              full stop already — appending one unconditionally printed "itself..". */}
          {inv.review_reason && (
            <span> {/[.!?]$/.test(inv.review_reason) ? inv.review_reason : `${inv.review_reason}.`}</span>
          )}
          <span> Edit or approve it once the figures are right.</span>
        </div>
      )}

      {editing ? (
        <>
          <Card>
            <CardHeader title="Invoice details" />
            <CardBody className="space-y-4">
              {isNew && tenants.length > 0 && (
                <Field label="Billed company *" htmlFor="tenant" hint="Fixed after saving.">
                  <Select id="tenant" value={effectiveTenantId} onChange={(e) => setTenantId(e.target.value)}>
                    {tenants.map((t) => (
                      <option key={t.id} value={String(t.id)}>{t.display_name}</option>
                    ))}
                  </Select>
                </Field>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Field label="Counterparty name *" htmlFor="counterparty">
                  <Input
                    id="counterparty"
                    value={counterpartyName}
                    onChange={(e) => setCounterpartyName(e.target.value)}
                  />
                </Field>
                <Field label="Link to CRM contact" hint="Optional; a supplier need not be in the CRM.">
                  <CounterpartyPicker
                    type={crmType}
                    label={crmLabel}
                    suggestedName={counterpartyName}
                    prefill={scannedContact ?? undefined}
                    tenantId={effectiveTenantId}
                    onChange={(t, i, l) => {
                      setCrmType(t); setCrmId(i); setCrmLabel(l);
                      if (!counterpartyName.trim()) setCounterpartyName(l);
                      applyKnownBankDetails(t, i);
                    }}
                    onClear={() => { setCrmType(null); setCrmId(null); setCrmLabel(""); setPrefillNote(null); }}
                  />
                </Field>
              </div>
              {prefillNote && <p className="text-xs text-emerald-700">{prefillNote}</p>}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Field label={`Amount (${homeCurrency}) *`} htmlFor="amount">
                  <Input id="amount" type="number" value={amount} onChange={(e) => setAmount(e.target.value)} />
                </Field>
                <Field label="Reference to use when paying" htmlFor="pay-ref">
                  <Input id="pay-ref" value={referenceToUse} onChange={(e) => setReferenceToUse(e.target.value)} />
                </Field>
                <Field label="Issue date *" htmlFor="issue-date">
                  <Input id="issue-date" type="date" value={issueDate} onChange={(e) => setIssueDate(e.target.value)} />
                </Field>
                <Field label="Due date *" htmlFor="due-date">
                  <Input id="due-date" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
                </Field>
                <Field
                  label="Deposit due"
                  htmlFor="deposit-amount"
                  hint="Only if part of the total is due earlier than the due date."
                >
                  <Input id="deposit-amount" type="number" value={depositAmount}
                         onChange={(e) => setDepositAmount(e.target.value)} />
                </Field>
                <Field label="Deposit due date" htmlFor="deposit-due-date">
                  <Input id="deposit-due-date" type="date" value={depositDueDate}
                         onChange={(e) => setDepositDueDate(e.target.value)} />
                </Field>
              </div>
              <ScanFromOneDrive
                value={externalRef}
                onChange={setExternalRef}
                onScanned={applyScan}
                disabled={saving}
                homeCurrency={homeCurrency}
              />
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Counterparty bank details"
              subtitle="Needed later for the payment batch export; optional while drafting."
            />
            <CardBody className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <Field label="Bank name" htmlFor="bank-name">
                <Input id="bank-name" value={bankName} onChange={(e) => setBankName(e.target.value)} />
              </Field>
              <Field label="Account number" htmlFor="account-number">
                <Input id="account-number" value={accountNumber} onChange={(e) => setAccountNumber(e.target.value)} />
              </Field>
              <Field label="Branch code" htmlFor="branch-code">
                <Input id="branch-code" value={branchCode} onChange={(e) => setBranchCode(e.target.value)} />
              </Field>
              <Field label="SWIFT / BIC" htmlFor="swift-bic">
                <Input id="swift-bic" value={swiftBic} onChange={(e) => setSwiftBic(e.target.value)} />
              </Field>
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Line items"
              subtitle="Optional; the amount field above is what gets paid."
              actions={
                <Button size="sm" onClick={() => setLineItems((items) => [...items, { description: "", amount: "" }])}>
                  Add line
                </Button>
              }
            />
            <CardBody className="space-y-2">
              {lineItems.length === 0 ? (
                <p className="text-sm text-gray-400">No line items.</p>
              ) : (
                lineItems.map((li, idx) => (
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
                      placeholder="Amount"
                      value={li.amount}
                      min="0"
                      step="0.01"
                      onChange={(e) => updateLine(idx, "amount", e.target.value)}
                      className="min-w-0 grow basis-24 md:grow-0 md:basis-32"
                    />
                    <Button
                      variant="ghost"
                      onClick={() => setLineItems((items) => items.filter((_, i) => i !== idx))}
                      aria-label="Remove line"
                      className="flex-shrink-0"
                    >
                      <Icon name="close" inline />
                    </Button>
                  </div>
                ))
              )}
              {validLineItems.length > 0 && (
                <div className="flex items-center justify-end gap-3 pt-1">
                  <span className="text-xs text-gray-400 tabular-nums">
                    Line item sum {lineSum.toLocaleString(appLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </span>
                  {Number(amount || 0) !== lineSum && (
                    <Button size="sm" onClick={() => setAmount(lineSum.toFixed(2))}>
                      Use as amount
                    </Button>
                  )}
                </div>
              )}
            </CardBody>
          </Card>

          <div className="flex items-center justify-end gap-2">
            {!isNew && (
              <Button variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
            )}
            <Button variant="primary" onClick={save} disabled={saving || !canSave}>
              {saving ? "Saving…" : "Save"}
            </Button>
          </div>
        </>
      ) : inv ? (
        <>
          <Card>
            <CardHeader title={isSlip ? "Expense details" : "Invoice details"} />
            <CardBody>
              <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
                <div>
                  <dt className="text-xs text-gray-400 uppercase tracking-wide">Counterparty</dt>
                  <dd className="text-sm mt-0.5">
                    {inv.counterparty_person_id || inv.counterparty_company_id ? (
                      <Link
                        to={inv.counterparty_person_id ? `/contacts/persons/${inv.counterparty_person_id}` : `/contacts/companies/${inv.counterparty_company_id}`}
                        className="text-accent-500 hover:underline"
                      >
                        {inv.counterparty_name}
                      </Link>
                    ) : (
                      <span className="text-gray-900">{inv.counterparty_name}</span>
                    )}
                  </dd>
                  <FillContactAction invoice={inv} />
                </div>
                <div>
                  <dt className="text-xs text-gray-400 uppercase tracking-wide">Amount</dt>
                  <dd className="text-base text-gray-900 mt-0.5 font-semibold tabular-nums">
                    {formatMoney(inv.amount, inv.currency)}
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
                <ReadField
                  label={isSlip ? "Date on the receipt" : "Issue date"}
                  value={formatDate(inv.issue_date)}
                />
                {!isSlip && <ReadField label="Due date" value={formatDate(inv.due_date)} />}
                {isSlip && (
                  <>
                    <ReadField
                      label="Category"
                      value={expenseCategoryLabel ?? "Uncategorised"}
                    />
                    <ReadField
                      label="Paid with"
                      value={
                        inv.expense_paid_with_label
                          ? inv.expense_paid_by_person
                            ? `${inv.expense_paid_with_label} (${inv.expense_paid_by_person})`
                            : inv.expense_paid_with_label
                          : null
                      }
                    />
                  </>
                )}
                {inv.deposit_amount && (
                  <ReadField
                    label="Deposit due"
                    value={`${formatMoney(inv.deposit_amount, inv.currency)}${
                      inv.deposit_due_date ? ` by ${formatDate(inv.deposit_due_date)}` : ""
                    }`}
                  />
                )}
                <ReadField label="Payment reference" value={inv.counterparty_reference_to_use} />
                {inv.external_ref && (
                  <div className="min-w-0">
                    <dt className="text-xs text-gray-400 uppercase tracking-wide">Original document</dt>
                    <dd className="text-sm mt-0.5">
                      {/* THREE shapes in one field. Session 25 put two there: a
                          OneDrive web link a person picked, or the folder path
                          of a document the watcher found — the second is not
                          clickable, and pretending otherwise would hand the
                          user a dead link, so the component makes that call.
                          23-C added "Open ↗" beside it, which fetches the
                          document itself instead of loading OneDrive's web UI
                          around it. FB5 adds `mail:<id>/<filename>`, which IS
                          navigable, just inside the app. */}
                      {mailRef(inv.external_ref) ? (
                        <Link
                          to={`/mail?mail=${mailRef(inv.external_ref)!.mailId}`}
                          className="text-accent-600 underline hover:text-accent-900 break-all"
                        >
                          {mailRef(inv.external_ref)!.filename}
                          <span className="text-gray-400 no-underline"> · from the mail it arrived in</span>
                        </Link>
                      ) : (
                        <OneDriveDocumentLink value={inv.external_ref} />
                      )}
                    </dd>
                  </div>
                )}
              </dl>
            </CardBody>
          </Card>

          <PaymentsCard
            kind="incoming-invoice"
            documentId={inv.id}
            canRecord={inv.status !== "draft"}
            currency={inv.currency}
            depositAmount={inv.deposit_amount}
            defaultPaidOn={defaultPaymentDate({
              documentKind: inv.document_kind,
              issueDate: inv.issue_date,
              today: new Date(),
            })}
          />

          <OneDriveFilingCard
            kind="incoming"
            documentId={inv.id}
            paid={inv.payment_state === "paid"}
          />

          {hasBankDetails && (
            <Card>
              <CardHeader title="Counterparty bank details" />
              <CardBody>
                <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
                  <ReadField label="Bank name" value={inv.counterparty_bank_name} />
                  <ReadField label="Account number" value={inv.counterparty_account_number} />
                  <ReadField label="Branch code" value={inv.counterparty_branch_code} />
                  <ReadField label="SWIFT / BIC" value={inv.counterparty_swift_bic} />
                </dl>
              </CardBody>
            </Card>
          )}

          {inv.line_items.length > 0 && (
            <Card>
              <CardHeader title="Line items" />
              <table className="w-full text-sm">
                <tbody>
                  {inv.line_items.map((li, idx) => (
                    <tr key={idx}>
                      <Td>{li.description}</Td>
                      <Td className="text-gray-900 text-right w-32 font-medium tabular-nums">
                        {formatMoney(li.amount, inv.currency)}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          )}

          {(otherTransitions.length > 0 || canCorrect) && (
            <Card>
              <CardHeader
                title="Other actions"
                subtitle={
                  canCorrect
                    ? "A payment recorded by mistake can be taken back here."
                    : undefined
                }
              />
              <CardBody className="flex flex-wrap gap-2">
                {otherTransitions.map((next) => (
                  <Button key={next} onClick={() => transitionTo(next)}>
                    {transitionLabel(inv.status, next)}
                  </Button>
                ))}
                {canCorrect && (
                  <Button variant="danger-ghost" onClick={() => setConfirmCorrect(true)}>
                    Correct this invoice
                  </Button>
                )}
              </CardBody>
            </Card>
          )}

          {/* FB5 — a draft can be thrown away, which incoming invoices could
              not do at all until this round. Both automatic routes produce the
              occasional draft nobody wants (a statement the scanner took for a
              bill, a duplicate, a misfired button), and the only options were
              to edit it into something true or leave it in the books. Under
              Danger zone, the FB2 convention, and only while it is a draft. */}
          {canDelete && (
            <Card className="border-red-300">
              <CardHeader
                title="Danger zone"
                subtitle="Deleting removes this draft for good. Approved invoices cannot be deleted."
              />
              <CardBody>
                <Button variant="danger-ghost" onClick={() => setConfirmDelete(true)}>
                  Delete this draft
                </Button>
              </CardBody>
            </Card>
          )}
        </>
      ) : null}

      {confirmDelete && inv && (
        <Modal
          title="Delete this draft?"
          onClose={() => setConfirmDelete(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setConfirmDelete(false)} disabled={deleting}>
                Cancel
              </Button>
              <Button variant="danger" onClick={deleteInvoice} disabled={deleting}>
                {deleting ? "Deleting…" : "Delete draft"}
              </Button>
            </>
          }
        >
          <div className="space-y-3 text-sm text-gray-700">
            <p>
              {inv.counterparty_name} · {formatMoney(inv.amount, inv.currency)} will be removed.
              This cannot be undone.
            </p>
            <p className="text-gray-500">
              The document itself is untouched — it stays in OneDrive or in the mail it arrived
              with, and can be read again from there.
            </p>
          </div>
        </Modal>
      )}

      {confirmCorrect && inv && (
        <Modal
          title="Correct this invoice"
          onClose={() => setConfirmCorrect(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setConfirmCorrect(false)} disabled={correcting}>
                Cancel
              </Button>
              <Button variant="danger" onClick={correctInvoice} disabled={correcting}>
                {correcting ? "Correcting…" : "Remove payments and reopen"}
              </Button>
            </>
          }
        >
          <div className="space-y-3 text-sm text-gray-700">
            <p>
              {formatMoney(inv.amount_paid, inv.currency)} recorded against this invoice will be
              removed, and the invoice becomes an editable draft again.
            </p>
            <p className="text-gray-500">
              Use this when the payment never happened. If only one instalment was wrong, remove
              that single payment in the Payments card instead.
            </p>
          </div>
        </Modal>
      )}
    </div>
  );
}

function Breadcrumb({ current }: { current: string }) {
  return (
    <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
      <Link to="/finance?tab=incoming" className="hover:text-gray-700 hover:underline">Finance</Link>
      <span aria-hidden>/</span>
      <span className="text-gray-700">{current}</span>
    </nav>
  );
}
