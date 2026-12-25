import { shortCompanyName } from "@/lib/tenantFormat";
import { useState } from "react";
import { api } from "@/lib/api";
import type { Channel, ChannelContextType } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useTenants } from "@/components/TenantBadge";
import { useToast } from "@/components/Toast";
import { useSelectableUsers } from "@/lib/useSelectableUsers";
import { EntitySearch } from "@/components/collaboration/EntityPicker";
import { entityLabel } from "@/lib/collaborationFormat";
import { Button, Field, Input, Modal, Select, Textarea } from "@/components/ui";

// Creating and renaming a channel (Session 22-B).
//
// The company question is asked FIRST and has no default, because it is the one
// answer that decides who can ever read the channel (D131). "Both companies"
// has to be as easy to say as either company, which is why this is a select
// with three real options rather than a checkbox hanging off a company picker.
//
// On edit the company is absent on purpose — the backend has no field for it
// either. Moving a channel between companies would silently change who can read
// every post already in it.

/** Anchors this UI offers. Staff records are deliberately not in the list, and
 *  the backend refuses them too (D131): class 4 does not get a second door. */
const CONTEXT_TYPES: { value: ChannelContextType; label: string }[] = [
  { value: "booking", label: "Booking" },
  { value: "invoice", label: "Invoice" },
  { value: "person", label: "Contact" },
  { value: "company", label: "Company" },
  { value: "property", label: "Property" },
  { value: "project", label: "Project" },
  { value: "task", label: "Task" },
];

