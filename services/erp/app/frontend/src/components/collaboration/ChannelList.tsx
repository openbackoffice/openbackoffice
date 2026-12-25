import { shortCompanyName } from "@/lib/tenantFormat";
import { useState } from "react";
import type { Channel } from "@/lib/types";
import { Badge, Button, EmptyState, Input } from "@/components/ui";

// The left column of the collaboration workspace (Session 22-B).
//
// Grouping mirrors D131 rather than flattening it: a global channel spans both
// companies and a company channel does not, and that difference decides who can
// read what. A single alphabetical list would have hidden the one property of a
// channel that actually matters before you type in it.

/** Global channels lead: they are the ones everybody in the list can read, so
 *  they are also the ones a newcomer should meet first. */
const GLOBAL_GROUP = "__global__";

/** Order inside a group (22-B feedback round, d3).
 *
 *  Pinned first, then anything unread, then by recency. the operator asked for two
 *  things that pull in the same direction: "wo die neuesten message sind,
 *  zuoberst" and "user soll sich auch einen channel anpinnen können". Pinning
 *  wins over unread on purpose — a pin is a standing decision, unread is a
 *  passing state, and a pinned channel that keeps jumping around defeats the
 *  point of pinning it. */
function byPriority(a: Channel, b: Channel): number {
  if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
  const aUnread = a.unread_count > 0;
  const bUnread = b.unread_count > 0;
  if (aUnread !== bUnread) return aUnread ? -1 : 1;
  return (b.last_post_at ?? b.created_at).localeCompare(a.last_post_at ?? a.created_at);
}

function groupChannels(channels: Channel[]): { key: string; label: string; rows: Channel[] }[] {
  const groups = new Map<string, { key: string; label: string; rows: Channel[] }>();
  for (const channel of channels) {
    const key = channel.tenant_id === null ? GLOBAL_GROUP : String(channel.tenant_id);
    const label = channel.tenant_id === null
      ? "Both companies"
      // The list's own label rather than TenantBadge: this is a section
      // heading, not a mark next to a name, and the legal suffix would wrap.
      : shortCompanyName(channel.tenant_name ?? "Company");
    if (!groups.has(key)) groups.set(key, { key, label, rows: [] });
    groups.get(key)!.rows.push(channel);
  }
  const ordered = [...groups.values()];
  for (const group of ordered) group.rows.sort(byPriority);
  ordered.sort((a, b) => {
    if (a.key === GLOBAL_GROUP) return -1;
    if (b.key === GLOBAL_GROUP) return 1;
    return a.label.localeCompare(b.label);
  });
  return ordered;
}

function ChannelRow({
  channel,
  active,
  onSelect,
  onTogglePin,
}: {
  channel: Channel;
  active: boolean;
  onSelect: () => void;
  onTogglePin: () => void;
}) {
  return (
    // The row is a button with a second button beside it rather than inside it:
    // nesting one interactive element in another is invalid and the inner click
    // would also select the channel.
    <div
      className={`group flex items-start gap-1 rounded-lg pr-1 transition-colors ${
        active ? "bg-accent-50" : "hover:bg-gray-100"
      }`}
    >
      <button
        type="button"
        onClick={onSelect}
        aria-current={active ? "true" : undefined}
        className={`flex-1 min-w-0 text-left rounded-lg px-2.5 py-2 ${
          active ? "text-accent-700" : "text-gray-700"
        } focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500`}
      >
        <span className="flex items-center gap-1.5 min-w-0">
          <span aria-hidden className="text-gray-400 flex-shrink-0">
            {channel.is_private ? "🔒" : "#"}
          </span>
          <span className={`truncate text-sm ${channel.unread_count > 0 ? "font-semibold" : ""}`}>
            {channel.name}
          </span>
          {channel.muted && (
            <span title="Muted" aria-label="Muted" className="text-xs text-gray-400 flex-shrink-0">
              🔕
            </span>
          )}
          {channel.unread_count > 0 && (
            <span className="ml-auto flex-shrink-0 text-xs font-semibold bg-accent-fill text-accent-fg rounded-full px-1.5 py-0.5 leading-none">
              {channel.unread_count}
            </span>
          )}
        </span>
        {channel.description && (
          <span className="block truncate text-xs text-gray-400 mt-0.5">{channel.description}</span>
        )}
      </button>
      <button
        type="button"
        onClick={onTogglePin}
        title={channel.pinned ? "Unpin from the top" : "Pin to the top"}
        aria-label={channel.pinned ? `Unpin ${channel.name}` : `Pin ${channel.name}`}
        aria-pressed={channel.pinned}
        // Below md it is always visible and a full tap target: `group-hover`
        // has no meaning on a touch screen, so the unpinned star was both
        // invisible and 23x15 there. Above md it keeps the hover reveal, which
        // is what stops every row carrying a star it does not need.
        className={`mt-2 flex-shrink-0 rounded px-1 text-xs leading-none transition-opacity focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 max-md:min-h-[44px] max-md:min-w-[44px] max-md:flex max-md:items-center max-md:justify-center ${
          channel.pinned
            ? "text-accent-600"
            : "text-gray-400 md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100"
        }`}
      >
        {channel.pinned ? "★" : "☆"}
      </button>
    </div>
  );
}

