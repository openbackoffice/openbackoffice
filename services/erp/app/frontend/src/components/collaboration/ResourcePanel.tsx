import { useState } from "react";
import { api } from "@/lib/api";
import type { ChannelResource } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { KIND_ICONS } from "@/components/collaboration/kindIcons";
import { useToast } from "@/components/Toast";
import Markdown from "@/components/Markdown";
import { entityHref, entityLabel, kbHref } from "@/lib/collaborationFormat";
import { Button, Card, CardBody, CardHeader } from "@/components/ui";

// The right column: what this channel has been given to work with (D133).
//
// Every row renders its STORED label. Nothing here re-reads the row it points
// at, which is the whole reason the label is stored in the first place: this
// panel is visible to every member of the channel, and resolving an invoice
// number for someone who does not hold Finance would be the D63 leak one layer
// down. The link still goes to the real screen, and that screen decides whether
// the reader may see it.

const KIND_LABELS: Record<string, string> = {
  mail: "Mail",
  kb: "Knowledge base file",
  kb_branch: "Knowledge base folder",
  link: "Link",
  note: "Note",
};

/** How the indexer's progress reads to somebody who did not build it.
 *
 *  "Searchable" rather than "indexed" or "embedded": the user pinned a folder to
 *  make the assistant able to answer from it, and that is the fact they want
 *  confirmed. The vocabulary of the machinery belongs in the code. */
function indexSummary(resource: ChannelResource): string {
  const done = resource.index_files_done ?? 0;
  const total = resource.index_files_total ?? 0;
  switch (resource.index_state) {
    case "pending":
      return "Waiting to be read…";
    case "indexing":
      return total ? `Reading ${done} of ${total} files…` : "Reading…";
    case "ready":
      return `${total} ${total === 1 ? "file" : "files"} searchable`;
    case "error":
      return "Not searchable";
    default:
      return "";
  }
}

function ResourceLink({
  resource,
  onPreviewKb,
}: {
  resource: ChannelResource;
  onPreviewKb: (path: string) => void;
}) {
  if (resource.kind === "kb" && resource.ref) {
    // Opens IN PLACE (22-B feedback round): "wenn ich in einem collaboration
    // channel ein knowledge item pinne, und es im chat dann öffne um zu lesen,
    // bin ich plötzlich im knowledge bereich und muss manuell zurücknavigieren".
    // Reading a pinned file is part of the conversation, so it must not cost
    // the conversation. The route still exists behind the middle-click / "open
    // in Knowledge" link below, for when you do want to leave.
    const path = resource.ref;
    return (
      <span className="inline-flex items-baseline gap-1.5 min-w-0 flex-wrap">
        <button
          type="button"
          onClick={() => onPreviewKb(path)}
          className="text-sm text-accent-600 underline hover:text-accent-900 break-words text-left rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
        >
          {resource.label}
        </button>
        {/* A NEW TAB since Session RS (B.3). Leaving the channel to read a
            pinned file used to cost the conversation — the in-place preview
            beside this arrow is the cheap gesture, and this one is the
            deliberate "take me there", which should not replace what you were
            reading. */}
        <a
          href={kbHref(path)}
          target="_blank"
          rel="noopener noreferrer"
          title="Open in the Knowledge module (new tab)"
          aria-label={`Open ${resource.label} in the Knowledge module, new tab`}
          className="text-xs text-gray-400 hover:text-gray-700 no-underline"
        >
          <Icon name="external" inline />
        </a>
      </span>
    );
  }
  if (resource.kind === "link" && resource.ref) {
    return (
      <a
        href={resource.ref}
        target="_blank"
        rel="noopener noreferrer"
        className="text-sm text-accent-600 underline hover:text-accent-900 break-words"
      >
        {resource.label}
      </a>
    );
  }
  if ((resource.kind === "entity" || resource.kind === "mail") && resource.entity_id !== null) {
    const href = entityHref(resource.entity_type ?? "", resource.entity_id);
    if (href) {
      return (
        /* New tab since Session RS (B.3), internal route or not: a pinned
           booking is something you look at WHILE reading the channel, and
           replacing the channel with it loses your place in the thread. That
           the app reloads in the new tab is the accepted price. */
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="text-sm text-accent-600 underline hover:text-accent-900 break-words"
        >
          {resource.label}
        </a>
      );
    }
  }
  return <span className="text-sm text-gray-900 break-words">{resource.label}</span>;
}

