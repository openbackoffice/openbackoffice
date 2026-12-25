import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { useIsTouchDevice } from "@/lib/useIsMobile";
import { useToast } from "@/components/Toast";
import { useTenants, useTenantCurrency } from "@/components/TenantBadge";
import { shortCompanyName } from "@/lib/tenantFormat";
import type {
  ExpenseCategoryOption,
  ExpensePaidWith,
  RecordExpenseResult,
} from "@/lib/types";
import type { ScanResult } from "@/components/finance/ScanFromOneDrive";
import { scannedDateWarning } from "@/components/finance/scannedDateWarning";
import { expenseRelease, type ExpenseRelease } from "@/components/finance/expenseRelease";
import {
  Button,
  Field,
  FilePicker,
  Input,
  Modal,
  Segmented,
  Select,
  cx,
} from "@/components/ui";

/* Record expense (EXP-1) — one dialog for the three ways money leaves:
 * a company card at the till, cash, and a card of somebody's own.
 *
 * WHY A DIALOG AND NOT A PAGE. The thing this has to beat is the operator standing
 * at a till with a phone. A route means a navigation, a back button and a lost
 * form if anything interrupts; a dialog over the list he was already looking at
 * keeps the whole act to: button, photo, two taps, Save.
 *
 * THE PHOTO IS OPTIONAL AND THE SCAN IS A SUGGESTION. Those are separate
 * decisions and both matter. Optional, because a cash purchase at a farm stall
 * has no slip to photograph and an expense nobody can record is an expense that
 * stays in the black hole. A suggestion, because the amount is the one field
 * that must not be wrong: the scanner fills it in and the person confirms it,
 * which is the same rule the OneDrive scan has followed since Session 15.
 *
 * The scan runs on `POST /incoming-invoices/scan`, the existing reader. The
 * photo is therefore uploaded twice — once to be read, once to be filed. That
 * is deliberate: the alternative is holding the bytes on the server between two
 * requests, and a reader that cannot be re-run on the same photo is a reader
 * nobody can correct a misread with. */

/** The backend phrases its own refusals for a reader ("Say who paid, for
 *  cash."), so those come through verbatim. Anything else still shows what
 *  there is rather than a tidy dead end — the Session 15 lesson that
 *  ScanFromOneDrive carries the long version of. */
function describeFailure(e: unknown): string {
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  const status = (e as { response?: { status?: number } })?.response?.status;
  if (status === 413) return "That file is too large.";
  if (status) return `It did not save (server said ${status}).`;
  return (e as Error)?.message || "It did not save.";
}

const PAID_WITH_OPTIONS: { value: ExpensePaidWith; label: string }[] = [
  { value: "company_card", label: "Company card" },
  { value: "cash", label: "Cash" },
  { value: "private_card", label: "Private card" },
];

/** Cash and a private card leave somebody out of pocket, so they need a name. */
function needsPerson(paidWith: ExpensePaidWith): boolean {
  return paidWith === "cash" || paidWith === "private_card";
}

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

