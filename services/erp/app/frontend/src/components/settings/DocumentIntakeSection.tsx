import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import type {
  IntakeFile,
  IntakeFolder,
  IntakeScanResult,
  IntakeStatus,
  TenantBasic,
} from "@/lib/types";
import { formatDate } from "@/lib/invoiceFormat";
import {
  connectOneDrive,
  isOneDriveConnected,
  isOneDrivePickerConfigured,
  OneDriveNotConnectedError,
  pickOneDriveFile,
} from "@/lib/onedrivePicker";
import { resolveOneDriveFolderPath } from "@/lib/onedriveGraph";
import { useToast } from "@/components/Toast";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import {
  Badge,
  Button,
  Card,
  Eyebrow,
  Field,
  Input,
  Select,
} from "@/components/ui";

// Watched-folder intake (Session 25). Supplier invoices dropped into a OneDrive
// folder become draft incoming invoices at that folder's company.
//
// Rebuilt on 2026-07-30 after the operator’s first real attempt, which failed in two
// ways this screen was responsible for:
//
//   1. He typed the Windows Explorer path (`OneDrive\Project OpenBackoffice\…`).
//      That is the obvious thing to type and it addresses nothing rclone
//      understands, so the folder could never have worked. A free-text field
//      cannot be fixed by better placeholder text — the picker below removes
//      the class of error.
//   2. The screen then said "0 drafts created", which is what it also says when
//      a folder is genuinely empty. Nothing had ever been mirrored, so the
//      backend had not looked in an empty folder, it had looked nowhere. Every
//      folder now shows its mirror state, and that reads differently.
//
// The table went too: a OneDrive path is long, and a table column squeezed it
// into one character per line.

const STATUS_TONE: Record<string, "neutral" | "success" | "warning" | "danger"> = {
  baseline: "neutral",
  pending: "neutral",
  processed: "success",
  not_an_invoice: "warning",
  failed: "danger",
  unknown: "warning",
};

const STATUS_LABEL: Record<string, string> = {
  baseline: "Already there",
  pending: "Queued",
  processed: "Draft created",
  not_an_invoice: "Not an invoice",
  failed: "Failed",
  unknown: "Needs you",
};

/** In a folder for documents "processed" means filed: no draft comes of it. */
function statusLabel(file: IntakeFile, folders: IntakeFolder[]): string {
  const documents = folders.find((f) => f.id === file.folder_id)?.purpose === "documents";
  return documents && file.status === "processed" ? "Filed" : STATUS_LABEL[file.status] ?? file.status;
}

