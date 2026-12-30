import { shortCompanyName } from "@/lib/tenantFormat";
import { useState } from "react";
import type { Channel } from "@/lib/types";
import Icon, { type IconName } from "@/components/Icon";
import { Button, EmptyState, Input, REVEAL_ON_HOVER, SELECTED, SkeletonRows, cx } from "@/components/ui";
import { relativeTime } from "@/lib/collaborationFormat";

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
      className={cx(
        "group relative flex items-center transition-colors md:rounded-lg",
        active ? SELECTED : "hover:bg-card-raised",
      )}
    >
      <button
        type="button"
        onClick={onSelect}
        aria-current={active ? "true" : undefined}
        className="min-h-[60px] min-w-0 flex-1 px-4 py-2 text-left focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent-500 md:min-h-0 md:rounded-lg md:px-2.5"
      >
        <span className="flex min-w-0 items-center gap-1.5">
          <span
            className={cx(
              "truncate text-base md:text-sm",
              active ? "font-medium" : channel.unread_count > 0 ? "font-semibold text-gray-900" : "font-medium text-gray-900 md:text-gray-700",
            )}
          >
            {channel.name}
          </span>
          {channel.is_private && <Mark icon="lock" label="Private" />}
          {channel.muted && <Mark icon="bell" label="Muted" off />}
          {channel.pinned && <Mark icon="pin" label="Pinned" />}
          <span className="ml-auto flex flex-shrink-0 items-center gap-2 pl-2">
            {channel.last_post_at && (
              <span className="text-xs text-gray-500 md:hidden">{relativeTime(channel.last_post_at)}</span>
            )}
            {channel.unread_count > 0 && (
              <span
                aria-label={`${channel.unread_count} unread`}
                className="min-w-5 rounded-full bg-accent-fill px-1.5 text-center text-xs font-semibold leading-5 text-accent-fg"
              >
                {channel.unread_count}
              </span>
            )}
          </span>
        </span>
        {channel.description && (
          <span className="block truncate text-sm text-gray-500 md:text-xs">{channel.description}</span>
        )}
      </button>
      {/* With a mouse, over the end of the row. On a phone the pin is in the
          channel's own ⋯: a star on every row was a second thing to hit. */}
      <button
        type="button"
        onClick={onTogglePin}
        title={channel.pinned ? "Unpin from the top" : "Pin to the top"}
        aria-label={channel.pinned ? `Unpin ${channel.name}` : `Pin ${channel.name}`}
        aria-pressed={channel.pinned}
        className={cx(
          "absolute right-1 top-1/2 hidden h-7 w-7 -translate-y-1/2 items-center justify-center rounded-md bg-card-raised text-gray-500 hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 md:flex",
          REVEAL_ON_HOVER,
        )}
      >
        <Icon name="pin" className="h-4 w-4" />
      </button>
    </div>
  );
}

/** A property of the channel, small and behind its name. */
function Mark({ icon, label, off }: { icon: IconName; label: string; off?: boolean }) {
  return (
    <span title={label} aria-label={label} role="img" className="relative flex-shrink-0 text-gray-500">
      <Icon name={icon} className="h-3.5 w-3.5" />
      {off && <span aria-hidden className="absolute left-1/2 top-0 h-full w-px rotate-45 bg-current" />}
    </span>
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
      {/* Below eight channels the list is its own search. */}
      {(channels.length + archived.length > 7 || search) && (
        <Input
          fluid
          className="w-full flex-shrink-0 md:h-8"
          type="search"
          placeholder="Search channels"
          aria-label="Search channels"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      )}

      <div className="flex-1 min-h-0 overflow-y-auto max-md:-mx-4 md:-mx-1 md:px-1">
        {loading ? (
          <SkeletonRows rows={6} className="" />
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
                <p className="mb-1 px-4 text-sm font-medium text-gray-500 md:px-2.5 md:text-xs">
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
                  className="flex min-h-11 w-full items-center gap-1.5 px-4 text-sm font-medium text-gray-500 md:min-h-8 md:px-2.5 md:text-xs hover:text-gray-800 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                >
                  <Icon name={showArchived ? "down" : "next"} className="h-3.5 w-3.5" />
                  Archived
                  <span className="tabular-nums">{archivedMatches.length}</span>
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
