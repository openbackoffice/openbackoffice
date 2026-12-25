import { useState } from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import type { ChannelResource, ResourceKind } from "@/lib/types";
import { useToast } from "@/components/Toast";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import { EntitySearch, KbSearch, MailSearch } from "@/components/collaboration/EntityPicker";
import KbBranchPicker from "@/components/collaboration/KbBranchPicker";
import { Button, Field, Input, Modal, Segmented, Textarea } from "@/components/ui";

// Pinning something to a channel (Session 22-B, D133).
//
// Five kinds, one modal, and the label is always something the user can see and
// correct BEFORE it is stored — because the label is a snapshot, not a lookup.
// A picker fills it in; nothing resolves it again afterwards.

/** Every kind a person can pin BY HAND. `image` is excluded by the type rather
 *  than by remembering not to list it: a screenshot resource is created by the
 *  upload endpoint, which generates its filename, and this modal has no file to
 *  give it. Narrowing here means adding it to the picker one day would not
 *  compile until someone had thought about that. */
export type PickableKind = Exclude<ResourceKind, "image">;

const KINDS: { value: PickableKind; label: string }[] = [
  { value: "note", label: "Note" },
  { value: "link", label: "Link" },
  { value: "entity", label: "Record" },
  { value: "mail", label: "Mail" },
  { value: "kb", label: "File" },
  { value: "kb_branch", label: "Folder" },
];

const KIND_HINTS: Record<PickableKind, string> = {
  note: "Pasted text that must not scroll away: a gate code, an address, a decision.",
  // The honest sentence (D147). The ERP cannot open a OneDrive link, and saying
  // so here is cheaper than the assistant inventing what is behind it.
  link: "A OneDrive document, or any URL. The assistant can see the link but NOT what is in it — put the document in the wiki and pin its folder instead.",
  entity: "A booking, invoice, contact, property, project or task in this system.",
  mail: "A message from a shared mailbox. Personal mailboxes stay private.",
  kb: "One file from the knowledge base. The assistant reads all of it.",
  kb_branch:
    "A whole folder or topic. The assistant searches it for every question, so this is the one to use for rates, contracts or a project's paperwork.",
};

