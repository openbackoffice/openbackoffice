import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee, PowcPrefill, ProofOfWorkCertificate } from "@/lib/types";
import { RATING_SCALE, RATING_LABELS } from "@/lib/types";
import Icon from "@/components/Icon";
import { Badge, Button, EmptyState, Field, Input, Select, Textarea } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { fetchBlob, formatDate } from "@/lib/staffFormat";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import OneDriveLinkField from "@/components/OneDriveLinkField";

// Exit documents (Session 4e). Two legally distinct papers:
//  - Certificate of Service: mandatory (BCEA s42), facts only, real employer's look.
//    The reason for leaving is printed ONLY when explicitly asked for — s42(1)(g).
//  - Proof of Work Certificate: voluntary reference, issued at exit or any time on
//    request. Each issuing is a frozen snapshot. Always tenant B's look, real employer
//    named. See docs/ROADMAP-STAFF-PHASE2.md -> 4e.

export default function ExitDocumentsSection({ employee }: { employee: Employee }) {
  const qc = useQueryClient();
  const toast = useToast();

  const powcKey = ["employee-powc", employee.id];
  const { data: certs = [] } = useQuery<ProofOfWorkCertificate[]>({
    queryKey: powcKey,
    queryFn: () => api.get(`/staff/employees/${employee.id}/powc`).then((r) => r.data),
  });

  // Certificate of Service controls.
  const [includeReason, setIncludeReason] = useState(false);
  const [reason, setReason] = useState("");
  const [endDate, setEndDate] = useState("");

  // Shared by the view link and the print button. Pulled out of the handler in
  // DRUCK-1: the "include reason" choice is part of the DOCUMENT (s42(1)(g)), so
  // a print path that rebuilt the URL on its own could silently print a
  // different certificate from the one the screen offers to open.
  function certificateQuery(): string {
    const params = new URLSearchParams();
    if (endDate) params.set("end_date", endDate);
    if (includeReason && reason.trim()) params.set("termination_reason", reason.trim());
    const q = params.toString();
    return q ? `?${q}` : "";
  }

  async function openCertificateOfService() {
    try {
      await fetchBlob(
        `/staff/employees/${employee.id}/certificate-of-service/pdf${certificateQuery()}`,
        { open: true },
      );
    } catch {
      toast("Could not open the certificate of service.", "error");
    }
  }

  // POWC issuing dialog.
  const [issuing, setIssuing] = useState(false);

  async function openPowcPdf(cert: ProofOfWorkCertificate) {
    try {
      await fetchBlob(`/staff/employees/${employee.id}/powc/${cert.id}/pdf`, { open: true });
    } catch {
      toast("Could not open the certificate.", "error");
    }
  }

  return (
    <div className="space-y-4">
      <SectionHeading title="Exit documents" />

      {/* Certificate of Service — mandatory */}
      <div className="border border-border rounded-lg p-3 space-y-3 bg-card">
        <p className="text-sm font-medium text-gray-800">Certificate of Service</p>
        <p className="text-xs text-gray-400">
          Mandatory at exit (BCEA s42). Facts only. The reason for leaving is printed only if
          the employee asks for it.
        </p>
        <div className="grid grid-cols-2 gap-3">
          <Field label={employee.employment_end_date
            ? `Employed until (defaults to ${formatDate(employee.employment_end_date)})`
            : "Employed until (defaults to today)"}>
            <Input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
          </Field>
        </div>
        <label className="flex items-center gap-2 text-xs text-gray-600">
          <input type="checkbox" checked={includeReason} onChange={(e) => setIncludeReason(e.target.checked)} />
          Include reason for leaving (only at the employee's request)
        </label>
        {includeReason && (
          <Input type="text" placeholder="Reason for leaving" value={reason} onChange={(e) => setReason(e.target.value)} />
        )}
        <div className="flex items-center gap-1 flex-wrap">
          <button onClick={openCertificateOfService} className="text-xs text-accent-500 hover:underline">
            Certificate of Service (PDF) <Icon name="external" inline />
          </button>
          {/* Same query string as the link above — the "include reason" choice is
              part of the document, so printing must not quietly drop it. */}
          <PrintPdfButton
            url={`/staff/employees/${employee.id}/certificate-of-service/pdf${certificateQuery()}`}
            label=""
            title="Print the certificate of service"
          />
        </div>
      </div>

      {/* Proof of Work Certificate — voluntary */}
      <div className="border border-border rounded-lg p-3 space-y-2 bg-card">
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium text-gray-800">Proof of Work Certificate</p>
          {!issuing && (
            <Button type="button" variant="ghost" size="sm" icon="plus" onClick={() => setIssuing(true)}>
              Issue certificate
            </Button>
          )}
        </div>
        <p className="text-xs text-gray-400">
          Voluntary reference, issued at exit or on request. Each one is a fixed snapshot of
          the ratings and skills at the time.
        </p>

        {issuing && (
          <PowcIssueForm
            employee={employee}
            onDone={() => { setIssuing(false); qc.invalidateQueries({ queryKey: powcKey }); }}
            onCancel={() => setIssuing(false)}
          />
        )}

        {certs.length === 0 && !issuing && (
          <EmptyState compact title="No certificates issued yet." />
        )}
        {certs.map((c) => (
          <div key={c.id} className="border border-gray-100 rounded-lg px-3 py-2 text-xs bg-gray-50/60">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-gray-700 font-medium">Issued {formatDate(c.issued_at)}</span>
              <Badge tone="neutral">
                rating {c.rating_source === "review" ? "from review" : "entered by hand"}
              </Badge>
              <span className="text-gray-500">
                {formatDate(c.period_from)} → {formatDate(c.period_to)}
              </span>
              <button onClick={() => openPowcPdf(c)} className="ml-auto text-accent-500 hover:underline">
                PDF <Icon name="external" inline />
              </button>
              <PrintPdfButton
                url={`/staff/employees/${employee.id}/powc/${c.id}/pdf`}
                label=""
                title="Print the proof of work certificate"
              />
            </div>
            <PowcDocumentLink employee={employee} cert={c} />
          </div>
        ))}
      </div>
    </div>
  );
}

function PowcIssueForm({ employee, onDone, onCancel }: {
  employee: Employee;
  onDone: () => void;
  onCancel: () => void;
}) {
  const { data: prefill, isLoading } = useQuery<PowcPrefill>({
    queryKey: ["powc-prefill", employee.id],
    queryFn: () => api.get(`/staff/employees/${employee.id}/powc/prefill`).then((r) => r.data),
  });

  if (isLoading || !prefill) {
    return <p className="text-xs text-gray-400">Loading…</p>;
  }
  return <PowcIssueFields employee={employee} prefill={prefill} onDone={onDone} onCancel={onCancel} />;
}

function PowcIssueFields({ employee, prefill, onDone, onCancel }: {
  employee: Employee;
  prefill: PowcPrefill;
  onDone: () => void;
  onCancel: () => void;
}) {
  const toast = useToast();
  const [periodFrom, setPeriodFrom] = useState(prefill.period_from ?? "");
  const [periodTo, setPeriodTo] = useState(prefill.period_to);
  const [punctuality, setPunctuality] = useState(prefill.punctuality ?? "");
  const [reliability, setReliability] = useState(prefill.reliability ?? "");
  const [highlights, setHighlights] = useState("");
  const [documentUrl, setDocumentUrl] = useState("");
  const [saving, setSaving] = useState(false);

  const fromReview = prefill.source_review_id !== null;

  async function issue() {
    setSaving(true);
    try {
      await api.post(`/staff/employees/${employee.id}/powc`, {
        period_from: periodFrom,
        period_to: periodTo,
        punctuality: punctuality || null,
        reliability: reliability || null,
        // Provenance for the audit trail — only claim "from review" if the values were
        // not changed away from what the review had (D11: we store what was printed).
        source_review_id:
          fromReview && punctuality === (prefill.punctuality ?? "") && reliability === (prefill.reliability ?? "")
            ? prefill.source_review_id
            : null,
        highlights: highlights || null,
        employee_requested: true,
        document_url: documentUrl || null,
      });
      toast("Certificate issued.");
      onDone();
    } catch (e: any) {
      toast(e?.response?.data?.detail ?? "Could not issue the certificate.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="border border-accent-200 rounded-lg p-3 space-y-3 bg-accent-50/40">
      <p className="text-xs text-gray-500">
        {fromReview
          ? `Ratings prefilled from the ${prefill.source_review_year} review; adjust if needed.`
          : "No completed review on file; enter the ratings by hand."}
      </p>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Period from">
          <Input type="date" value={periodFrom} onChange={(e) => setPeriodFrom(e.target.value)} />
        </Field>
        <Field label="Period to">
          <Input type="date" value={periodTo} onChange={(e) => setPeriodTo(e.target.value)} />
        </Field>
        <Field label="Punctuality">
          <Select value={punctuality} onChange={(e) => setPunctuality(e.target.value)}>
            <option value="">(not set)</option>
            {RATING_SCALE.map((r) => <option key={r} value={r}>{RATING_LABELS[r]}</option>)}
          </Select>
        </Field>
        <Field label="Reliability">
          <Select value={reliability} onChange={(e) => setReliability(e.target.value)}>
            <option value="">(not set)</option>
            {RATING_SCALE.map((r) => <option key={r} value={r}>{RATING_LABELS[r]}</option>)}
          </Select>
        </Field>
      </div>

      {prefill.skills.length > 0 ? (
        <div>
          <p className="text-xs text-gray-500">Skills printed on the certificate (from the record):</p>
          <p className="text-xs text-gray-700">{prefill.skills.map((s) => s.skill).join(", ")}</p>
        </div>
      ) : (
        <p className="text-xs text-amber-700">
          No skills recorded; the certificate is much more useful with them. Add them under
          Master data first if you can.
        </p>
      )}

      <Field label="Particularly worth mentioning">
        <Textarea rows={2} value={highlights} onChange={(e) => setHighlights(e.target.value)} />
      </Field>
      <Field label="Signed copy link (optional, OneDrive)">
        <OneDriveLinkField value={documentUrl} onChange={setDocumentUrl} />
      </Field>

      <div className="flex justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onCancel}>Cancel</Button>
        <Button variant="primary" size="sm" onClick={issue} disabled={saving || !periodFrom || !periodTo}>
          {saving ? "Issuing…" : "Issue certificate"}
        </Button>
      </div>
    </div>
  );
}

function PowcDocumentLink({ employee, cert }: { employee: Employee; cert: ProofOfWorkCertificate }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [url, setUrl] = useState(cert.document_url ?? "");

  async function save() {
    try {
      await api.put(`/staff/employees/${employee.id}/powc/${cert.id}`, { document_url: url || null });
      qc.invalidateQueries({ queryKey: ["employee-powc", employee.id] });
      setEditing(false);
      toast("Link saved.");
    } catch {
      toast("Could not save the link.", "error");
    }
  }

  if (editing) {
    return (
      <div className="flex gap-2 mt-1 items-center">
        <OneDriveLinkField className="flex-1" placeholder="OneDrive link to the signed copy"
                           value={url} onChange={setUrl} />
        <button onClick={save} className="text-xs text-accent-500 hover:underline">Save</button>
        <button onClick={() => setEditing(false)} className="text-xs text-gray-400">Cancel</button>
      </div>
    );
  }
  return (
    <p className="text-gray-400 mt-1">
      {cert.document_url ? (
        <>
          <a href={cert.document_url} target="_blank" rel="noreferrer" className="text-accent-500 hover:underline">Signed copy <Icon name="external" inline /></a>
          {" · "}
          <button onClick={() => setEditing(true)} className="text-accent-500 hover:underline">edit link</button>
        </>
      ) : (
        <Button type="button" variant="ghost" size="sm" icon="plus" onClick={() => setEditing(true)}>Link signed copy</Button>
      )}
    </p>
  );
}
