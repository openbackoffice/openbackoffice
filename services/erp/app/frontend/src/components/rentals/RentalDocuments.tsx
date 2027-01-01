import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { saveBlob } from "@/lib/blobFile";
import type { RentalDocument } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import TenantBadge from "@/components/TenantBadge";
import {
  Badge, Button, Card, CardBody, EmptyState, Field, FilePicker, Input, Segmented, SkeletonList,
  TEXT_ACTION,
  cx,
} from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";

/** RENT-FIN-2 (2026-12-03): the documents behind the rentals' money. One row
 *  per expected document, with where to get it and where it goes; a fetched
 *  file is uploaded here, named by convention and filed. What arrives by mail
 *  the ERP files on its own. */

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

function StatusBadge({ doc }: { doc: RentalDocument }) {
  if (doc.status === "filed") {
    if (doc.filing_status === "failed") return <Badge tone="danger">Filing failed</Badge>;
    if (doc.filing_status === "queued") return <Badge tone="info">Filing…</Badge>;
    return <Badge tone="success">Filed</Badge>;
  }
  if (doc.status === "done") return <Badge tone="neutral">Done</Badge>;
  return doc.overdue ? <Badge tone="danger">Overdue</Badge> : <Badge tone="warning">Open</Badge>;
}

function DocumentRow({ doc, onChange }: { doc: RentalDocument; onChange: () => void }) {
  const toast = useToast();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);

  async function upload() {
    if (!file) return;
    setBusy(true);
    try {
      const form = new FormData();
      form.append("file", file);
      await api.post(`/rental-documents/${doc.id}/upload`, form);
      toast("Filed.");
      setFile(null);
      onChange();
    } catch (err) {
      toast(errorText(err, "Could not file the document."), "error");
    } finally {
      setBusy(false);
    }
  }

  async function patch(action: "done" | "reopen", ok: string) {
    try {
      await api.patch(`/rental-documents/${doc.id}`, { action });
      toast(ok);
      onChange();
    } catch (err) {
      toast(errorText(err, "Could not update."), "error");
    }
  }

  const open = doc.status === "open";
  return (
    <li className="py-3 space-y-1.5">
      <div className="flex items-center gap-2 flex-wrap">
        <StatusBadge doc={doc} />
        <TenantBadge tenantId={doc.tenant_id} short />
        <span className="text-sm font-medium text-gray-900">{doc.title}</span>
        {doc.doc_ref && <span className="text-xs text-gray-500">No. {doc.doc_ref}</span>}
      </div>
      <p className="text-xs text-gray-500">
        {open ? <>Due {formatDate(doc.due_on)}{doc.owner_name && <> · {doc.owner_name}</>}</>
          : <>Closed {doc.closed_at ? formatDate(doc.closed_at.slice(0, 10)) : ""}{doc.note && <> · {doc.note}</>}</>}
      </p>
      {doc.bookings.length > 0 && (
        <p className="text-sm text-gray-700 flex flex-wrap gap-x-3 max-md:gap-y-2">
          {doc.bookings.map((b) => (
            <Link key={b.id} to={`/rentals/bookings/${b.id}#payments`} className={cx(TEXT_ACTION, "!text-sm")}>
              {b.label} <Icon name="external" inline />
            </Link>
          ))}
        </p>
      )}
      {open && <p className="text-sm text-gray-700"><span className="text-gray-500">Where to get it:</span> {doc.where}</p>}
      <p className="text-sm text-gray-700">
        <span className="text-gray-500">{open ? "Goes to:" : "Filed to:"}</span>{" "}
        {doc.filing_target ?? doc.folder}
      </p>
      {doc.filing_error && <p className="text-sm text-red-700">{doc.filing_error}</p>}
      {doc.checklist.length > 0 && (
        <div className="text-sm text-gray-700">
          <span className="text-gray-500">Should be on it:</span>
          <ul className="mt-1 space-y-0.5">
            {doc.checklist.map((line, n) => <li key={n}>{line}</li>)}
          </ul>
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap pt-1">
        {open ? (
          <>
            <FilePicker file={file} onChange={setFile} disabled={busy} />
            <Button size="sm" onClick={upload} disabled={!file || busy}>
              {busy ? "Filing…" : "Upload and file"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => patch("done", "Marked as done.")}>
              Done without a file
            </Button>
          </>
        ) : (
          <Button size="sm" variant="ghost" onClick={() => patch("reopen", "Reopened.")}>Reopen</Button>
        )}
        {doc.mail_id && (
          <Link className={cx(TEXT_ACTION, "!text-sm")} to={`/mail?mail=${doc.mail_id}`}>Mail <Icon name="external" inline /></Link>
        )}
      </div>
    </li>
  );
}

export function RentalDocumentsCard() {
  const qc = useQueryClient();
  const [showClosed, setShowClosed] = useState(false);
  const { data } = useQuery<RentalDocument[]>({
    queryKey: ["rental-documents", showClosed],
    queryFn: () => api.get("/rental-documents", { params: { include_closed: showClosed } }).then((r) => r.data),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["rental-documents"] });

  return (
    <Card>
      <CardBody className="space-y-2">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div>
            <h2 className="text-sm font-semibold text-gray-900">Documents for the books</h2>
            <p className="text-xs text-gray-500 mt-1">
              One line per document the accountants need: payout statements, commission and channel invoices,
              the bank statement. Invoices that come by mail are filed automatically.
            </p>
          </div>
          <Button size="sm" variant="ghost" onClick={() => setShowClosed((v) => !v)}>
            {showClosed ? "Hide closed" : "Show closed"}
          </Button>
        </div>
        {!data ? (
          <SkeletonList rows={3} />
        ) : data.length === 0 ? (
          <EmptyState compact title="Nothing to fetch" hint="Every expected document is filed." />
        ) : (
          <ul className="divide-y divide-border">
            {data.map((d) => <DocumentRow key={d.id} doc={d} onChange={refresh} />)}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

function isoDay(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Last month by default: the export is mostly for a month the accountants close. */
function lastMonth(): { from: string; to: string } {
  const now = new Date();
  return {
    from: isoDay(new Date(now.getFullYear(), now.getMonth() - 1, 1)),
    to: isoDay(new Date(now.getFullYear(), now.getMonth(), 0)),
  };
}

export function RentalExportCard() {
  const toast = useToast();
  const [kind, setKind] = useState<"payments" | "bookings">("payments");
  const [range, setRange] = useState(lastMonth);
  const [busy, setBusy] = useState<"xlsx" | "csv" | null>(null);

  async function download(format: "xlsx" | "csv") {
    setBusy(format);
    try {
      const r = await api.get<Blob>("/rental-payments/export", {
        params: { kind, date_from: range.from, date_to: range.to, format },
        responseType: "blob",
      });
      saveBlob(r.data, `rental-${kind}_${range.from}_${range.to}.${format}`);
    } catch (err) {
      toast(errorText(err, "Could not export."), "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card>
      <CardBody className="space-y-3">
        <div>
          <h2 className="text-sm font-semibold text-gray-900">Export</h2>
          <p className="text-xs text-gray-500 mt-1">
            Payments: every payout, card payment and transfer dated in the range, one row per stay it covers.
            Bookings: every stay arriving in the range, with value, paid, open and status.
            Excel to read, with totals at the bottom; CSV for an import.
          </p>
        </div>
        <Segmented
          value={kind}
          onChange={setKind}
          ariaLabel="What to export"
          options={[{ value: "payments", label: "Payments" }, { value: "bookings", label: "Bookings" }]}
        />
        <div className="grid grid-cols-2 gap-3 max-w-md">
          <Field label="From" htmlFor="rental-export-from">
            <Input id="rental-export-from" type="date" value={range.from}
              onChange={(e) => setRange((r) => ({ ...r, from: e.target.value }))} />
          </Field>
          <Field label="To" htmlFor="rental-export-to">
            <Input id="rental-export-to" type="date" value={range.to}
              onChange={(e) => setRange((r) => ({ ...r, to: e.target.value }))} />
          </Field>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => download("xlsx")} disabled={busy !== null || !range.from || !range.to}>
            {busy === "xlsx" ? "Exporting…" : "Download Excel"}
          </Button>
          <Button variant="ghost" onClick={() => download("csv")}
            disabled={busy !== null || !range.from || !range.to}>
            {busy === "csv" ? "Exporting…" : "Download CSV"}
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}
