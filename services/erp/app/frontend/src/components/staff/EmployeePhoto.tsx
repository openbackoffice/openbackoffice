import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Employee } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Button, FilePicker } from "@/components/ui";

// The personnel-file photo (D67, built in Session 16).
//
// Fetched through the authenticated API and turned into an object URL rather
// than pointed at with a plain <img src>. That is not ceremony: staff photos are
// deliberately NOT on the public /media mount user avatars use, so there is no
// URL a browser could load on its own. The blob is revoked when the component
// unmounts or the photo changes, otherwise every visit to the tab leaks one.

function initials(employee: Employee): string {
  return `${employee.first_name[0] ?? ""}${employee.last_name[0] ?? ""}`.toUpperCase();
}

export default function EmployeePhoto({
  employee,
  onChanged,
}: {
  employee: Employee;
  onChanged: () => void;
}) {
  const toast = useToast();
  const [url, setUrl] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!employee.has_photo) {
      setUrl(null);
      return;
    }
    let objectUrl: string | null = null;
    let cancelled = false;
    api
      .get(`/staff/employees/${employee.id}/photo`, { responseType: "blob" })
      .then((res) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(res.data);
        setUrl(objectUrl);
      })
      .catch(() => {
        if (!cancelled) setUrl(null);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [employee.id, employee.has_photo]);

  async function upload(picked: File | null) {
    setFile(picked);
    if (!picked) return;
    setBusy(true);
    try {
      const form = new FormData();
      form.append("file", picked);
      await api.post(`/staff/employees/${employee.id}/photo`, form);
      toast("Photo saved.");
      setFile(null);
      onChanged();
    } catch (err: any) {
      toast(err?.response?.data?.detail ?? "Could not save the photo.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await api.delete(`/staff/employees/${employee.id}/photo`);
      toast("Photo removed.");
      onChanged();
    } catch {
      toast("Could not remove the photo.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex items-center gap-4">
      {url ? (
        <img
          src={url}
          alt={`${employee.first_name} ${employee.last_name}`}
          className="w-24 h-24 rounded-xl object-cover border border-border flex-shrink-0"
        />
      ) : (
        <div className="w-24 h-24 rounded-xl bg-card-raised border border-border flex items-center justify-center text-xl font-semibold text-gray-500 flex-shrink-0">
          {initials(employee)}
        </div>
      )}
      <div className="space-y-2 min-w-0">
        <FilePicker
          file={file}
          onChange={upload}
          accept="image/jpeg,image/png,image/webp"
          disabled={busy}
          buttonLabel={employee.has_photo ? "Replace photo…" : "Add photo…"}
        />
        {employee.has_photo && (
          <div>
            <Button size="sm" variant="danger-ghost" onClick={remove} disabled={busy}>
              Remove photo
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}