export default function ResourcePanel({
  channelId,
  resources,
  loading,
  writable,
  canModerate,
  onAdd,
  onRemoved,
  onPreviewKb,
  onRescanned,
}: {
  channelId: number;
  resources: ChannelResource[];
  loading: boolean;
  writable: boolean;
  canModerate: boolean;
  onAdd: () => void;
  onRemoved: (id: number) => void;
  onPreviewKb: (path: string) => void;
  /** Ask the page to refetch, so indexing progress starts moving immediately
   *  rather than at the next poll. */
  onRescanned?: () => void;
}) {
  const { user } = useAuth();
  const toast = useToast();

  // Screenshots (23-X) live on their post, not in this panel. They arrive in
  // the same resource list because that is where the row belongs, but a panel
  // called "pinned" should hold what someone chose to keep — and every bug
  // report would otherwise push the actual pinned material out of view.
  // Screenshots live on their post, and since the Durchspiel of 2026-08-15 so
  // does everything else somebody ATTACHED to a single message: same table, but
  // a different gesture with a different meaning. Showing them here listed one
  // thing twice and — worse — deleting the panel row deleted the reference off
  // the message, which is exactly what the operator hit. `post_id === null` is the
  // whole distinction: pinned to the CHANNEL, or attached to a MESSAGE.
  const pinned = resources.filter((r) => r.kind !== "image" && r.post_id === null);
  // Notes start folded (22-B feedback round, d14: "passt, aber soll eingeklappt
  // sein, mit expand funktion"). A pasted note can be a paragraph, and three of
  // them would push everything else out of the panel.
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const toggle = (id: number) =>
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const [rescanning, setRescanning] = useState<number | null>(null);

  async function remove(resource: ChannelResource) {
    const question =
      resource.kind === "kb_branch"
        ? `Unpin "${resource.label}"? The assistant will stop being able to search it.`
        : `Unpin "${resource.label}"?`;
    if (!window.confirm(question)) return;
    try {
      await api.delete(`/channels/${channelId}/resources/${resource.id}`);
      onRemoved(resource.id);
    } catch {
      toast("That could not be unpinned.", "error");
    }
  }

  async function rescan(resource: ChannelResource) {
    setRescanning(resource.id);
    try {
      await api.post(`/channels/${channelId}/resources/${resource.id}/rescan`);
      toast("Re-reading the folder. Progress shows here.");
      onRescanned?.();
    } catch {
      toast("That could not be re-scanned.", "error");
    } finally {
      setRescanning(null);
    }
  }

  return (
    <Card className="h-full flex flex-col min-h-0">
      <CardHeader
        title="Pinned"
        subtitle="Context for everyone here, and for the assistant"
        actions={
          writable ? (
            <Button icon="plus" size="sm" onClick={onAdd}>
              Pin
            </Button>
          ) : undefined
        }
      />
      <CardBody className="flex-1 min-h-0 overflow-y-auto space-y-3">
        {loading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : pinned.length === 0 ? (
          <p className="text-sm text-gray-400">
            Nothing pinned yet. What you pin here is what the assistant can read; it has no other
            access to the system.
          </p>
        ) : (
          pinned.map((resource) => {
            const mine = resource.created_by_user_id === user?.id;
            return (
              <div key={resource.id} className="border border-border rounded-lg px-3 py-2">
                <div className="flex items-start gap-2">
                  <span aria-hidden className="text-sm flex-shrink-0">
                    <Icon name={KIND_ICONS[resource.kind] ?? "paperclip"} />
                  </span>
                  <div className="min-w-0 flex-1">
                    <ResourceLink resource={resource} onPreviewKb={onPreviewKb} />
                    <p className="text-xs text-gray-400 mt-0.5">
                      {resource.kind === "entity"
                        ? entityLabel(resource.entity_type ?? "")
                        : (KIND_LABELS[resource.kind] ?? "Note")}
                      {resource.kind === "kb_branch" && ` · ${indexSummary(resource)}`}
                    </p>
                  </div>
                  {(mine || canModerate) && writable && (
                    <Button
                      size="sm"
                      variant="danger-ghost"
                      onClick={() => remove(resource)}
                      aria-label={`Unpin ${resource.label}`}
                    >
                      <Icon name="close" inline />
                    </Button>
                  )}
                </div>
                {resource.kind === "kb_branch" && (
                  <div className="mt-1.5 space-y-1">
                    {resource.index_error && (
                      <p className="text-xs text-red-700">{resource.index_error}</p>
                    )}
                    {writable && (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="px-0"
                        disabled={rescanning === resource.id}
                        onClick={() => rescan(resource)}
                      >
                        {rescanning === resource.id ? "Re-reading…" : "Re-scan"}
                      </Button>
                    )}
                    {/* Said plainly because the button cannot do what its name
                        suggests to someone who thinks in OneDrive: the ERP reads
                        the copy on the box, and that copy is refreshed by the
                        nightly sync. */}
                    <p className="text-xs text-gray-400">
                      Reads the copy on the server. OneDrive syncs to it once a day.
                    </p>
                  </div>
                )}
                {resource.kind === "link" && (
                  <p className="text-xs text-gray-400 mt-1">
                    The assistant sees this link but cannot read what is behind it.
                  </p>
                )}
                {resource.kind === "note" && resource.body && (
                  <div className="mt-1.5">
                    {expanded.has(resource.id) ? (
                      <div className="text-sm">
                        <Markdown>{resource.body}</Markdown>
                      </div>
                    ) : (
                      <p className="text-sm text-gray-500 line-clamp-2">{resource.body}</p>
                    )}
                    <Button
                      size="sm"
                      variant="ghost"
                      className="mt-0.5 px-0"
                      aria-expanded={expanded.has(resource.id)}
                      onClick={() => toggle(resource.id)}
                    >
                      {expanded.has(resource.id) ? "Show less" : "Show more"}
                    </Button>
                  </div>
                )}
              </div>
            );
          })
        )}
      </CardBody>
    </Card>
  );
}
