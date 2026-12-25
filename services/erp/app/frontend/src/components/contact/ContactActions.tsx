import { useState } from "react";
import axios from "axios";
import { useAuth } from "@/contexts/AuthContext";
import { Button, Card, CardBody, CardHeader } from "@/components/ui";

// Deactivate / Delete actions for contact detail pages.
//
// Renamed to "Danger zone" (FB2, 2026-08-04): the operator’s complaint was that these
// two sat one click from the ordinary actions, and a stray tap on "Deactivate"
// on a phone hides a contact from every default list — reversible but not
// obvious, and confusing to whoever comes back tomorrow. The card now names
// what it is, uses the danger tone on its border, and demotes deactivate to
// the ghost variant so it does not read as a normal action any more. The
// hard-delete path (admin-only, still guarded by the 409 the API returns when
// invoices or relationships hang off the contact) keeps its inline confirm.
//
// Both actions are still on the same card because the danger IS both of them,
// and the confirm dialogue for one has to sit alongside the trigger for the
// other — splitting into two cards would put the confirm three metres from
// what it confirms on a tall screen.

export default function ContactActions({
  isArchived,
  onToggleArchive,
  onDelete,
}: {
  isArchived: boolean;
  onToggleArchive: () => Promise<void>;
  onDelete: () => Promise<void>;
}) {
  const { user } = useAuth();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function toggleArchive() {
    setBusy(true);
    setError(null);
    try {
      await onToggleArchive();
    } catch {
      setError("Could not update the contact.");
    } finally {
      setBusy(false);
    }
  }

  async function doDelete() {
    setBusy(true);
    setError(null);
    try {
      await onDelete();
    } catch (err) {
      setConfirming(false);
      setError(
        axios.isAxiosError(err) && err.response?.status === 409
          ? "Cannot delete: this contact still has linked relationships or invoices. Remove those first, or deactivate instead."
          : "Could not delete the contact.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="border-red-200">
      <CardHeader
        title="Danger zone"
        subtitle={
          isArchived
            ? "Reactivate brings this contact back to the default lists."
            : "Both actions here change what other people see. Read the label before you click."
        }
      />
      <CardBody className="space-y-3">
        {confirming ? (
          <div className="space-y-2">
            <p className="text-sm text-gray-700">
              Delete this contact and its notes, tags and knowledge links?
            </p>
            <div className="flex items-center justify-end gap-2">
              <Button variant="ghost" onClick={() => setConfirming(false)}>
                Cancel
              </Button>
              <Button variant="danger" onClick={doDelete} disabled={busy}>
                {busy ? "Deleting…" : "Delete permanently"}
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex items-center gap-2 flex-wrap">
            {/* Ghost, not primary: deactivating is a real change, and a filled
                button here reads as "the normal thing to do here" — which is
                the impression this whole card exists to correct. */}
            <Button variant="danger-ghost" onClick={toggleArchive} disabled={busy}>
              {isArchived ? "Reactivate contact" : "Deactivate contact"}
            </Button>
            {user?.role === "admin" && (
              // Still deliberately at the other end of the row — a two-step
              // action next door to a one-click one is the accidental
              // neighbour problem the confirm step alone does not solve.
              <Button
                variant="danger"
                onClick={() => setConfirming(true)}
                disabled={busy}
                className="ml-auto"
              >
                Delete permanently…
              </Button>
            )}
          </div>
        )}
        {error && (
          <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
        )}
      </CardBody>
    </Card>
  );
}
