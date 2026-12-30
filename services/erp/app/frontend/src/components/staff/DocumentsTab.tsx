import { formatDate } from "@/lib/datetime";
import Icon, { type IconName } from "@/components/Icon";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { EmployeeDocument, LeaveRequest } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Button, EmptyState, Eyebrow, Input, Select } from "@/components/ui";
import { DOC_TYPES, DOC_TYPE_LABELS, fetchBlob, formatBytes, formatDateTime } from "@/lib/staffFormat";
import { useSelectableUsers } from "@/lib/useSelectableUsers";
import OneDriveLinkField, { OneDriveDocumentOpener } from "@/components/OneDriveLinkField";

// LINK-ONLY since 23-D. One way into the personnel file: point at a file in the
// shared OneDrive workspace. No HR PII is duplicated onto this server.
//
// 4e planned this, 23-C explicitly refused to do it — link-only means a document
// can only be filed by someone with a working Microsoft login, and that is
// exactly the person whose login state has never been verified. That objection
// is still true and the operator overruled it with a reason that outranks it:
// "ich will onedrive als single source of documents haben" (2026-08-02). A
// second place where documents can live is the thing he is buying his way out
// of, and the cost of the detour is his to pay.
//
// The endpoint `POST .../documents` still exists and still accepts uploads. That
// is deliberate: the existing uploaded files have to keep downloading, and the
// backend contract is not what changed. What is gone is the way to make new ones.

function typeIcon(d: EmployeeDocument): IconName {
  if (d.external_url) return "link";
  if (d.mime_type === "application/pdf") return "file";
  if (d.mime_type?.startsWith("image/")) return "image";
  return "paperclip";
}