export default function DocumentIntakeSection({ tenants }: { tenants: TenantBasic[] }) {
  const toast = useToast();
  const { assistantName } = useInstanceBranding();
  const qc = useQueryClient();

  const { data: status, isLoading } = useQuery<IntakeStatus>({
    queryKey: ["document-intake-status"],
    queryFn: () => api.get("/document-intake/status").then((r) => r.data),
  });
  const { data: files = [] } = useQuery<IntakeFile[]>({
    queryKey: ["document-intake-files"],
    queryFn: () => api.get("/document-intake/files?limit=25").then((r) => r.data),
  });

  const pickerAvailable = isOneDrivePickerConfigured();
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    if (pickerAvailable) isOneDriveConnected().then(setConnected);
  }, [pickerAvailable]);

  const [adding, setAdding] = useState(false);
  const [tenantId, setTenantId] = useState("");
  const [remotePath, setRemotePath] = useState("");
  const [label, setLabel] = useState("");
  const [paidBy, setPaidBy] = useState("");
  const [purpose, setPurpose] = useState<IntakeFolder["purpose"]>("invoices");
  const [busy, setBusy] = useState(false);

  function refresh() {
    qc.invalidateQueries({ queryKey: ["document-intake-status"] });
    qc.invalidateQueries({ queryKey: ["document-intake-files"] });
    qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
  }

  function failed(e: unknown, fallback: string) {
    const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
    toast(detail || (e instanceof Error ? e.message : fallback), "error");
  }

  async function connect() {
    setBusy(true);
    try {
      await connectOneDrive();
      setConnected(true);
      toast("Connected to OneDrive — now pick the folder.");
    } catch (e) {
      if (e instanceof OneDriveNotConnectedError) return; // popup closed
      failed(e, "Could not connect to OneDrive.");
    } finally {
      setBusy(false);
    }
  }

  async function pickFolder() {
    setBusy(true);
    try {
      const picked = await pickOneDriveFile({ mode: "folders" });
      if (!picked) return; // cancelled
      // The picker hands back a link and ids; rclone addresses folders by their
      // path under the drive root, so Graph resolves it.
      const resolved = await resolveOneDriveFolderPath(picked);
      setRemotePath(`onedrive:${resolved.path}`);
      if (!label.trim()) setLabel(resolved.name);
    } catch (e) {
      if (e instanceof OneDriveNotConnectedError) {
        setConnected(false);
        toast("OneDrive session ended — connect again.", "error");
      } else {
        failed(e, "Could not read that folder from OneDrive.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function addFolder() {
    setBusy(true);
    try {
      await api.post("/document-intake/folders", {
        tenant_id: Number(tenantId || tenants[0]?.id),
        remote_path: remotePath.trim(),
        label: label.trim() || null,
        enabled: true,
        purpose,
        receipts_paid_by: purpose === "invoices" ? paidBy.trim() || null : null,
      });
      refresh();
      setAdding(false);
      setRemotePath("");
      setLabel("");
      setPaidBy("");
      setPurpose("invoices");
      toast("Folder added and switched on.");
    } catch (e) {
      failed(e, "The folder could not be added.");
    } finally {
      setBusy(false);
    }
  }

  async function toggle(folder: IntakeFolder) {
    setBusy(true);
    try {
      await api.put(`/document-intake/folders/${folder.id}`, {
        remote_path: folder.remote_path,
        label: folder.label,
        enabled: !folder.enabled,
        purpose: folder.purpose,
        receipts_paid_by: folder.receipts_paid_by,
      });
      refresh();
    } catch (e) {
      failed(e, "The folder could not be changed.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(folderId: number) {
    setBusy(true);
    try {
      await api.delete(`/document-intake/folders/${folderId}`);
      refresh();
      toast("Folder removed. The drafts it created stay.");
    } catch (e) {
      failed(e, "The folder could not be removed.");
    } finally {
      setBusy(false);
    }
  }

  async function scanNow() {
    setBusy(true);
    try {
      const { data: r } = await api.post<IntakeScanResult>("/document-intake/scan");
      refresh();
      toast(describeScan(r), r.not_mirrored > 0 || !r.mirror_refreshed ? "error" : "success");
    } catch (e) {
      failed(e, "The check could not be run.");
    } finally {
      setBusy(false);
    }
  }

  async function decide({ id, purpose: kind }: IntakeFolder, action: "import" | "ignore") {
    setBusy(true);
    try {
      const { data } = await api.post<IntakeScanResult>(
        `/document-intake/folders/${id}/initial-scan`,
        { action },
      );
      refresh();
      toast(
        action === "import"
          ? kind === "documents"
            ? `${data.filed} filed, ${data.unknown} left for you under Rentals > Payments.`
            : `${data.created} draft(s) created.`
          : `${data.baseline} document(s) recorded as already dealt with.`,
      );
    } catch (e) {
      failed(e, "That could not be applied.");
    } finally {
      setBusy(false);
    }
  }

  if (isLoading || !status) return null;

  const awaiting = status.folders.filter(
    (f) => f.enabled && !f.initial_scan_done && f.pending_count > 0 && f.last_error,
  );

  return (
    <section className="space-y-4">
      <Eyebrow>Watched folders</Eyebrow>
      <p className="text-sm text-gray-500">
        Files dropped into one of these OneDrive folders are picked up automatically. Supplier
        invoices become drafts that a person approves. Documents in an inbox move to their month in
        the accounting folder, and what the ERP does not recognise is listed under Rentals &gt; Payments.
      </p>

      {!status.configured && (
        <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
          This server has no mirror directory configured, so no folder can be watched yet.
        </p>
      )}

      {status.folders.length > 0 && (
        <ul className="space-y-3">
          {status.folders.map((f) => (
            <li key={f.id}>
              <FolderCard
                folder={f}
                tenantName={
                  tenants.find((t) => t.id === f.tenant_id)?.display_name ?? `#${f.tenant_id}`
                }
                busy={busy}
                onToggle={() => toggle(f)}
                onRemove={() => remove(f.id)}
              />
            </li>
          ))}
        </ul>
      )}

      {/* The one moment this feature asks a question. A to-pay queue holds a
          handful of documents; finding dozens on the first check means the path
          probably points at an archive, and importing it would be dozens of
          drafts nobody asked for. */}
      {awaiting.map((f) => (
        <div
          key={f.id}
          className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-3 space-y-3"
        >
          <p>
            <strong className="font-medium">
              {f.pending_count} documents are already in {f.label || f.remote_path}.
            </strong>{" "}
            {f.purpose === "documents"
              ? "That is more than an inbox usually holds, so nothing has been moved yet. File them, or record them as already dealt with and start from the next document that arrives."
              : "That is more than a to-pay folder usually holds, so nothing has been imported yet. Import them as drafts, or record them as already dealt with and start from the next document that arrives."}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="primary" disabled={busy} onClick={() => decide(f, "import")}>
              {f.purpose === "documents" ? "File" : "Import"} all {f.pending_count}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => decide(f, "ignore")}>
              They are already dealt with
            </Button>
          </div>
        </div>
      ))}

      {adding ? (
        <div className="space-y-4 border-t border-border pt-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Field label="Company *" htmlFor="intake-tenant" hint="Fixed after saving.">
              <Select
                id="intake-tenant"
                value={tenantId || String(tenants[0]?.id ?? "")}
                onChange={(e) => setTenantId(e.target.value)}
              >
                {tenants.map((t) => (
                  <option key={t.id} value={String(t.id)}>
                    {t.display_name}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Name" htmlFor="intake-label" hint="Optional, shown in this list.">
              <Input id="intake-label" value={label} onChange={(e) => setLabel(e.target.value)} />
            </Field>
          </div>

          <Field
            label="What lies in it"
            htmlFor="intake-purpose"
            hint={purpose === "documents"
              ? "A folder inside the accounting folder, for example _Inbox. Create it in OneDrive first."
              : "A folder with invoices that still have to be paid, or with receipts."}
          >
            <Select
              id="intake-purpose"
              value={purpose}
              onChange={(e) => setPurpose(e.target.value as IntakeFolder["purpose"])}
            >
              <option value="invoices">Supplier invoices and receipts</option>
              <option value="documents">Any documents for the books</option>
            </Select>
          </Field>

          <Field
            label="OneDrive folder *"
            htmlFor="intake-path"
            hint={`Pick it in OneDrive — the address the sync tool needs is not the path Windows shows you. A folder on the server itself (where ${assistantName} puts photographed receipts) is written box:name.`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <Input
                id="intake-path"
                fluid
                className="w-full sm:flex-1 sm:min-w-64"
                value={remotePath}
                onChange={(e) => setRemotePath(e.target.value)}
                placeholder="onedrive:Project OpenBackoffice/…"
              />
              {pickerAvailable &&
                (connected ? (
                  <Button size="sm" onClick={pickFolder} disabled={busy}>
                    {busy ? "Working…" : "Pick from OneDrive"}
                  </Button>
                ) : (
                  <Button size="sm" onClick={connect} disabled={busy}>
                    Connect OneDrive
                  </Button>
                ))}
            </div>
          </Field>

          {purpose === "invoices" && <Field
            label="Receipts already paid by"
            htmlFor="intake-paid-by"
            hint="Only for a folder of receipts, e.g. 'Company card'. A slip read without doubt is then recorded as paid and filed under Purchase Receipts / Slips. Leave empty for invoices still to pay."
          >
            <Input id="intake-paid-by" value={paidBy} onChange={(e) => setPaidBy(e.target.value)} />
          </Field>}

          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setAdding(false)} disabled={busy}>
              Cancel
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={addFolder}
              disabled={busy || !remotePath.trim()}
            >
              {busy ? "Saving…" : "Watch this folder"}
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => setAdding(true)} disabled={!status.configured}>
            Watch a folder
          </Button>
          {/* "Fetching…" rather than "Checking…": the button now waits for the
              host to pull from OneDrive first, which takes seconds rather than
              milliseconds, and the label should say what the wait is for. */}
          {status.folders.some((f) => f.enabled) && (
            <Button size="sm" variant="ghost" onClick={scanNow} disabled={busy}>
              {busy ? "Fetching from OneDrive…" : "Check now"}
            </Button>
          )}
          <span className="text-xs text-gray-400 self-center">
            Checked automatically every {status.poll_interval_minutes} minutes.
          </span>
        </div>
      )}

      {files.length > 0 && (
        <div className="space-y-2 border-t border-border pt-4">
          <Eyebrow>Recently seen</Eyebrow>
          <ul className="divide-y divide-border">
            {files.map((f) => (
              <li key={f.id} className="flex items-baseline justify-between gap-3 py-2">
                <span className="min-w-0">
                  <span className="text-sm text-gray-800 break-words">{f.file_name}</span>
                  {f.error && <span className="block text-xs text-gray-500">{f.error}</span>}
                </span>
                <span className="flex items-center gap-2 flex-shrink-0">
                  {f.incoming_invoice_id && (
                    <Link
                      to={`/finance/incoming/${f.incoming_invoice_id}`}
                      className="text-xs text-accent-500 hover:underline"
                    >
                      Open draft
                    </Link>
                  )}
                  <Badge tone={STATUS_TONE[f.status] ?? "neutral"}>
                    {statusLabel(f, status.folders)}
                  </Badge>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

/** One watched folder. A card rather than a table row: the OneDrive path is the
 *  longest thing on this screen and a column squeezed it to one character per
 *  line, which is what the operator’s screenshot showed. */
function FolderCard({
  folder,
  tenantName,
  busy,
  onToggle,
  onRemove,
}: {
  folder: IntakeFolder;
  tenantName: string;
  busy: boolean;
  onToggle: () => void;
  onRemove: () => void;
}) {
  const { assistantName } = useInstanceBranding();
  return (
    <Card className="p-4 space-y-2">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <span className="min-w-0">
          <span className="text-sm font-medium text-gray-900">{folder.label || tenantName}</span>
          {folder.label && <span className="text-xs text-gray-400"> · {tenantName}</span>}
        </span>
        <span className="flex items-center gap-1.5 flex-shrink-0">
          <Badge tone={folder.enabled ? "success" : "neutral"}>
            {folder.enabled ? "Watching" : "Off"}
          </Badge>
          <MirrorBadge folder={folder} />
        </span>
      </div>

      {/* break-words, not break-all: a path breaks at its separators, and
          break-all is what produced one character per line. */}
      <p className="text-xs text-gray-500 break-words font-mono">{folder.remote_path}</p>

      {folder.purpose === "documents" && (
        <p className="text-xs text-gray-500">
          Inbox for documents: recognised files move to their month.
        </p>
      )}

      {folder.receipts_paid_by && (
        <p className="text-xs text-gray-500">
          Receipts paid by {folder.receipts_paid_by}: recorded as paid and filed under Purchase
          Receipts / Slips when read without doubt.
        </p>
      )}

      <p className="text-xs text-gray-400">
        {folder.last_scan_at
          ? `Last check ${formatDate(folder.last_scan_at.slice(0, 10))}`
          : "Not checked yet"}
        {folder.mirror_state === "populated" &&
          ` · ${folder.pending_count} document${folder.pending_count === 1 ? "" : "s"} ${folder.on_box ? "on the server" : "in the mirror"}`}
      </p>

      {folder.on_box && (
        <p className="text-xs text-gray-500">
          Directory on the server: <span className="font-mono">intake/{folder.id}</span> ({assistantName}'s
          RECEIPT_DROP_DIR points here).
        </p>
      )}

      {folder.on_box && folder.mirror_state === "missing" && folder.enabled && (
        <p className="text-xs text-gray-500">
          Nothing has arrived yet. {assistantName} puts a receipt here after you confirm it in Telegram.
        </p>
      )}

      {!folder.on_box && folder.mirror_state === "missing" && folder.enabled && (
        <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1.5">
          Nothing has been mirrored here yet, so there is nothing to read. The sync job on the
          server copies this folder across; until it has run once, this stays empty however many
          invoices are in OneDrive.
        </p>
      )}

      {folder.last_error && folder.initial_scan_done && (
        <p className="text-xs text-red-700">{folder.last_error}</p>
      )}

      <div className="flex flex-wrap gap-2 pt-1">
        <Button size="sm" variant="ghost" disabled={busy} onClick={onToggle}>
          {folder.enabled ? "Switch off" : "Switch on"}
        </Button>
        <Button size="sm" variant="danger-ghost" disabled={busy} onClick={onRemove}>
          Remove
        </Button>
      </div>
    </Card>
  );
}

function MirrorBadge({ folder }: { folder: IntakeFolder }) {
  if (!folder.enabled) return null;
  // A box folder is never synced; an empty one is simply waiting.
  if (folder.on_box) return null;
  if (folder.mirror_state === "missing") {
    return (
      <Badge tone="warning" title="The sync job has never copied this folder to the server">
        Not synced yet
      </Badge>
    );
  }
  if (!folder.initial_scan_done) {
    return <Badge tone="info">First check pending</Badge>;
  }
  return null;
}

/** What a check actually did, in one sentence. The old version said
 *  "0 drafts created, 0 failed" for a folder that had never been mirrored,
 *  which reads as "your invoices were ignored" rather than "nothing is
 *  connected yet". */
function describeScan(r: IntakeScanResult): string {
  if (r.folders === 0) return "No folder is switched on.";
  if (r.not_mirrored > 0 && r.created === 0) {
    return `${r.not_mirrored} folder(s) have never been synced to the server, so there was nothing to read.`;
  }
  if (r.awaiting_confirmation > 0) {
    return `${r.awaiting_confirmation} documents are waiting for your decision below.`;
  }
  if (r.created === 0 && r.failed === 0 && r.filed === 0 && r.unknown === 0) {
    // FB1 — the two sentences the operator could not tell apart, twice. "Nothing new"
    // after a real fetch is an answer; "nothing new" when nobody looked at
    // OneDrive is a shrug wearing an answer's clothes.
    return r.mirror_refreshed
      ? "Fetched from OneDrive — nothing new."
      : "Read what is on the server — nothing new. OneDrive was not reached, so anything added in the last few minutes may not be here yet.";
  }
  const parts: string[] = [];
  if (r.created || (!r.filed && !r.unknown)) parts.push(`${r.created} draft(s) created`);
  if (r.filed) parts.push(`${r.filed} filed`);
  if (r.unknown) parts.push(`${r.unknown} left for you under Rentals > Payments`);
  if (r.failed) parts.push(`${r.failed} failed`);
  if (r.not_an_invoice) parts.push(`${r.not_an_invoice} not an invoice`);
  return `${parts.join(", ")}.`;
}