export default function ChannelFormModal({
  channel,
  onClose,
  onSaved,
  onManageMembers,
}: {
  /** Null creates, a channel edits. */
  channel: Channel | null;
  onClose: () => void;
  onSaved: (channel: Channel) => void;
  /** Open the member list from inside settings (22-B feedback round). */
  onManageMembers?: () => void;
}) {
  const toast = useToast();
  const tenants = useTenants();
  const users = useSelectableUsers();
  const { user } = useAuth();

  const editing = channel !== null;
  const [name, setName] = useState(channel?.name ?? "");
  const [description, setDescription] = useState(channel?.description ?? "");
  const [scope, setScope] = useState<string>(
    channel ? (channel.tenant_id === null ? "global" : String(channel.tenant_id)) : "global",
  );
  const [isPrivate, setPrivate] = useState(channel?.is_private ?? false);
  const [memberIds, setMemberIds] = useState<number[]>([]);
  const [anchor, setAnchor] = useState<{ type: string; id: number; label: string } | null>(
    channel?.context_type && channel.context_ref !== null
      ? {
          type: channel.context_type,
          id: channel.context_ref,
          label: `${entityLabel(channel.context_type)} #${channel.context_ref}`,
        }
      : null,
  );
  const [showAnchorPicker, setShowAnchorPicker] = useState(false);
  const [saving, setSaving] = useState(false);

  async function save() {
    if (name.trim() === "" || saving) return;
    setSaving(true);
    try {
      if (editing) {
        const { data } = await api.put<Channel>(`/channels/${channel.id}`, {
          name: name.trim(),
          description: description.trim() || null,
          is_private: isPrivate,
          context_type: anchor?.type ?? null,
          context_ref: anchor?.id ?? null,
        });
        onSaved(data);
        toast("Channel updated.");
      } else {
        const { data } = await api.post<Channel>("/channels", {
          name: name.trim(),
          description: description.trim() || null,
          tenant_id: scope === "global" ? null : Number(scope),
          is_private: isPrivate,
          context_type: anchor?.type ?? null,
          context_ref: anchor?.id ?? null,
          member_user_ids: memberIds,
        });
        onSaved(data);
        toast("Channel created.");
      }
      onClose();
    } catch (error) {
      const response = (error as { response?: { status?: number; data?: { detail?: string } } }).response;
      toast(
        response?.status === 409
          ? "A channel with that name already exists here."
          : typeof response?.data?.detail === "string"
            ? response.data.detail
            : "The channel could not be saved.",
        "error",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={editing ? "Channel settings" : "New channel"}
      onClose={onClose}
      wide
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save} disabled={saving || name.trim() === ""}>
            {editing ? "Save" : "Create"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="Name" htmlFor="channel-name">
          <Input
            id="channel-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="What is this about"
            autoFocus
          />
        </Field>

        <Field label="Purpose" htmlFor="channel-description" hint="Optional. The assistant reads this too.">
          <Textarea
            id="channel-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>

        {!editing && (
          <Field
            label="Company"
            htmlFor="channel-scope"
            hint="Fixed once created: moving a channel later would change who can read what is already in it."
          >
            <Select id="channel-scope" value={scope} onChange={(e) => setScope(e.target.value)}>
              <option value="global">Both companies</option>
              {tenants.map((tenant) => (
                <option key={tenant.id} value={tenant.id}>
                  {shortCompanyName(tenant.display_name)}
                </option>
              ))}
            </Select>
          </Field>
        )}

        <div className="space-y-1.5">
          <label className="flex items-center gap-2 text-sm text-gray-700">
            <input
              type="checkbox"
              checked={isPrivate}
              onChange={(e) => setPrivate(e.target.checked)}
              className="rounded border-border-strong"
            />
            Private channel
          </label>
          <p className="text-xs text-gray-400">
            An open channel is readable by everyone who holds this module. A private one is
            readable by its members only; an admin can join, and joining is visible to everyone in
            the channel.
          </p>
        </div>

        {/* Only for a PRIVATE channel (22-B feedback round). the operator spotted the
            redundancy himself: "wäre dann nicht die auswahl der members
            überflüssig? Also erst wenn ich private channel klicke, wähle ich die
            members aus?" — exactly right. In an open channel the membership row
            is just a read marker that appears by itself (D132), so picking
            members there decides nothing and reads as if it did. */}
        {!editing && isPrivate && (
          <Field label="Members" hint="You are a channel admin either way. Others can be added later.">
            <div className="space-y-1">
              {users
                .filter((candidate) => candidate.id !== user?.id)
                .map((candidate) => (
                  <label key={candidate.id} className="flex items-center gap-2 text-sm text-gray-700">
                    <input
                      type="checkbox"
                      checked={memberIds.includes(candidate.id)}
                      onChange={(e) =>
                        setMemberIds((current) =>
                          e.target.checked
                            ? [...current, candidate.id]
                            : current.filter((id) => id !== candidate.id),
                        )
                      }
                      className="rounded border-border-strong"
                    />
                    {candidate.name}
                  </label>
                ))}
              {users.length <= 1 && <p className="text-xs text-gray-400">No other accounts yet.</p>}
            </div>
          </Field>
        )}

        {/* Editing an existing channel: members are managed here too rather than
            only behind a separate button (22-B feedback round: "Channel Settings
            sollen auch members auswählen / verwalten lassen können"). */}
        {editing && onManageMembers && (
          <Field label="Members" hint={channel.is_private ? "This list is who can read the channel." : "Everyone with the module can read this channel."}>
            <Button size="sm" onClick={onManageMembers}>
              Manage members
            </Button>
          </Field>
        )}

        <Field
          label="About"
          hint="Optional anchor on a record this channel discusses. It is a soft reference: deleting the record neither blocks nor removes the conversation."
        >
          <div className="space-y-2">
            {anchor && (
              <div className="flex items-center gap-2 text-sm text-gray-700">
                <span className="truncate">
                  {entityLabel(anchor.type)}: {anchor.label}
                </span>
                <Button size="sm" variant="ghost" onClick={() => setAnchor(null)}>
                  Remove
                </Button>
              </div>
            )}
            {showAnchorPicker ? (
              <EntitySearch
                onPick={(picked) => {
                  setAnchor({ type: picked.entityType, id: picked.entityId, label: picked.label });
                  setShowAnchorPicker(false);
                }}
              />
            ) : (
              <Button size="sm" onClick={() => setShowAnchorPicker(true)}>
                {anchor ? "Pick another record" : "Pick a record"}
              </Button>
            )}
            <p className="text-xs text-gray-400">
              Staff records cannot be anchored: {CONTEXT_TYPES.map((t) => t.label).join(", ")} only.
            </p>
          </div>
        </Field>
      </div>
    </Modal>
  );
}
