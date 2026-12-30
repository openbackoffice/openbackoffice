import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import Icon from "@/components/Icon";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import { Button, Card, CardBody, CardHeader } from "@/components/ui";

/**
 * One OneDrive folder attached to a contact (FB2).
 *
 * This is the whole-contact analogue of `crm_notes.document_url`: instead of a
 * link per note, a link to the shared folder that holds correspondence,
 * contracts and receipts. Its own tiny card so the folder is discoverable
 * without opening a note first — a link buried inside a note is not visible
 * from the list view or the search hit.
 *
 * The picker chooses folders because a per-record file link would just
 * duplicate the note-level one. Editing is inline (a Card with the picker
 * shown either as an active editor or as a passive "Open ↗" chip) rather
 * than hitching a ride on the Details edit mode — a picker inside a form is
 * a familiar way to have someone lose ten typed fields to a popup that
 * navigates the page away, and this file has already burned every one of
 * those debuggings once.
 */
/** Which record kinds can hold a folder link. FB4 added `staff/employees`;
 *  the card was already generic apart from the two strings below. */
type FolderApiBase = "persons" | "companies" | "staff/employees";

const SINGULAR: Record<FolderApiBase, string> = {
  persons: "person",
  companies: "company",
  "staff/employees": "employee",
};

/** The query keys each screen actually uses, so a save refreshes the page you
 *  are on.
 *
 *  Every one of these keys the id as a STRING, because all three detail pages
 *  take it from `useParams`. React Query matches keys by value, so a number
 *  here would simply never match and the card would show the old link until
 *  the next reload — no error, nothing in the console. Checked against each
 *  page rather than assumed; the staff page was the one that would have broken. */
const INVALIDATE_KEYS: Record<FolderApiBase, (id: number) => unknown[][]> = {
  persons: (id) => [["person", String(id)], ["persons"]],
  companies: (id) => [["company", String(id)], ["companies"]],
  "staff/employees": (id) => [["employee", String(id)], ["employees"]],
};

export default function FolderLinkCard({
  apiBase,
  targetId,
  value,
  canEdit,
}: {
  apiBase: FolderApiBase;
  targetId: number;
  value: string | null;
  canEdit: boolean;
}) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [draft, setDraft] = useState(value ?? "");
  const [error, setError] = useState<string | null>(null);

  const invalidate = () => {
    for (const queryKey of INVALIDATE_KEYS[apiBase](targetId)) {
      qc.invalidateQueries({ queryKey });
    }
  };

  async function save() {
    setSaving(true);
    setError(null);
    try {
      await api.put(`/${apiBase}/${targetId}`, {
        onedrive_folder_url: draft.trim() || null,
      });
      invalidate();
      setEditing(false);
    } catch {
      setError("Could not save the folder link.");
    } finally {
      setSaving(false);
    }
  }

  const singular = SINGULAR[apiBase];

  return (
    <Card>
      <CardHeader
        title="Files folder"
        subtitle={
          value && !editing
            ? "Shared OneDrive folder for this " + singular + "."
            : editing
            ? "Pick from OneDrive, or paste any link."
            : "Add the OneDrive folder where correspondence and documents live."
        }
        actions={
          canEdit && !editing ? (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setDraft(value ?? "");
                setEditing(true);
              }}
            >
              {value ? "Change" : "Link folder"}
            </Button>
          ) : null
        }
      />
      <CardBody className="space-y-3">
        {editing ? (
          <>
            <OneDriveLinkField
              value={draft}
              onChange={setDraft}
              pickMode="folders"
              placeholder="https://…"
            />
            {error && (
              <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
            )}
            <div className="flex items-center justify-end gap-2">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setDraft(value ?? "");
                  setEditing(false);
                  setError(null);
                }}
                disabled={saving}
              >
                Cancel
              </Button>
              {value && (
                // Clearing the field and saving is the discoverable way, but
                // a one-click "Unlink" spares the person one save round they
                // will not otherwise think of.
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setDraft("");
                  }}
                  disabled={saving}
                >
                  Clear
                </Button>
              )}
              <Button variant="primary" size="sm" onClick={save} disabled={saving}>
                {saving ? "Saving…" : "Save"}
              </Button>
            </div>
          </>
        ) : value ? (
          <a
            href={value}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 text-sm text-accent-500 hover:underline break-all"
          >
            <Icon name="folder" inline /> Open folder in OneDrive
          </a>
        ) : (
          <p className="text-sm text-gray-400">
            {canEdit ? "No folder linked yet." : "No folder linked."}
          </p>
        )}
      </CardBody>
    </Card>
  );
}
