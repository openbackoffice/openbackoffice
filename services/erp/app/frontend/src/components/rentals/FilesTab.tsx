import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PropertyFile, PropertyLink } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import { Button, EmptyState, Eyebrow, FilePicker, Input } from "@/components/ui";
import { fetchBlob, formatBytes, formatDate } from "@/lib/staffFormat";

// Plan PDFs only — the photo upload was removed in the test round 2026-07-23
// (#32, the operator: "photos kann weg, wir verlinken den onedrive ordner mit den
// fotos"): photo archives live in linked OneDrive folders below. Same storage
// discipline as employee documents: the download endpoint needs the Bearer
// token, so no plain <a href> — blobs are fetched through the api client.

/** Named OneDrive links per property (folders via the picker, paste fallback) —
 *  uploads below stay ERP-local, this section links the OneDrive world
 *  alongside (finetuning round 2026-07-21). */
function OneDriveLinksSection({ propertyId }: { propertyId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [label, setLabel] = useState("");
  const [url, setUrl] = useState("");
  const [saving, setSaving] = useState(false);

  const { data: links = [] } = useQuery<PropertyLink[]>({
    queryKey: ["property-links", propertyId, "general"],
    queryFn: () =>
      api.get(`/properties/${propertyId}/links`, { params: { category: "general" } })
        .then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["property-links", propertyId] });
  }

  async function add() {
    if (!label.trim() || !url.trim()) return;
    setSaving(true);
    try {
      await api.post(`/properties/${propertyId}/links`,
        { label: label.trim(), url: url.trim(), category: "general" });
      setLabel("");
      setUrl("");
      toast("Link added.");
      refresh();
    } catch {
      toast("Could not add the link.", "error");
    } finally {
      setSaving(false);
    }
  }

  async function remove(link: PropertyLink) {
    try {
      await api.delete(`/properties/links/${link.id}`);
      toast("Link removed.");
      refresh();
    } catch {
      toast("Could not remove the link.", "error");
    }
  }

  return (
    <div className="space-y-2">
      <Eyebrow>OneDrive links</Eyebrow>
      {links.length > 0 && (
        <div className="divide-y divide-gray-50">
          {links.map((l) => (
            <div key={l.id} className="flex items-center gap-3 py-2">
              <a
                href={l.url}
                target="_blank"
                rel="noopener noreferrer"
                title={l.url}
                className="text-sm text-accent-600 hover:underline truncate"
              >
                <Icon name="folder" inline /> {l.label} <Icon name="external" inline />
              </a>
              <button aria-label="Remove link"
                onClick={() => remove(l)}
                className="text-gray-400 hover:text-red-500 text-sm ml-auto flex-shrink-0"
                title="Remove link"
              >
                <Icon name="close" inline />
              </button>
            </div>
          ))}
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap">
        <Input
          dense
          fluid
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          placeholder="Label (e.g. Photos folder)"
          className="w-44"
        />
        <OneDriveLinkField
          value={url}
          onChange={setUrl}
          onPick={(picked) => { if (!label.trim()) setLabel(picked.name); }}
          pickMode="all"
          placeholder="OneDrive folder link"
          className="flex-1 min-w-60"
        />
        <Button
          variant="primary"
          size="sm"
          onClick={add}
          disabled={saving || !label.trim() || !url.trim()}
        >
          Add
        </Button>
      </div>
      <p className="text-xs text-gray-400">
        Link OneDrive folders (or single files) of this property: plans, photo archives, receipts.
        Uploads below stay inside the ERP.
      </p>
    </div>
  );
}

export default function FilesTab({ propertyId }: { propertyId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [file, setFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);

  const { data: files = [], isLoading, isError } = useQuery<PropertyFile[]>({
    queryKey: ["property-files", propertyId],
    queryFn: () => api.get(`/properties/${propertyId}/files`).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["property-files", propertyId] });
  }

  async function upload() {
    if (!file) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("kind", "plan");
      form.append("file", file);
      await api.post(`/properties/${propertyId}/files`, form);
      toast("Upload complete.");
      setFile(null);
      refresh();
    } catch {
      toast("Upload failed.", "error");
    } finally {
      setUploading(false);
    }
  }

  async function remove(f: PropertyFile) {
    try {
      await api.delete(`/properties/files/${f.id}`);
      toast("File deleted.");
      refresh();
    } catch {
      toast("Could not delete the file.", "error");
    }
  }

  async function open(f: PropertyFile) {
    try {
      await fetchBlob(`/properties/files/${f.id}/download`, { open: true });
    } catch {
      toast("Could not open the file.", "error");
    }
  }

  const plans = files.filter((f) => f.kind === "plan");

  return (
    <div className="space-y-5">
      <OneDriveLinksSection propertyId={propertyId} />

      <div className="pt-4 border-t border-gray-100 space-y-1.5">
        <Eyebrow>Plans (PDF)</Eyebrow>
        <div className="flex items-center gap-3 flex-wrap">
          <FilePicker
            file={file}
            onChange={setFile}
            accept="application/pdf"
            disabled={uploading}
          />
          <Button variant="primary" size="sm" onClick={upload} disabled={uploading || !file}>
            {uploading ? "Uploading…" : "Upload"}
          </Button>
        </div>
        <p className="text-xs text-gray-400">
          Photos are not uploaded here; link the OneDrive photo folder above instead.
        </p>
      </div>

      {isLoading ? (
        <p className="text-sm text-gray-400 py-4 text-center">Loading…</p>
      ) : isError ? (
        <p className="text-sm text-red-500 py-4 text-center">Could not load files.</p>
      ) : plans.length === 0 ? (
        <EmptyState
          compact
          title="No plans or documents yet."
          hint="Site plans, meter readings and anything else this property comes with."
        />
      ) : (
        <div className="divide-y divide-gray-50">
          {plans.map((f) => (
            <div key={f.id} className="flex items-center gap-3 py-2.5">
              <button onClick={() => open(f)} className="text-sm text-accent-600 hover:underline truncate">
                {f.filename}
              </button>
              <span className="text-xs text-gray-400 ml-auto flex-shrink-0">
                {formatBytes(f.size_bytes)} · {formatDate(f.uploaded_at)}
              </span>
              <button aria-label="Delete plan" onClick={() => remove(f)} className="text-gray-400 hover:text-red-500 text-sm" title="Delete plan">
                <Icon name="close" inline />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
