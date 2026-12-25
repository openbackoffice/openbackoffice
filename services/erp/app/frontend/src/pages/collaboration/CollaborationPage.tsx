import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel, ChannelPost, ChannelResource } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import TenantBadge from "@/components/TenantBadge";
import ChannelList from "@/components/collaboration/ChannelList";
import ChannelStream from "@/components/collaboration/ChannelStream";
import ResourcePanel from "@/components/collaboration/ResourcePanel";
import AddResourceModal, { type PickableKind } from "@/components/collaboration/AddResourceModal";
import ChannelFormModal from "@/components/collaboration/ChannelFormModal";
import MembersModal from "@/components/collaboration/MembersModal";
import KbFilePreview from "@/components/knowledge/KbFilePreview";
import { entityHref, entityLabel } from "@/lib/collaborationFormat";
import { useIsMobile } from "@/lib/useIsMobile";
import { Badge, Button, EmptyState, OverflowMenu, PageHeader, cx } from "@/components/ui";

// The collaboration workspace (Session 22-B): channels on the left, the stream
// in the middle, what the channel has been given on the right. Three columns
// like /mail, and for the same reason — switching channels must not cost a page
// change, and the pinned panel has to stay in view while you read.
//
// Selection lives in the URL (`?channel=`), so a channel is a link. That is the
// project rule, and it is also what lets a post in another module point here.

interface PendingResource {
  kind: PickableKind;
  label: string;
  body: string;
  postId: number | null;
}

