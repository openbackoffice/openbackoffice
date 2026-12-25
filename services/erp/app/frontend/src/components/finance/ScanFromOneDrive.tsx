import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import { useToast } from "@/components/Toast";
import {
  fetchOneDriveDocument,
  OneDriveConsentRequiredError,
  OneDriveFetchError,
  OneDriveNotConnectedError,
} from "@/lib/onedriveGraph";
import { acquireGraphToken, grantOneDriveFileAccess, isOneDriveConnected } from "@/lib/onedrivePicker";
import { Button, Field } from "@/components/ui";
import type { IncomingInvoice } from "@/lib/types";

// "Scan document" for incoming invoices (Session 15).
//
// The order of operations is the operator’s workflow, not an implementation detail:
// every supplier invoice goes into OneDrive the moment it arrives, so the link
// exists BEFORE the record does. Pick the document, then scan it — there is no
// upload-from-disk path, and nothing about the file is stored here. external_ref
// remains the one pointer to the document (Session 3b's decision, kept).
//
// The download runs in this browser with the user's own Microsoft token; the
// backend only ever receives bytes. See lib/onedriveGraph.ts for why.

export interface ScanLineItem {
  description: string;
  amount: string;
}

export interface ScanResult {
  fields: {
    counterparty_name: string | null;
    amount: string | null;
    currency: string | null;
    issue_date: string | null;
    /** The date reads both ways (12/1/2026) and nothing in the image settles
     *  it. Optional on the wire: an older backend does not send it. */
    issue_date_ambiguous?: boolean;
    due_date: string | null;
    deposit_amount: string | null;
    deposit_due_date: string | null;
    line_items: ScanLineItem[];
    counterparty_bank_name: string | null;
    counterparty_account_number: string | null;
    counterparty_branch_code: string | null;
    counterparty_swift_bic: string | null;
    counterparty_reference_to_use: string | null;
    counterparty_address: string | null;
    counterparty_vat_number: string | null;
    counterparty_registration_no: string | null;
    counterparty_email: string | null;
    counterparty_phone: string | null;
  };
  confidence: "high" | "medium" | "low";
  notes: string | null;
  warnings: string[];
  contact_match: {
    company_id: number | null;
    person_id: number | null;
    name: string;
    score: number;
  } | null;
  duplicate_of: {
    id: number;
    counterparty_name: string;
    amount: string;
    issue_date: string;
    status: string;
  } | null;
}

/** Never let a failure reach the user as a bare "it did not work".
 *
 *  Session 15 shipped with exactly that fallback and the operator’s first real scan
 *  hit it: the message named nothing, so the cause (a missing OneDrive consent)
 *  was invisible from the screen. Anything this cannot identify still shows the
 *  underlying text, ugly or not, because an ugly clue beats a tidy dead end. */
function describeUnexpected(e: unknown): string {
  // The backend phrases its own failures for a reader (unsupported type,
  // provider down, not an invoice) — those come through verbatim.
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  // Since FB10 the "not an invoice" case is an object {error_code, message} on
  // this route too; without this branch it would fall through to the bare
  // "server said 422". (isNotAnInvoice below is what unlocks the override.)
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const msg = (detail as { message?: string }).message;
    if (msg) return msg;
  }
  if (typeof detail === "string" && detail.trim()) return detail;

  const status = (e as { response?: { status?: number } })?.response?.status;
  if (status === 413) return "This document is too large to scan.";
  if (status) return `The scan failed (server said ${status}).`;

  const code = (e as { errorCode?: string })?.errorCode;
  const message = (e as Error)?.message;
  if (code) return `OneDrive sign-in problem (${code}). Reconnect OneDrive and try again.`;
  if (message) return `The document could not be scanned: ${message}`;
  return "The document could not be scanned.";
}

/** What the picker told us about the chosen item, kept across the consent
 *  redirect so the file does not have to be picked twice. */
interface PickedRef {
  driveId?: string;
  itemId?: string;
  name?: string;
}

const PICKED_KEY = "bf2.scan.pickedDocument";