export default function AddResourceModal({
  channelId,
  initialKind = "note",
  initialLabel = "",
  initialBody = "",
  postId = null,
  onClose,
  onAdded,
}: {
  channelId: number;
  initialKind?: PickableKind;
  initialLabel?: string;
  initialBody?: string;
  /** Set when the resource is being pinned FROM a post, so the panel entry can
   *  point back at the message it came from. */
  postId?: number | null;
  onClose: () => void;
  onAdded: (resource: ChannelResource) => void;
}) {
  const { assistantMention } = useInstanceBranding();
  const toast = useToast();
  const { can } = useAuth();
  // SEC-B-18 (FB6), pattern D137: without the Knowledge module the two KB pin
  // kinds are not offered instead of failing on Pin. The backend refuses them
  // with 403 either way — this keeps the modal from advertising a shut door.
  const kinds = can("knowledge")
    ? KINDS
    : KINDS.filter((k) => k.value !== "kb" && k.value !== "kb_branch");
  const [kind, setKind] = useState<PickableKind>(
    kinds.some((k) => k.value === initialKind) ? initialKind : "note"
  );
  const [label, setLabel] = useState(initialLabel);
  const [body, setBody] = useState(initialBody);
  const [ref, setRef] = useState("");
  const [entityType, setEntityType] = useState<string | null>(null);
  const [entityId, setEntityId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);

  function reset(next: PickableKind) {
    setKind(next);
    setRef("");
    setEntityType(null);
    setEntityId(null);
  }

  const refKinds: ResourceKind[] = ["link", "kb", "kb_branch"];
  const ready =
    label.trim() !== "" &&
    (kind === "note"
      ? body.trim() !== ""
      : refKinds.includes(kind)
        ? ref.trim() !== ""
        : entityId !== null);

  async function save() {
    if (!ready || saving) return;
    setSaving(true);
    try {
      const { data } = await api.post<ChannelResource>(`/channels/${channelId}/resources`, {
        kind,
        label: label.trim(),
        ref: refKinds.includes(kind) ? ref.trim() : null,
        body: kind === "note" ? body : null,
        entity_type: kind === "entity" ? entityType : null,
        entity_id: kind === "entity" || kind === "mail" ? entityId : null,
        post_id: postId,
      });
      onAdded(data);
      toast("Pinned to the channel.");
      onClose();
    } catch (error) {
      const response = (error as { response?: { status?: number; data?: { detail?: string } } }).response;
      // The 403 on a personal mailbox carries a real explanation from the
      // backend (D94) — showing our own generic sentence instead would hide the
      // one thing the user needs to know.
      toast(response?.data?.detail ?? "That could not be pinned.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      /* The title names WHICH of the two gestures is running (Durchspiel
         2026-08-15). Both used to say "Pin to this channel" — including when
         the dialog had been opened from a message, which is how one ended up
         mistaken for the other. */
      title={postId === null ? "Pin to this channel" : "Attach to this message"}
      onClose={onClose}
      wide
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save} disabled={!ready || saving}>
            {postId === null ? "Pin" : "Attach"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {/* The consequence, in one line, because the two gestures differ in
            more than where the chip lands: what is PINNED becomes material the
            channel assistant can answer from (D148); what is ATTACHED does not. */}
        <p className="text-xs text-gray-500">
          {postId === null
            ? `Pinned to the whole channel. Everyone in it can see this, and ${assistantMention} can answer from it.`
            : `Attached to this one message, as a reference next to it. It does not become channel context and ${assistantMention} will not read it.`}
        </p>
        <Segmented
          ariaLabel="What kind of resource"
          value={kind}
          options={kinds}
          onChange={(value) => reset(value)}
        />
        <p className="text-xs text-gray-400">{KIND_HINTS[kind]}</p>

        {kind === "note" && (
          <Field label="Text" htmlFor="resource-body">
            <Textarea
              id="resource-body"
              value={body}
              onChange={(e) => setBody(e.target.value)}
              placeholder="Paste anything the channel should keep at hand."
            />
          </Field>
        )}

        {kind === "link" && (
          <Field label="Link" hint="Pick from OneDrive, or paste any URL.">
            <OneDriveLinkField
              value={ref}
              onChange={setRef}
              onPick={(file) => {
                setRef(file.url);
                // The picked file name is the obvious label, but only when the
                // user has not already written one of their own.
                setLabel((current) => (current.trim() === "" ? file.name : current));
              }}
            />
          </Field>
        )}

        {kind === "entity" && (
          <Field label="Record" hint={entityId !== null ? "Picked. Change it by choosing another." : undefined}>
            <EntitySearch
              onPick={(picked) => {
                setEntityType(picked.entityType);
                setEntityId(picked.entityId);
                setLabel((current) => (current.trim() === "" ? picked.label : current));
              }}
            />
          </Field>
        )}

        {kind === "mail" && (
          <Field label="Mail" hint={entityId !== null ? "Picked. Change it by choosing another." : undefined}>
            <MailSearch
              onPick={(picked) => {
                setEntityId(picked.entityId);
                setLabel((current) => (current.trim() === "" ? picked.label : current));
              }}
            />
          </Field>
        )}

        {kind === "kb" && (
          <Field
            label="Knowledge base file"
            hint="Everyone in the channel can read what you pin, and the assistant reads it too."
          >
            <KbSearch
              onPick={(path, title) => {
                setRef(path);
                setLabel((current) => (current.trim() === "" ? title : current));
              }}
            />
          </Field>
        )}

        {kind === "kb_branch" && (
          <Field
            label="Knowledge base branch"
            hint="Everything under it becomes searchable context for this channel."
          >
            <KbBranchPicker
              onPick={(branch) => {
                setRef(branch.ref);
                setLabel((current) => (current.trim() === "" ? branch.label : current));
              }}
            />
          </Field>
        )}

        {/* D148, said once and plainly. Pinning is not bookmarking: the content
            becomes readable by everyone in the channel and quotable by the
            assistant, and the person choosing is the one who decides that. */}
        {(kind === "kb" || kind === "kb_branch") && (
          <p className="text-xs text-gray-400">
            Pinning shares this with everyone in the channel, and the assistant
            may quote it in its answers.
          </p>
        )}

        <Field
          label="Label"
          htmlFor="resource-label"
          hint="Stored as it stands now. Renaming the record later does not change it."
        >
          <Input
            id="resource-label"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder="What this is"
          />
        </Field>

        {(kind === "link" || kind === "kb") && ref.trim() !== "" && (
          <p className="text-xs text-gray-400 break-all">{ref}</p>
        )}
      </div>
    </Modal>
  );
}