export default function CollaborationPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();
  const { user } = useAuth();

  const selectedId = searchParams.get("channel") ? Number(searchParams.get("channel")) : null;
  const [showForm, setShowForm] = useState<"create" | "edit" | null>(null);
  const [showMembers, setShowMembers] = useState(false);
  // Collapsed by default on a phone, and reset per channel below — an expanded
  // description carried over to the next channel reads as that channel's.
  const [descriptionOpen, setDescriptionOpen] = useState(false);
  const [pending, setPending] = useState<PendingResource | null>(null);
  // A pinned knowledge file opens HERE, not on /knowledge (22-B feedback
  // round): reading it is part of the conversation, so it must not cost the
  // conversation.
  const [kbPreview, setKbPreview] = useState<string | null>(null);

  // One request feeds the list, the archived section AND the sidebar badge —
  // the nav badge uses this exact query key on purpose.
  const { data: liveChannels = [], isLoading } = useQuery<Channel[]>({
    queryKey: ["channels", false],
    queryFn: () => api.get("/channels").then((r) => r.data),
    refetchInterval: 60_000,
    staleTime: 20_000,
  });
  const { data: allChannels = [] } = useQuery<Channel[]>({
    queryKey: ["channels", true],
    queryFn: () => api.get("/channels", { params: { include_archived: true } }).then((r) => r.data),
    staleTime: 60_000,
  });

  const archived = useMemo(
    () => allChannels.filter((channel) => channel.archived_at !== null),
    [allChannels],
  );

  const listed = useMemo(
    () => [...liveChannels, ...archived].find((channel) => channel.id === selectedId) ?? null,
    [liveChannels, archived, selectedId],
  );

  // Only fires for a channel the list did not contain — a deep link into a
  // private channel, or one that has since been deleted. The distinction
  // matters: 403 means "it exists and you may not read it", which is a
  // different sentence from "not found" and must not be collapsed into one.
  const { error: directError, data: direct } = useQuery<Channel>({
    queryKey: ["channel", selectedId],
    queryFn: () => api.get(`/channels/${selectedId}`).then((r) => r.data),
    enabled: selectedId !== null && listed === null,
    retry: false,
  });

  const channel = listed ?? direct ?? null;
  const deniedStatus = (directError as { response?: { status?: number } } | null)?.response?.status ?? null;

  // Resources travel with the channel, so they are a query of their own rather
  // than part of the stream's state — the panel must survive a stream reload.
  const { data: resources = [], isLoading: resourcesLoading } = useQuery<ChannelResource[]>({
    queryKey: ["channel-resources", selectedId],
    queryFn: () => api.get(`/channels/${selectedId}/resources`).then((r) => r.data),
    enabled: channel !== null,
    // Indexing a pinned folder runs in the background and can take minutes on a
    // big one, so the panel polls WHILE it is working and stops when it is not.
    // A fixed interval would poll a settled panel forever for nothing.
    refetchInterval: (query) =>
      (query.state.data ?? []).some(
        (row) => row.index_state === "pending" || row.index_state === "indexing",
      )
        ? 4_000
        : false,
  });

  // Land on something rather than an empty middle column — but NOT on a phone.
  // Below md the two columns are one (D156), so "nothing selected" is what
  // shows the channel list at all; auto-selecting there would mean the list
  // could never be reached, and Back would bounce straight into a channel
  // again. The empty middle column this guards against does not exist on a
  // screen that shows one column at a time.
  const isMobile = useIsMobile();
  useEffect(() => {
    if (!isMobile && selectedId === null && liveChannels.length > 0) {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set("channel", String(liveChannels[0].id));
          return next;
        },
        { replace: true },
      );
    }
  }, [isMobile, selectedId, liveChannels, setSearchParams]);

  function select(id: number | null) {
    setDescriptionOpen(false);
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (id === null) next.delete("channel");
        else next.set("channel", String(id));
        return next;
      },
      { replace: true },
    );
  }

  function refreshChannels() {
    queryClient.invalidateQueries({ queryKey: ["channels"] });
  }

  const canModerate =
    channel !== null &&
    (channel.membership_role === "admin" ||
      user?.role === "admin" ||
      channel.created_by_user_id === user?.id);

  async function togglePin(target: Channel) {
    try {
      await api.put(`/channels/${target.id}/membership`, { pinned: !target.pinned });
      refreshChannels();
    } catch {
      toast("That could not be pinned.", "error");
    }
  }

  async function toggleMute() {
    if (!channel) return;
    try {
      await api.put(`/channels/${channel.id}/membership`, { muted: !channel.muted });
      refreshChannels();
      toast(channel.muted ? "Channel unmuted." : "Channel muted.");
    } catch {
      toast("That could not be changed.", "error");
    }
  }

  async function toggleArchive() {
    if (!channel) return;
    const archiving = channel.archived_at === null;
    if (
      archiving &&
      !window.confirm(
        "Archive this channel? It stays readable and can be re-opened; nothing is deleted.",
      )
    ) {
      return;
    }
    try {
      await api.put(`/channels/${channel.id}`, { archived: archiving });
      refreshChannels();
      toast(archiving ? "Channel archived." : "Channel re-opened.");
    } catch {
      toast("That could not be changed.", "error");
    }
  }

  const anchorHref =
    channel?.context_type && channel.context_ref !== null
      ? entityHref(channel.context_type, channel.context_ref)
      : null;

  return (
    <div className="flex flex-col gap-4 h-full min-h-0">
      {/* "Streams" since the 22-B feedback round. The sidebar, the widget and
          the help page were all renamed then; this title was missed, so the
          menu entry and the page it opened disagreed. The module KEY stays
          `collaboration` — renaming that would rewrite every stored permission
          row to change a label. */}
      <PageHeader title="Streams" />

      {/* One column below md (D156), same as Mail: the channel list until you
          pick one, the stream once you have. Hidden rather than unmounted so
          the list keeps its scroll position and its unread marks. */}
      <div className="flex gap-4 flex-1 min-h-0">
        {/* LEFT — channels (the whole screen below md) */}
        <div
          className={cx(
            "flex flex-col min-h-0 w-full md:w-[24%] md:min-w-56",
            selectedId !== null && "max-md:hidden",
          )}
        >
          <ChannelList
            channels={liveChannels}
            archived={archived}
            selectedId={selectedId}
            loading={isLoading}
            onSelect={select}
            onCreate={() => setShowForm("create")}
            onTogglePin={togglePin}
          />
        </div>

        {/* MIDDLE — the stream */}
        <div
          className={cx(
            "flex-1 min-w-0 flex flex-col min-h-0 md:border-l md:border-border md:pl-4",
            selectedId === null && "max-md:hidden",
          )}
        >
          {selectedId !== null && (
            <button
              type="button"
              onClick={() => select(null)}
              className="md:hidden self-start mb-2 -ml-1 inline-flex items-center gap-1 min-h-[44px] px-2 text-sm text-gray-500 hover:text-gray-900"
            >
              <span aria-hidden>←</span> All channels
            </button>
          )}
          {channel === null ? (
            deniedStatus === 403 ? (
              <EmptyState
                title="This channel is private."
                hint="It exists, and you are not a member. Ask someone in it to add you."
              />
            ) : deniedStatus ? (
              <EmptyState
                title="That channel is not available."
                hint="It may have been removed, or it belongs to a company you do not hold."
              />
            ) : liveChannels.length === 0 && !isLoading ? (
              <EmptyState
                title="No channels yet."
                hint="Start one for a booking, an invoice, or anything the three of you keep discussing in passing."
                action={
                  <Button variant="primary" onClick={() => setShowForm("create")}>
                    New channel
                  </Button>
                }
              />
            ) : (
              <div className="h-full flex items-center justify-center text-sm text-gray-400">
                Pick a channel.
              </div>
            )
          ) : (
            <>
              <div className="flex items-start justify-between gap-3 flex-wrap pb-3 border-b border-border">
                <div className="min-w-0">
                  <h2 className="text-lg font-medium text-gray-900 break-words">
                    <span aria-hidden className="text-gray-400">
                      {channel.is_private ? "🔒 " : "# "}
                    </span>
                    {channel.name}
                  </h2>
                  <div className="flex items-center gap-2 flex-wrap mt-1">
                    {channel.tenant_id === null ? (
                      <Badge>Both companies</Badge>
                    ) : (
                      <TenantBadge tenantId={channel.tenant_id} short />
                    )}
                    {channel.is_private && <Badge tone="warning">Private</Badge>}
                    {channel.archived_at !== null && <Badge>Archived</Badge>}
                    {channel.muted && <Badge>Muted</Badge>}
                    {channel.context_type && channel.context_ref !== null && (
                      <span className="text-xs text-gray-500">
                        About{" "}
                        {anchorHref ? (
                          <Link
                            to={anchorHref}
                            className="text-accent-600 underline hover:text-accent-900"
                          >
                            {entityLabel(channel.context_type)} #{channel.context_ref}
                          </Link>
                        ) : (
                          `${entityLabel(channel.context_type)} #${channel.context_ref}`
                        )}
                      </span>
                    )}
                  </div>
                  {/* Below md the description collapses to one line behind a
                      tap (D160's sibling finding). It is genuinely useful —
                      it says what a channel is FOR — but a three-line purpose
                      statement above the first message is a paragraph of
                      chrome on a 375px screen. Clamped, not removed: hiding it
                      outright would make a channel someone else named
                      unreadable. */}
                  {channel.description && (
                    isMobile ? (
                      <button
                        type="button"
                        onClick={() => setDescriptionOpen((v) => !v)}
                        aria-expanded={descriptionOpen}
                        className="mt-1 w-full flex items-start gap-1 text-left text-sm text-gray-500"
                      >
                        <span className={cx("break-words", !descriptionOpen && "line-clamp-1")}>
                          {channel.description}
                        </span>
                        <span aria-hidden className="text-gray-400 shrink-0">
                          {descriptionOpen ? "▴" : "▾"}
                        </span>
                      </button>
                    ) : (
                      <p className="text-sm text-gray-500 mt-1 break-words">{channel.description}</p>
                    )
                  )}
                </div>
                {/* Four buttons on the desktop, one "⋯" on a phone. The stream
                    IS the content here; everything in this row is about the
                    channel rather than in it. Two branches rather than one
                    element that changes shape — the menu owns open state, and
                    rendering both behind display utilities would mount two. */}
                {isMobile ? (
                  <OverflowMenu
                    label="Channel actions"
                    items={[
                      { label: "Members", onSelect: () => setShowMembers(true) },
                      { label: channel.muted ? "Unmute" : "Mute", onSelect: toggleMute },
                      ...(canModerate
                        ? [
                            { label: "Settings", onSelect: () => setShowForm("edit") },
                            {
                              label: channel.archived_at === null ? "Archive" : "Re-open",
                              onSelect: toggleArchive,
                            },
                          ]
                        : []),
                    ]}
                  />
                ) : (
                  <div className="flex items-center gap-1.5 flex-wrap justify-end">
                    <Button size="sm" onClick={() => setShowMembers(true)}>
                      Members
                    </Button>
                    <Button size="sm" variant="ghost" onClick={toggleMute}>
                      {channel.muted ? "Unmute" : "Mute"}
                    </Button>
                    {canModerate && (
                      <>
                        <Button size="sm" variant="ghost" onClick={() => setShowForm("edit")}>
                          Settings
                        </Button>
                        <Button size="sm" variant="ghost" onClick={toggleArchive}>
                          {channel.archived_at === null ? "Archive" : "Re-open"}
                        </Button>
                      </>
                    )}
                  </div>
                )}
              </div>

              <div className="flex-1 min-h-0 pt-2">
                <ChannelStream
                  key={channel.id}
                  channel={channel}
                  canModerate={canModerate}
                  onPinPost={(post: ChannelPost) =>
                    setPending({
                      kind: "note",
                      label: "",
                      body: post.body_md ?? "",
                      postId: post.id,
                    })
                  }
                />
              </div>
            </>
          )}
        </div>

        {/* RIGHT — pinned resources */}
        {channel !== null && (
          <div className="hidden xl:flex w-[26%] min-w-72 flex-col min-h-0">
            <ResourcePanel
              channelId={channel.id}
              resources={resources}
              loading={resourcesLoading}
              writable={channel.archived_at === null}
              canModerate={canModerate}
              onAdd={() => setPending({ kind: "note", label: "", body: "", postId: null })}
              onPreviewKb={setKbPreview}
              onRemoved={(id) =>
                queryClient.setQueryData<ChannelResource[]>(
                  ["channel-resources", channel.id],
                  (current) => (current ?? []).filter((row) => row.id !== id),
                )
              }
              onRescanned={() =>
                queryClient.invalidateQueries({
                  queryKey: ["channel-resources", channel.id],
                })
              }
            />
          </div>
        )}
      </div>

      {showForm && (
        <ChannelFormModal
          channel={showForm === "edit" ? channel : null}
          onClose={() => setShowForm(null)}
          onManageMembers={() => {
            setShowForm(null);
            setShowMembers(true);
          }}
          onSaved={(saved) => {
            refreshChannels();
            select(saved.id);
          }}
        />
      )}

      {kbPreview && (
        <KbFilePreview
          path={kbPreview}
          onClose={() => setKbPreview(null)}
          onNavigate={setKbPreview}
        />
      )}

      {showMembers && channel && (
        <MembersModal
          channel={channel}
          onClose={() => setShowMembers(false)}
          onLeft={() => {
            refreshChannels();
            // A private channel becomes unreadable the moment you leave it, so
            // the selection has to go with it rather than turning into a 403.
            if (channel.is_private) select(null);
          }}
        />
      )}

      {pending && channel && (
        <AddResourceModal
          channelId={channel.id}
          initialKind={pending.kind}
          initialLabel={pending.label}
          initialBody={pending.body}
          postId={pending.postId}
          onClose={() => setPending(null)}
          onAdded={(resource) =>
            queryClient.setQueryData<ChannelResource[]>(
              ["channel-resources", channel.id],
              (current) => [resource, ...(current ?? [])],
            )
          }
        />
      )}
    </div>
  );
}