export default function DocumentsTab({ employeeId }: { employeeId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const users = useSelectableUsers();
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  // Link form state (own doc-type/description — linking and uploading are separate
  // gestures; sharing one state would clear the other mid-edit).
  const [linkUrl, setLinkUrl] = useState("");
  const [linkName, setLinkName] = useState("");
  const [linkDocType, setLinkDocType] = useState("other");
  const [linkDescription, setLinkDescription] = useState("");
  const [linking, setLinking] = useState(false);
  //: Which leave request a "Leave request" document belongs to (2026-08-19).
  //: The other half of the same feature as the button on the request itself —
  //: both write one row, so a signed sheet filed from here shows up over there
  //: and the other way round.
  const [linkLeaveRequestId, setLinkLeaveRequestId] = useState("");

  const docsKey = ["employee-documents", employeeId];
  const { data: docs = [], isLoading } = useQuery<EmployeeDocument[]>({
    queryKey: docsKey,
    queryFn: () => api.get(`/staff/employees/${employeeId}/documents`).then((r) => r.data),
  });

  // Only fetched once the type says it is a leave sheet — the other nine document
  // types have no business asking the leave module anything. Same query key as
  // the Leave tab, so switching tabs costs no second request.
  const isLeaveSheet = linkDocType === "leave_request";
  const { data: leaveRequests = [] } = useQuery<LeaveRequest[]>({
    queryKey: ["leave-requests", employeeId],
    queryFn: () =>
      api.get("/leave/requests", { params: { employee_id: employeeId } }).then((r) => r.data),
    enabled: isLeaveSheet,
  });
  const attachable = leaveRequests.filter((r) => r.status !== "draft");

  function userName(id: number | null): string {
    return users.find((u) => u.id === id)?.name ?? "—";
  }

  async function addLink() {
    setLinking(true);
    try {
      await api.post(`/staff/employees/${employeeId}/documents/link`, {
        doc_type: linkDocType,
        external_url: linkUrl,
        // Fall back to the URL's last path segment when nothing better is known.
        filename: linkName.trim() || linkUrl.split("/").pop() || "document",
        description: linkDescription || null,
        // Only ever sent for a leave sheet: the field is hidden for every other
        // type, and a stale id from an earlier selection must not ride along.
        leave_request_id: isLeaveSheet && linkLeaveRequestId ? Number(linkLeaveRequestId) : null,
      });
      qc.invalidateQueries({ queryKey: docsKey });
      setLinkUrl(""); setLinkName(""); setLinkDescription(""); setLinkLeaveRequestId("");
      toast("Document linked.");
    } catch (e: any) {
      toast(e?.response?.data?.detail ?? "Could not link the document.", "error");
    } finally {
      setLinking(false);
    }
  }

  async function download(doc: EmployeeDocument, open: boolean) {
    try {
      await fetchBlob(`/staff/documents/${doc.id}/download`, { filename: doc.filename, open });
    } catch {
      toast("Could not download this document.", "error");
    }
  }

  async function remove(doc: EmployeeDocument) {
    try {
      await api.delete(`/staff/documents/${doc.id}`);
      qc.invalidateQueries({ queryKey: docsKey });
      toast("Document deleted.");
    } catch {
      toast("Could not delete this document.", "error");
    } finally {
      setConfirmDeleteId(null);
    }
  }

  return (
    <div className="space-y-4">
      {/* Link from OneDrive — the preferred way (4e: one truth, files live in the
          shared workspace, the ERP keeps the pointer) */}
      <div className="border border-accent-200 rounded-lg p-4 space-y-3 bg-accent-50/40">
        <Eyebrow>Link document from OneDrive</Eyebrow>
        <div className="flex flex-wrap items-center gap-3">
          <Select dense value={linkDocType} onChange={(e) => setLinkDocType(e.target.value)}>
            {DOC_TYPES.map((t) => <option key={t} value={t}>{DOC_TYPE_LABELS[t]}</option>)}
          </Select>
          <OneDriveLinkField
            className="w-full sm:flex-1 sm:min-w-64"
            value={linkUrl}
            onChange={setLinkUrl}
            onPick={(f) => { if (!linkName.trim()) setLinkName(f.name); }}
          />
        </div>
        {isLeaveSheet && (
          <div className="flex flex-wrap items-center gap-3">
            <Select
              dense
              aria-label="Belongs to leave request"
              value={linkLeaveRequestId}
              onChange={(e) => setLinkLeaveRequestId(e.target.value)}
            >
              <option value="">Not tied to a specific request</option>
              {attachable.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.leave_type_name} · {formatDate(r.start_date)}
                  {r.start_date !== r.end_date ? ` to ${formatDate(r.end_date)}` : ""} · {r.status}
                </option>
              ))}
            </Select>
            <p className="text-xs text-gray-500">
              Picking one shows this document on that request too — it stays a single
              entry, not a copy.
            </p>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Input
            dense
            fluid
            type="text"
            placeholder="Display name (from the picked file)"
            value={linkName}
            onChange={(e) => setLinkName(e.target.value)}
            className="min-w-52"
          />
          <Input
            dense
            fluid
            type="text"
            placeholder="Description (optional)"
            value={linkDescription}
            onChange={(e) => setLinkDescription(e.target.value)}
            className="flex-1 min-w-40"
          />
          <Button variant="primary" size="sm" onClick={addLink} disabled={linking || !linkUrl.trim()}>
            {linking ? "Saving…" : "Add link"}
          </Button>
        </div>
        <p className="text-xs text-gray-400">
          The file stays in the shared OneDrive workspace — the ERP only stores the link.
        </p>
      </div>

      {/* Upload retired in 23-D — the operator: "ich will onedrive als single source of
          documents haben". The endpoint stays: existing uploads must keep
          downloading, and one of them (a proof of payment) is real. What is gone
          is the way to make new ones.

          The detour is his and stated: generate the document, save it into
          OneDrive by hand, then link it here. The shortcut that would remove the
          detour — writing a generated PDF straight into a chosen OneDrive folder
          — is buildable and is NOT built here: the browser holds a delegated
          Graph token (D75), so it can PUT bytes, but that needs the
          `Files.ReadWrite` scope, a fresh consent, and a stored folder per
          document type and company. That is a feature, and a release block is
          the wrong place for one. Written up in SESSION-OUTCOMES → 23-D. */}

      {/* List */}
      {isLoading ? (
        <div className="py-8 text-center text-sm text-gray-400">Loading…</div>
      ) : docs.length === 0 ? (
        <EmptyState
          compact
          title="No documents yet."
          hint="Place the file in the shared OneDrive workspace, then link it above."
        />
      ) : (
        <ul className="divide-y divide-border border border-border rounded-lg bg-card">
          {docs.map((d) => (
            // `flex-wrap` because the actions on the right are `flex-shrink-0`
            // and the name column is `min-w-0 flex-1`: on a 271px row the
            // actions took 181 and the column collapsed to ZERO, so the file
            // name and "Leave request · 59 KB · added 16 Jul" rendered at no
            // width at all. Nothing overflowed and the audit called the page
            // clean — an element squeezed to nothing is invisible, not
            // overflowing, which is a gap no amount of overflow checking sees.
            <li key={d.id} className="flex items-center gap-3 px-4 py-3 flex-wrap">
              <Icon name={typeIcon(d)} className="h-5 w-5 text-gray-500" />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-gray-900 truncate">{d.filename}</p>
                <p className="text-xs text-gray-400">
                  {DOC_TYPE_LABELS[d.doc_type] ?? d.doc_type}
                  {d.size_bytes !== null && <> · {formatBytes(d.size_bytes)}</>}
                  {d.external_url && <> · OneDrive link</>}
                  {" · "}added {formatDateTime(d.uploaded_at)} by {userName(d.uploaded_by_user_id)}
                  {d.description && <> · {d.description}</>}
                </p>
              </div>
              <div className="flex items-center gap-3 flex-shrink-0">
                {d.external_url ? (
                  // 23-C: this used to be a plain link to the OneDrive website,
                  // which is the slow path Session 4e wanted rid of. It now
                  // fetches the document itself through Graph and hands it to
                  // the browser — the same route the invoice scanner has used
                  // since Session 15, so an uploaded and a linked document
                  // finally open the same way.
                  <OneDriveDocumentOpener url={d.external_url} />
                ) : (
                  <>
                    {(d.mime_type === "application/pdf" || d.mime_type?.startsWith("image/")) && (
                      <button onClick={() => download(d, true)} className="text-xs text-gray-500 hover:text-accent-500">
                        View
                      </button>
                    )}
                    <button onClick={() => download(d, false)} className="text-xs text-accent-500 hover:underline">
                      Download
                    </button>
                  </>
                )}
                {confirmDeleteId === d.id ? (
                  <span className="text-xs">
                    <button onClick={() => remove(d)} className="text-red-600 font-medium hover:underline">Confirm delete</button>
                    <button onClick={() => setConfirmDeleteId(null)} className="ml-2 text-gray-400 hover:text-gray-600">Cancel</button>
                  </span>
                ) : (
                  <button onClick={() => setConfirmDeleteId(d.id)} className="text-xs text-gray-400 hover:text-red-500">
                    Delete
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
