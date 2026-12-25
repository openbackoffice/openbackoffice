import { useState } from "react";
import axios from "axios";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Button, FilePicker } from "@/components/ui";

/**
 * One logo slot: preview, pick, upload, remove (NI-2).
 *
 * Used for a company's logo (invoice letterhead + mail) and for the
 * installation's app logo. The server shrinks every upload to 600 px and keeps
 * no original (services/branding.py), so the hint says what happens instead of
 * leaving the admin to wonder why a 4 MB file became 20 KB.
 */
export default function LogoUpload({
  label,
  hint,
  currentUrl,
  uploadPath,
  onChanged,
  previewClassName = "bg-card-raised",
}: {
  label: string;
  hint: string;
  currentUrl: string | null;
  /** POST (multipart `file`) and DELETE go to this path. */
  uploadPath: string;
  onChanged: () => void;
  /** The surface the preview sits on — a dark-theme logo is previewed dark. */
  previewClassName?: string;
}) {
  const toast = useToast();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);

  function errorText(err: unknown, fallback: string): string {
    return axios.isAxiosError(err) ? err.response?.data?.detail ?? fallback : fallback;
  }

  async function upload() {
    if (!file) return;
    setBusy(true);
    try {
      const body = new FormData();
      body.append("file", file);
      await api.post(uploadPath, body);
      setFile(null);
      onChanged();
      toast("Logo saved.", "success");
    } catch (err) {
      toast(errorText(err, "Could not upload the logo."), "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await api.delete(uploadPath);
      onChanged();
      toast("Logo removed.", "success");
    } catch (err) {
      toast(errorText(err, "Could not remove the logo."), "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2">
      <p className="text-xs font-medium text-gray-500">{label}</p>
      <div className="flex flex-wrap items-center gap-3">
        <div
          className={`h-14 w-32 flex items-center justify-center rounded border border-border ${previewClassName}`}
        >
          {currentUrl ? (
            <img src={currentUrl} alt="" className="max-h-12 max-w-[7.5rem] object-contain" />
          ) : (
            <span className="text-xs text-gray-400">No logo</span>
          )}
        </div>
        <FilePicker
          file={file}
          onChange={setFile}
          accept="image/png,image/jpeg,image/webp"
          disabled={busy}
          buttonLabel="Choose image"
          emptyLabel="PNG, JPEG or WebP"
        />
        <Button size="sm" variant="primary" onClick={upload} disabled={!file || busy}>
          Upload
        </Button>
        {currentUrl && (
          <Button size="sm" variant="danger-ghost" onClick={remove} disabled={busy}>
            Remove
          </Button>
        )}
      </div>
      <p className="text-xs text-gray-400">{hint}</p>
    </div>
  );
}