function readPicked(): PickedRef | null {
  try {
    const raw = sessionStorage.getItem(PICKED_KEY);
    return raw ? (JSON.parse(raw) as PickedRef) : null;
  } catch {
    return null; // a corrupt entry costs one extra pick, not a broken page
  }
}

/** True when the failure is the scanner's "this is not an invoice" verdict —
 *  the one error a human can waive (FB10). Keyed on the machine-readable code,
 *  never the 422 or the message text. */
function isNotAnInvoice(e: unknown): boolean {
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return (
    !!detail &&
    typeof detail === "object" &&
    !Array.isArray(detail) &&
    (detail as { error_code?: string }).error_code === "not_an_invoice"
  );
}

const CONFIDENCE_NOTE: Record<ScanResult["confidence"], string> = {
  high: "Read cleanly. Check the total and the dates before saving.",
  medium: "Some fields were hard to read. Go through them before saving.",
  low: "This document was hard to read. Treat every field as a guess.",
};

export default function ScanFromOneDrive({
  value,
  onChange,
  onScanned,
  disabled = false,
  homeCurrency,
}: {
  value: string;
  onChange: (url: string) => void;
  onScanned: (result: ScanResult, documentKind: IncomingInvoice["document_kind"]) => void;
  disabled?: boolean;
  /** The billed company's currency (NI-2 b2) — what the invoice is recorded in. */
  homeCurrency: string;
}) {
  const toast = useToast();
  const [scanning, setScanning] = useState(false);
  const [result, setResult] = useState<ScanResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** Set when the last scan was rejected as "not an invoice" — unlocks the
   *  "Read as invoice anyway" override (FB10). */
  const [canOverride, setCanOverride] = useState(false);
  /** MSAL's error code when the quiet path failed, or null. */
  const [needsConsent, setNeedsConsent] = useState<string | null>(null);
  // Only set when the file was picked in THIS session. It addresses the item
  // directly; a link that was already saved is resolved via /shares instead.
  //
  // Restored from sessionStorage on mount, because approving OneDrive access is
  // a full-page redirect: without this, coming back means picking the same file
  // again (the operator 2026-07-28: "es überschreibt das vorher gepickte file,
  // zeitverlust"). sessionStorage rather than local: it belongs to this tab and
  // this errand, and it must not outlive either.
  const [picked, setPicked] = useState<PickedRef | null>(() => readPicked());

  function rememberPicked(next: PickedRef | null) {
    setPicked(next);
    if (next) sessionStorage.setItem(PICKED_KEY, JSON.stringify(next));
    else sessionStorage.removeItem(PICKED_KEY);
  }

  /* Ask for the file-reading token as soon as this card appears, rather than at
   * the moment of scanning. Microsoft cannot always grant it quietly (a hidden
   * iframe against the authority, which browsers block as a third-party cookie),
   * and when it cannot, the way out is a redirect that empties the page. Doing
   * it here means that redirect happens on a form nobody has filled in yet.
   *
   * It is also the honest answer to "does every user have to do this every
   * time?": no. It runs once per browser and stays quiet for as long as the
   * token lives; the box only appears when the answer is genuinely needed. */
  useEffect(() => {
    let cancelled = false;
    isOneDriveConnected().then((connected) => {
      if (!connected || cancelled) return;
      acquireGraphToken().catch((e) => {
        if (!cancelled && e instanceof OneDriveConsentRequiredError) {
          setNeedsConsent(e.errorCode || "no code");
        }
      });
    });
    return () => { cancelled = true; };
  }, []);

  async function scan(allowNonInvoice = false) {
    const url = value.trim();
    if (!url) return;
    setScanning(true);
    setError(null);
    setCanOverride(false);
    setNeedsConsent(null);
    setResult(null);
    try {
      const document = await fetchOneDriveDocument({
        url,
        name: picked?.name,
        driveId: picked?.driveId,
        itemId: picked?.itemId,
      });
      const form = new FormData();
      form.append("file", document.blob, document.name);
      form.append("source_url", url);
      // The human waiver (FB10): re-read a quotation/slip the classifier turned
      // away. Fills the form the same way a normal read does; the document then
      // saves through the ordinary create.
      if (allowNonInvoice) form.append("read_as", "invoice");
      const response = await api.post<ScanResult>("/incoming-invoices/scan", form);
      setResult(response.data);
      // A waived document is a quotation, and the label has to travel with the
      // fields: this path saves through the ordinary create route, not the draft
      // service, so nothing else would ever set it (FB10 Teil 2).
      onScanned(response.data, allowNonInvoice ? "quotation" : "invoice");
      toast(
        allowNonInvoice
          ? "Read as an invoice. Check every field before saving."
          : "Fields filled in from the document. Check them before saving.",
      );
    } catch (e) {
      if (e instanceof OneDriveNotConnectedError) {
        setError("Connect OneDrive first, then scan.");
      } else if (e instanceof OneDriveConsentRequiredError) {
        setNeedsConsent(e.errorCode || "no code");
      } else if (e instanceof OneDriveFetchError) {
        setError(e.message);
      } else {
        setError(describeUnexpected(e));
        setCanOverride(isNotAnInvoice(e));
      }
    } finally {
      setScanning(false);
    }
  }

  return (
    <div className="space-y-2">
      <Field
        label="Link to original document"
        hint="Pick the invoice from OneDrive, then scan it to fill in the fields. The document stays in OneDrive; only the link is saved."
      >
        <OneDriveLinkField
          value={value}
          onChange={(url) => {
            onChange(url);
            rememberPicked(null); // typed or pasted — no item ids to go with it
            setResult(null);
            setError(null);
            setCanOverride(false);
            setNeedsConsent(null);
          }}
          onPick={(file) => {
            rememberPicked({ driveId: file.driveId, itemId: file.itemId, name: file.name });
            setResult(null);
            setError(null);
            setCanOverride(false);
          }}
        />
      </Field>

      <div className="flex items-center gap-3">
        <Button size="sm" onClick={() => scan()} disabled={disabled || scanning || !value.trim()}>
          {scanning ? "Reading document…" : "Scan document"}
        </Button>
        {scanning && (
          <span className="text-xs text-gray-400">This takes a few seconds.</span>
        )}
      </div>

      {needsConsent && (
        <div className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 space-y-2">
          <p>
            Picking a file and reading its contents are two separate approvals from
            Microsoft, and this one could not be obtained quietly. Approving takes you to
            Microsoft and straight back, once.
          </p>
          <p className="text-xs">
            Once per browser, not once per invoice. The document you picked is remembered
            across the trip; anything typed into the other fields is not, so approve
            before filling them in. (Microsoft said: {needsConsent}.)
          </p>
          <Button
            size="sm"
            onClick={async () => {
              try {
                await grantOneDriveFileAccess();
              } catch (e) {
                setNeedsConsent(null);
                setError(describeUnexpected(e));
              }
            }}
          >
            Allow reading files
          </Button>
        </div>
      )}

      {error && (
        <div className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2 space-y-2">
          <p>{error}</p>
          {canOverride && (
            <Button size="sm" onClick={() => scan(true)} disabled={scanning}>
              Read as invoice anyway
            </Button>
          )}
        </div>
      )}

      {result && (
        <div className="space-y-1.5">
          <p className="text-xs text-emerald-700">{CONFIDENCE_NOTE[result.confidence]}</p>
          {result.notes && <p className="text-xs text-gray-500">{result.notes}</p>}
          {result.warnings.map((warning) => (
            <p key={warning} className="text-xs text-gray-500">{warning}</p>
          ))}
          {result.fields.currency && result.fields.currency.toUpperCase() !== homeCurrency && (
            <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              This document is priced in {result.fields.currency}, but incoming invoices are
              recorded in {homeCurrency}. The amount was filled in unconverted; convert it before saving.
            </p>
          )}
          {result.contact_match && (
            <p className="text-xs text-gray-500">
              Linked to the CRM contact “{result.contact_match.name}”. Clear it if that is the wrong one.
            </p>
          )}
          {result.duplicate_of && (
            <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
              This document is already linked to an incoming invoice from{" "}
              {result.duplicate_of.counterparty_name} ({result.duplicate_of.status}).{" "}
              <Link to={`/finance/incoming/${result.duplicate_of.id}`} className="underline">
                Open it
              </Link>{" "}
              instead of entering it twice.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