export default function RecordExpenseDialog({
  tenantId,
  onClose,
  onRecorded,
}: {
  /** The company the list is showing. "" or "all" leaves it to the backend's
   *  default, so the dialog always offers an explicit choice. */
  tenantId: string;
  onClose: () => void;
  onRecorded: () => void;
}) {
  const { user } = useAuth();
  const tenants = useTenants();
  const toast = useToast();
  const qc = useQueryClient();
  const onTouch = useIsTouchDevice();
  const currencyOf = useTenantCurrency();

  const [file, setFile] = useState<File | null>(null);
  const [scanning, setScanning] = useState(false);
  const [scanNote, setScanNote] = useState<string | null>(null);
  /* Set by the scan, cleared the moment the date is typed over: once a person
   * has put the date in by hand there is nothing left to warn about. */
  const [dateAmbiguous, setDateAmbiguous] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /* Non-null while the dialog is waiting for a yes, holding the sentence it is
   * waiting on. Thrown away whenever a field changes, because the sentence
   * would then be describing an expense that no longer matches the form. */
  const [release, setRelease] = useState<ExpenseRelease | null>(null);

  const [company, setCompany] = useState(
    tenantId && tenantId !== "all" ? tenantId : String(user?.default_tenant_id ?? ""),
  );
  const [amount, setAmount] = useState("");
  const [spentOn, setSpentOn] = useState(today());
  const [paidTo, setPaidTo] = useState("");
  const [category, setCategory] = useState("");
  const [paidWith, setPaidWith] = useState<ExpensePaidWith>("company_card");
  const [person, setPerson] = useState("");

  const [addingCategory, setAddingCategory] = useState(false);
  const [newCategory, setNewCategory] = useState("");

  const { data: categories = [] } = useQuery<ExpenseCategoryOption[]>({
    queryKey: ["expense-categories"],
    queryFn: () => api.get("/expenses/categories").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  /* The person's own name, prefilled the moment "Cash" or "Private card" is
   * chosen: nine times in ten the one who photographs the slip is the one who
   * paid, and typing your own name into your own ERP is a small insult. Still
   * editable — a colleague hands the operator a slip often enough. */
  useEffect(() => {
    if (needsPerson(paidWith) && !person) setPerson(user?.name || "");
  }, [paidWith]); // eslint-disable-line react-hooks/exhaustive-deps

  /* Scan as soon as a photo exists, without a second button to find. The guard
   * is the file identity, not a boolean: picking a different photo must scan
   * again, and re-rendering must not. */
  const scannedFor = useRef<File | null>(null);
  useEffect(() => {
    if (!file || scannedFor.current === file) return;
    scannedFor.current = file;
    void scan(file);
  }, [file]); // eslint-disable-line react-hooks/exhaustive-deps

  async function scan(picked: File) {
    setScanning(true);
    setScanNote(null);
    setError(null);
    try {
      const form = new FormData();
      form.append("file", picked, picked.name);
      // A till slip is a payment document, never an invoice — without the
      // waiver the classifier turns it away, which is correct of it and
      // useless to us (FB10).
      form.append("read_as", "invoice");
      const { data } = await api.post<ScanResult>("/incoming-invoices/scan", form);
      const fields = data.fields;
      if (fields.amount) setAmount(String(fields.amount));
      if (fields.issue_date) {
        setSpentOn(fields.issue_date);
        setDateAmbiguous(fields.issue_date_ambiguous === true);
      }
      if (fields.counterparty_name) setPaidTo(fields.counterparty_name);
      setScanNote("Read from the photo. Check the amount before saving.");
    } catch (e) {
      // A photo the reader cannot make sense of is normal — a crumpled slip, a
      // bad light. It must not block the expense: the fields stay typeable and
      // the photo is still filed.
      setScanNote("Could not read the photo. Type the amount and the shop in yourself.");
    } finally {
      setScanning(false);
    }
  }

  /* Creates the typed category and returns its key, or null if the server
   *  refused. Separate from the button so that Save can use it too — see
   *  `save()` for why it has to. */
  async function createTypedCategory(): Promise<string | null> {
    const label = newCategory.trim();
    if (!label) return null;
    try {
      const { data } = await api.post<ExpenseCategoryOption>("/expenses/categories", { label });
      await qc.invalidateQueries({ queryKey: ["expense-categories"] });
      setCategory(data.key);
      setAddingCategory(false);
      setNewCategory("");
      toast(`"${data.label}" is on the list for both companies now.`);
      return data.key;
    } catch (e) {
      setError(describeFailure(e));
      return null;
    }
  }

  /* A date worth a second look — another month, or a reading the slip leaves
   * open. Computed on every render rather than stored, so correcting the
   * field makes the line disappear as you type (scannedDateWarning.ts). */
  const dateWarning = scannedDateWarning({
    value: spentOn,
    ambiguous: dateAmbiguous,
    today: new Date(),
  });

  /* The three things the release sentence has to name besides the amount and
   * the date. All read from what the form holds now, so the sentence can never
   * describe a different company or category than the one that is selected. */
  const chosenTenant = tenants.find((t) => String(t.id) === company);
  const companyName = chosenTenant ? shortCompanyName(chosenTenant.display_name) : null;
  const currency = currencyOf(company ? Number(company) : null);
  const labelOf = (key: string): string | null =>
    key ? categories.find((c) => c.key === key)?.label ?? key : null;

  /* Any change to the form invalidates a pending release: the sentence on
   * screen would otherwise still describe the figures it was built from. An
   * effect rather than a line in each onChange, because there are eight of
   * them and the ninth is the one that would be forgotten. */
  useEffect(() => {
    setRelease(null);
  }, [amount, spentOn, paidTo, category, newCategory, company, paidWith, person]);

  async function save() {
    setError(null);
    if (!amount.trim()) return setError("How much was it?");
    if (!paidTo.trim()) return setError("Where did the money go?");
    if (needsPerson(paidWith) && !person.trim()) {
      return setError("Say who paid, so it can be paid back.");
    }

    /* A typed-but-not-added category used to be thrown away in silence.
     * Measured on 2026-12-11, the operator’s first real round: "staff" was typed into
     * the New category field, Record expense was pressed, the receipt was
     * saved with no category at all and no category "staff" was ever created.
     * The small Add button beside the field did not read as something that had
     * to be pressed, and reasonably so — nothing else in this dialog has to be
     * confirmed field by field.
     *
     * So Save takes it. The other way out would be to block Save and explain,
     * but that teaches a person to press two buttons where they meant one.
     * A form that can be saved while unused text is sitting in it must not do
     * so quietly; taking the text is the quiet thing that is also right.
     *
     * If the server refuses the name (too short, already on the list), nothing
     * is recorded: the reason is on screen and the amount is still in the
     * form. Saving the expense with no category at that point would be the
     * original bug with an error message on top. */
    let chosen = category;
    if (addingCategory && newCategory.trim()) {
      const created = await createTypedCategory();
      if (!created) return;
      chosen = created;
    }

    /* Read it back before writing, when there is something worth reading back.
     * `expenseRelease` decides that and says why; this only decides which of
     * the two presses the person is on. */
    if (!release) {
      const asked = expenseRelease({
        company: companyName,
        date: spentOn,
        amount,
        currency,
        categoryLabel: labelOf(chosen),
        dateWarning,
        today: new Date(),
      });
      if (asked) {
        setRelease(asked);
        return;
      }
    }

    setSaving(true);
    try {
      const form = new FormData();
      form.append("amount", amount.trim());
      form.append("spent_on", spentOn);
      form.append("paid_to", paidTo.trim());
      form.append("paid_with", paidWith);
      if (chosen) form.append("category", chosen);
      if (needsPerson(paidWith)) form.append("paid_by_person", person.trim());
      if (company) form.append("tenant_id", company);
      if (file) form.append("file", file, file.name);
      const { data } = await api.post<RecordExpenseResult>("/expenses", form);
      toast(
        data.filing_note
          ? `Expense recorded. ${data.filing_note}`
          : file
            ? "Expense recorded, and the slip is on its way to the accounting folder."
            : "Expense recorded.",
      );
      onRecorded();
      onClose();
    } catch (e) {
      setError(describeFailure(e));
    } finally {
      setSaving(false);
    }
  }

  const companyOptions = tenants.map((t) => ({
    value: String(t.id),
    label: shortCompanyName(t.display_name),
  }));

  return (
    <Modal
      title="Record expense"
      onClose={onClose}
      // Closing would throw away a photographed slip and the fields read off
      // it, so the backdrop does not dismiss (the CampaignSection rule).
      dismissOnBackdrop={false}
      footer={
        <>
          <Button onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button variant="primary" onClick={save} disabled={saving || scanning}>
            {saving ? "Saving…" : release ? "Yes, record it" : "Record expense"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {/* The button says what will actually happen when it is pressed.
            `capture="environment"` opens the camera on a phone and the file
            picker on a desktop, and until 2026-12-11 the label promised a
            camera in both cases — the operator saw the picker open on his PC and
            asked for the obvious: "aber dann müsste es doch auf desktop 'pick
            receipt' heissen". The choice follows the pointer, not the window
            width (useIsTouchDevice), because a laptop window dragged narrow is
            still a laptop. */}
        <Field
          label="Receipt"
          hint={
            onTouch
              ? "This opens the camera. Without a photo the expense is still recorded, just without a document in the folder."
              : "Pick a photo or a PDF of the slip. Without one the expense is still recorded, just without a document in the folder."
          }
        >
          <FilePicker
            file={file}
            onChange={setFile}
            accept="image/jpeg,image/png,image/webp,application/pdf"
            capture="environment"
            buttonLabel={
              file
                ? onTouch
                  ? "Replace photo…"
                  : "Replace receipt…"
                : onTouch
                  ? "Photograph receipt…"
                  : "Pick receipt…"
            }
            emptyLabel="No receipt attached"
            disabled={scanning || saving}
          />
        </Field>

        {(scanning || scanNote) && (
          <p className={cx("text-xs", scanning ? "text-gray-400" : "text-gray-500")}>
            {scanning ? "Reading the receipt…" : scanNote}
          </p>
        )}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Amount">
            <Input
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
              // decimal, not number: a phone shows a keypad with a comma, and
              // the money parser takes "1 234,56" as readily as "1234.56".
              inputMode="decimal"
              placeholder="0.00"
              autoFocus
            />
          </Field>
          <Field label="Date on the receipt">
            <Input
              type="date"
              value={spentOn}
              max={today()}
              onChange={(e) => {
                setSpentOn(e.target.value);
                setDateAmbiguous(false);
              }}
            />
            {dateWarning && (
              <p className="mt-1 text-xs text-amber-600" role="status">
                {dateWarning}
              </p>
            )}
          </Field>
        </div>

        <Field label="Paid to" hint="The shop or supplier, as it reads on the slip.">
          <Input value={paidTo} onChange={(e) => setPaidTo(e.target.value)} placeholder="Checkers, Builders, …" />
        </Field>

        {companyOptions.length > 1 && (
          <Field label="Company" hint="Whose folder the receipt and the sheet belong to.">
            <Segmented value={company} options={companyOptions} onChange={setCompany} ariaLabel="Company" />
          </Field>
        )}

        <Field label="Category">
          {addingCategory ? (
            <div className="flex flex-wrap items-center gap-2">
              <Input
                fluid
                className="flex-1 min-w-40"
                value={newCategory}
                onChange={(e) => setNewCategory(e.target.value)}
                // Enter adds it, as in the two other inline add fields in the
                // app (rentals checklist, inventory sections). Not the thing
                // that fixes the lost category — Save takes it either way —
                // just the key a person reaches for anyway.
                onKeyDown={(e) => {
                  if (e.key === "Enter") void createTypedCategory();
                }}
                placeholder="What kind of spending?"
              />
              <Button size="sm" variant="primary" onClick={() => void createTypedCategory()}>
                Add
              </Button>
              <Button size="sm" onClick={() => setAddingCategory(false)}>
                Cancel
              </Button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Select
                fluid
                className="flex-1 min-w-40"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
              >
                <option value="">Pick a category…</option>
                {categories.map((c) => (
                  <option key={c.key} value={c.key}>
                    {c.label}
                  </option>
                ))}
              </Select>
              <Button size="sm" onClick={() => setAddingCategory(true)}>
                New category…
              </Button>
            </div>
          )}
        </Field>

        <Field label="Paid with">
          <Segmented
            value={paidWith}
            options={PAID_WITH_OPTIONS}
            onChange={(v) => setPaidWith(v as ExpensePaidWith)}
            ariaLabel="Paid with"
          />
        </Field>

        {needsPerson(paidWith) && (
          <Field label="Paid by" hint="Who was out of pocket. Shown in the list until it is settled.">
            <Input value={person} onChange={(e) => setPerson(e.target.value)} />
          </Field>
        )}

        {/* The release step (EXP-1 follow-up, the operator’s "ja, freigeben"). It
            sits at the bottom, directly above the button that acts on it, and
            only appears when `expenseRelease` found something to read out —
            the reasoning for that is in expenseRelease.ts. The sentence is
            first and largest, because it is the thing to be read; the reasons
            are underneath in smaller type, because they explain why it is
            being asked at all. */}
        {release && (
          <div
            className="space-y-2 rounded-md border border-amber-200 bg-amber-50 p-3"
            role="status"
          >
            <p className="text-sm text-amber-900">{release.sentence}</p>
            <ul className="space-y-1">
              {release.reasons.map((reason) => (
                <li key={reason} className="text-xs text-amber-700">
                  {reason}
                </li>
              ))}
            </ul>
            <p className="text-xs text-amber-700">
              Correct anything above, or press Yes, record it.
            </p>
          </div>
        )}

        {error && <p className="text-sm text-red-600">{error}</p>}
      </div>
    </Modal>
  );
}