export default function ChannelList({
  channels,
  archived,
  selectedId,
  loading,
  onSelect,
  onCreate,
  onTogglePin,
}: {
  channels: Channel[];
  /** Archived channels are fetched together with the live ones and separated
   *  here, so opening the section costs no request and holds no second cursor. */
  archived: Channel[];
  selectedId: number | null;
  loading: boolean;
  onSelect: (id: number) => void;
  onCreate: () => void;
  onTogglePin: (channel: Channel) => void;
}) {
  const [search, setSearch] = useState("");
  const [showArchived, setShowArchived] = useState(false);

  const needle = search.trim().toLowerCase();
  const match = (channel: Channel) =>
    needle === "" ||
    channel.name.toLowerCase().includes(needle) ||
    (channel.description ?? "").toLowerCase().includes(needle);

  const groups = groupChannels(channels.filter(match));
  const archivedMatches = archived.filter(match);

  return (
    <div className="flex flex-col h-full min-h-0 gap-2">
      <div className="flex items-center gap-2">
        <Input
          fluid
          dense
          className="flex-1 min-w-0"
          placeholder="Search channels"
          aria-label="Search channels"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <Button size="sm" variant="primary" onClick={onCreate}>
          + New
        </Button>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto -mx-1 px-1">
        {loading ? (
          <p className="text-sm text-gray-400 px-2 py-4">Loading channels…</p>
        ) : groups.length === 0 && archivedMatches.length === 0 ? (
          <EmptyState
            title={needle ? "No channel matches that." : "No channels yet."}
            hint={
              needle
                ? undefined
                : "A channel is a conversation that stands next to the data it is about."
            }
            action={needle ? undefined : <Button variant="primary" onClick={onCreate}>Create the first channel</Button>}
          />
        ) : (
          <div className="space-y-4">
            {groups.map((group) => (
              <div key={group.key}>
                <p className="text-xs font-medium uppercase tracking-wider text-gray-500 px-2.5 mb-1">
                  {group.label}
                </p>
                <div className="space-y-0.5">
                  {group.rows.map((channel) => (
                    <ChannelRow
                      key={channel.id}
                      channel={channel}
                      active={channel.id === selectedId}
                      onSelect={() => onSelect(channel.id)}
                      onTogglePin={() => onTogglePin(channel)}
                    />
                  ))}
                </div>
              </div>
            ))}

            {archivedMatches.length > 0 && (
              <div>
                <button
                  type="button"
                  onClick={() => setShowArchived((v) => !v)}
                  aria-expanded={showArchived}
                  className="w-full flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium uppercase tracking-wider text-gray-500 hover:text-gray-800 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                >
                  <span aria-hidden>{showArchived ? "▾" : "▸"}</span>
                  Archived
                  <Badge className="ml-auto normal-case tracking-normal">{archivedMatches.length}</Badge>
                </button>
                {showArchived && (
                  <div className="space-y-0.5 mt-1">
                    {archivedMatches.map((channel) => (
                      <ChannelRow
                        key={channel.id}
                        channel={channel}
                        active={channel.id === selectedId}
                        onSelect={() => onSelect(channel.id)}
                        onTogglePin={() => onTogglePin(channel)}
                      />
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
