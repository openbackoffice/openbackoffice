import { useEffect, useMemo, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel, ChannelPost, ChannelResource } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import TenantBadge from "@/components/TenantBadge";
import Icon from "@/components/Icon";
import ChannelList from "@/components/collaboration/ChannelList";
import ChannelStream from "@/components/collaboration/ChannelStream";
import ResourcePanel from "@/components/collaboration/ResourcePanel";
import AddResourceModal, { type PickableKind } from "@/components/collaboration/AddResourceModal";
import ChannelFormModal from "@/components/collaboration/ChannelFormModal";
import MembersModal from "@/components/collaboration/MembersModal";
import KbFilePreview from "@/components/knowledge/KbFilePreview";
import { entityHref, entityLabel } from "@/lib/collaborationFormat";
import { useIsMobile } from "@/lib/useIsMobile";
import { useStepBack } from "@/lib/useStepBack";
import { useVisualViewport } from "@/lib/useVisualViewport";
import { Badge, Button, EmptyState, ICON_BUTTON, Modal, OverflowMenu, PageHeader, Sheet, cx, TOUCH_HIT } from "@/components/ui";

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
  const [showPinned, setShowPinned] = useState(false);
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

  const location = useLocation();
  const stepBack = useStepBack();
  const streamBox = useVisualViewport(isMobile && selectedId !== null);

  // On a phone list → channel is a step in the history, so the back gesture
  // returns to the list instead of leaving Streams (MOB-MAIL, same as Mail).
  // Between channels, and on a desktop where both are on screen, it is not.
  function select(id: number | null) {
    const isStep = isMobile && id !== null && selectedId === null;
    setDescriptionOpen(false);
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (id === null) next.delete("channel");
        else next.set("channel", String(id));
        return next;
      },
      isStep ? { state: { fromList: true } } : { replace: true, state: location.state },
    );
  }

  function backToList() {
    if ((location.state as { fromList?: boolean } | null)?.fromList) stepBack(() => select(null));
    else select(null);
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

  const channelTitle = channel && (
    <>
      <span aria-hidden className="text-gray-400">
        {channel.is_private ? <Icon name="lock" inline /> : "# "}
      </span>
      {channel.name}
    </>
  );

  const pinned = channel !== null && (
    <ResourcePanel
      channelId={channel.id}
      resources={resources}
      loading={resourcesLoading}
      writable={channel.archived_at === null}
      canModerate={canModerate}
      onAdd={() => {
        setShowPinned(false);
        setPending({ kind: "note", label: "", body: "", postId: null });
      }}
      onPreviewKb={(path) => {
        setShowPinned(false);
        setKbPreview(path);
      }}
      onRemoved={(id) =>
        queryClient.setQueryData<ChannelResource[]>(["channel-resources", channel.id], (current) =>
          (current ?? []).filter((row) => row.id !== id),
        )
      }
      onRescanned={() => queryClient.invalidateQueries({ queryKey: ["channel-resources", channel.id] })}
    />
  );

  return (
    <div className="flex flex-col gap-4 h-full min-h-0">
      {/* "Streams" since the 22-B feedback round. The sidebar, the widget and
          the help page were all renamed then; this title was missed, so the
          menu entry and the page it opened disagreed. The module KEY stays
          `collaboration` — renaming that would rewrite every stored permission
          row to change a label. */}
      <PageHeader
        title="Streams"
        // Quiet: channels are made once and written in every day.
        actions={<Button icon="plus" onClick={() => setShowForm("create")}>New channel</Button>}
      />

      {/* One screen at a time below md, same as Mail: the channel list, and over
          it the stream once you pick one. The list stays mounted, so it keeps its
          scroll position and its unread marks. The stream covers the page header
          too (MOB-MAIL): with it, the channel's own header and the composer, the
          messages were left with a third of a phone. */}
      <div className="flex gap-4 flex-1 min-h-0">
        {/* LEFT — channels (the whole screen below md) */}
        <div className="flex flex-col min-h-0 w-full md:w-[24%] md:min-w-56">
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
          role={isMobile ? "dialog" : undefined}
          aria-modal={isMobile ? true : undefined}
          aria-label={isMobile ? "Channel" : undefined}
          className={
            isMobile
              ? cx(
                  "fixed-screen z-30 bg-surface !m-0 px-3 pt-1.5 pb-[max(0.375rem,var(--safe-b))] flex flex-col",
                  // A surface behind it that stays full size: iOS reports a
                  // keyboard that closes only when it is gone, and the list
                  // would show through until then.
                  "before:content-[''] before:fixed before:inset-0 before:-z-10 before:bg-surface",
                  selectedId === null && "hidden",
                )
              : "flex-1 min-w-0 flex flex-col min-h-0 border-l border-border pl-4"
          }
          // The composer sits at the bottom, so this screen has to end where the
          // keyboard begins.
          style={
            isMobile && streamBox
              ? { top: streamBox.top, height: streamBox.height, bottom: "auto" }
              : undefined
          }
        >
          {isMobile && channel === null && (
            <button type="button" onClick={backToList} aria-label="Back to all channels" className={ICON_BUTTON}>
              <Icon name="back" className="h-5 w-5" />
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
              <div className="flex items-start justify-between gap-1 pb-1.5 md:pb-3 border-b border-border">
                {isMobile && (
                  <button
                    type="button"
                    onClick={backToList}
                    aria-label="Back to all channels"
                    className={ICON_BUTTON}
                  >
                    <Icon name="back" className="h-5 w-5" />
                  </button>
                )}
                <div className="min-w-0 max-md:flex-1">
                  {/* One line on a phone, and everything ABOUT the channel one
                      tap behind its name (MOB-MAIL): name, badge and purpose
                      took 105px, and with the keyboard up that was all the room
                      the messages had. */}
                  <h2 className="text-base md:text-lg font-medium text-gray-900 md:break-words">
                    {isMobile ? (
                      <button
                        type="button"
                        onClick={() => setDescriptionOpen((v) => !v)}
                        aria-expanded={descriptionOpen}
                        className={cx("w-full flex items-center gap-1 text-left", TOUCH_HIT)}
                      >
                        <span className={descriptionOpen ? "min-w-0 break-words" : "truncate"}>{channelTitle}</span>
                        <Icon name={descriptionOpen ? "up" : "down"} className="h-4 w-4 flex-shrink-0 text-gray-500" />
                      </button>
                    ) : (
                      channelTitle
                    )}
                  </h2>
                  <div className={cx("flex items-center gap-2 flex-wrap mt-1", isMobile && !descriptionOpen && "hidden")}>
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
                  {channel.description && (!isMobile || descriptionOpen) && (
                    <p className="text-sm text-gray-500 mt-1 break-words">{channel.description}</p>
                  )}
                </div>
                {/* The stream IS the content here; everything in this row is about
                    the channel rather than in it. So it is one "⋯" at every width,
                    and beside it the only part somebody opens while reading. */}
                {/* ICON_BUTTON and not a word: from 2xl on the panel itself is there. */}
                <button
                  type="button"
                  onClick={() => setShowPinned(true)}
                  aria-label={`Pinned, ${resources.length}`}
                  title="Pinned in this channel"
                  className={cx(ICON_BUTTON, "2xl:hidden gap-1")}
                >
                  <Icon name="pin" className="h-5 w-5" />
                  {resources.length > 0 && <span className="text-xs tabular-nums">{resources.length}</span>}
                </button>
                <OverflowMenu
                  label="Channel actions"
                  quiet
                  items={[
                    { label: "Members", onSelect: () => setShowMembers(true) },
                    { label: channel.pinned ? "Unpin from the top" : "Pin to the top", onSelect: () => togglePin(channel) },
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
              </div>

              <div className="flex-1 min-h-0 md:pt-2">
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
          // From 2xl. On a 1366 laptop it took as much room as the messages, which
          // were left with 160 pixels of text, for a panel that is usually empty.
          <div className="hidden 2xl:flex w-[26%] min-w-72 flex-col min-h-0">{pinned}</div>
        )}
      </div>

      {showPinned && pinned &&
        (isMobile ? (
          <Sheet title="Pinned" onClose={() => setShowPinned(false)}>{pinned}</Sheet>
        ) : (
          <Modal title="Pinned" onClose={() => setShowPinned(false)}>{pinned}</Modal>
        ))}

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
