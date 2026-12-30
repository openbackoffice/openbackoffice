import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import AssetThumb from "@/components/marketing/AssetThumb";
import { api } from "@/lib/api";
import { businessTimeLabel, formatDateTime } from "@/lib/datetime";
import { SEND_GRACE_HOURS, sendState } from "@/lib/contentSchedule";
import { stripMarkers } from "@/lib/galleryMarkers";
import { useToast } from "@/components/Toast";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";
import MarketingNav from "@/components/marketing/MarketingNav";
import SearchField from "@/components/marketing/SearchField";
import InboxView from "@/components/marketing/InboxView";
import type {
  ContentAsset,
  ContentAssetList,
  ContentChannel,
  ContentItem,
  ContentItemList,
} from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  EmptyState,
  Eyebrow,
  FilePicker,
  FilterSheet,
  PageHeader,
  PageState,
  Segmented,
  Select,
  TOUCH_TARGET,
  cx,
} from "@/components/ui";

/** The content catalogue — what went out, and what is reusable (Session SO-1).
 *
 *  SO-0 measured why this screen exists: over 90 days ten rounds reached
 *  Facebook, Instagram and X, exactly one post in that window came from a human
 *  hand rather than the bot, and the only record of any of it was a log file on
 *  the box. the operator named the two gaps himself — "historie: was ging wann raus"
 *  and "ein art katalog … sachen von früher wiederverwenden". This screen is
 *  those two, in that order.
 *
 *  ⚠️ **This said "Read only, and that is the session boundary rather than an
 *  omission" until SO-2 Teil A, and the gate it named was dissolved with a
 *  reason worth keeping: SO-1 could not move the posting frequency it was
 *  measured against, because SO-1 only ever read.** Composing and scheduling
 *  arrived in Teil A, and since Teil C a scheduled draft actually goes out — the
 *  bot fetches what is due, posts it, and reports back.
 *
 *  So the Drafts view answers two questions now, not one: what is coming up,
 *  and what became of the last things that were due. The second half matters
 *  more than it looks — a draft that has been out (or failed) leaves the drafts
 *  list by construction, and without the "Recently sent" section below it would
 *  simply vanish from the only screen anyone was watching.
 *
 *  WHERE IT SITS
 *  -------------
 *  `/marketing/content`, a SECTION of Marketing reached through `MarketingNav`
 *  — the operator’s feedback round settled that ("Content soll ein Punkt innerhalb von
 *  marketing werden, nicht ein separates menu-item"). It briefly had a sidebar
 *  entry of its own; one entry is the honest rendering, because both halves are
 *  the same permission and cannot be granted apart.
 *
 *  Inside it, `Segmented` for the two VIEWS. Those are not links: "what went
 *  out" and "what have we got" are two readings of the same material, and the
 *  second is useless without the first as context.
 *
 *  A GRID, NOT A LIST
 *  ------------------
 *  the operator asked for tiles ("mit kachel-artiger raster-ansicht") and the material
 *  agrees: what went out is visual, so the picture is how a person recognises a
 *  post and the caption is only the reminder. Same grid as the Library below, on
 *  purpose — a different shape for each would make them feel like two features.
 *
 *  ⚠️ **`deleted` is shown, not hidden.** SO-0 found eight published posts that
 *  had been removed with nothing anywhere noticing. A catalogue that quietly
 *  dropped them would reproduce exactly the blind spot it was built to close.
 *
 *  FOUR VIEWS SINCE BLOG-1, AND ONE OF THEM TOOK ROWS OFF THIS SCREEN
 *  ------------------------------------------------------------------
 *  ⚠️ **Raw material used to be listed under "What went out"**, with a
 *  "Material · Never published" badge on it — a catalogue of published work
 *  carrying things that were never published, because the backend defined that
 *  view as the NEGATION of the drafts view and `kind='idea'` fell through it.
 *  Material has the Inbox now (`components/marketing/InboxView.tsx`), so the
 *  type filter here no longer offers it: an option that can only ever return
 *  nothing is worse than no option.
 */

type View = "timeline" | "inbox" | "drafts" | "library";

const VIEWS: View[] = ["timeline", "inbox", "drafts", "library"];

const CHANNEL_LABEL: Record<ContentChannel, string> = {
  facebook: "Facebook",
  instagram: "Instagram",
  x: "X",
  website: "Website",
  // Rows written before tenant B-WEB-1 that could not be matched to a slug.
  wordpress: "WordPress (old)",
  magazine: "Magazine",
};

const KIND_LABEL: Record<string, string> = {
  social: "Social",
  blog: "Blog",
  idea: "Material",
  newsletter: "Newsletter",
  // XE-1: one of our tweets answering somebody else's, recorded by the import.
  reply: "Reply",
  // INTERVIEW-1: an article written from a recorded interview.
  interview: "Interview",
};

/** "13 Aug 2026", in business time and in English.
 *
 *  ⚠️ Caught in the browser, not by the suite, and it was TWO bugs stacked into
 *  one line. The first version was `toLocaleDateString(undefined, …)`, which
 *  renders in the viewer's locale — the page came up reading "17. Aug. 2026"
 *  and "26. Juli 2026". German UI strings are a bug in this project, not a
 *  preference (CLAUDE.md), and `undefined` hands that decision to whoever is
 *  looking.
 *
 *  The second was worse because it would have looked fine: `occurred_at` is
 *  naive UTC with no zone suffix, and `new Date()` reads such a string as LOCAL
 *  time. `lib/datetime.ts` exists for exactly this and states the reasoning —
 *  a post made at 01:30 SAST is stored as 23:30 the previous day, and the
 *  un-zoned reading would file it under the wrong date in a catalogue whose
 *  whole job is saying when something went out.
 */
function formatDate(iso: string): string {
  return formatDateTime(iso, { day: "2-digit", month: "short", year: "numeric" });
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** The catalogue tile, with this screen's wording and its own answer to
 *  `controls`. The shared component is [AssetThumb]; see there for why a video
 *  needs both the `#t=0.1` seek and the badge. */
function Thumb({ asset, className }: { asset: ContentAsset; className?: string }) {
  return (
    <AssetThumb
      asset={asset}
      className={className}
      controls={true}
      altFallback="Catalogue image without a description"
    />
  );
}

/** One publication as a channel badge, linked to the live post where there is one.
 *
 *  ⚠️ **The fall-through used to be `success`, and SO-2 Teil A had to change
 *  that before it added a state.** The chain tested the values it knew and
 *  painted everything else green — so a `planned` row, which means "not
 *  anywhere yet", would have arrived looking exactly like "published". An
 *  unknown state must never be able to claim the most reassuring colour on the
 *  screen, so the default is now neutral and each meaning names itself.
 */
function ChannelBadge({ pub }: { pub: ContentItem["publications"][number] }) {
  const gone = pub.status === "deleted";
  const label = CHANNEL_LABEL[pub.channel] ?? pub.channel;
  const TONES: Record<string, "danger" | "warning" | "neutral" | "success" | "accent"> = {
    published: "success",
    deleted: "danger",
    failed: "warning",
    draft: "neutral",
    // Distinct from both: not an error, not out either. Accent is the colour
    // this app uses for "something is set up and pending".
    planned: "accent",
  };
  const tone = TONES[pub.status] ?? "neutral";
  const TITLES: Record<string, string> = {
    deleted: "The channel no longer returns this post — it was removed after publishing",
    draft: "Written but not published yet",
    planned: "Scheduled for this channel, not sent yet",
  };
  const badge = (
    <Badge tone={tone} title={TITLES[pub.status] ?? pub.error ?? undefined}>
      {label}
      {gone && " · removed"}
      {pub.status === "draft" && " · draft"}
      {pub.status === "planned" && " · planned"}
    </Badge>
  );
  // A removed post has no page left to open, so it is not a link.
  //
  // `TOUCH_TARGET` because these ARE links and a 25px pill is not a thumb
  // target — measured at 375px, where the whole row sat at 25px high. It only
  // applies below `md`; on a desktop the badges keep their own height.
  return pub.permalink && !gone ? (
    <a
      href={pub.permalink}
      target="_blank"
      rel="noreferrer"
      className={cx(
        TOUCH_TARGET,
        "inline-flex items-center rounded focus:outline-none focus:ring-2 focus:ring-accent-500",
      )}
    >
      {badge}
    </a>
  ) : (
    badge
  );
}

/** One catalogue entry as a TILE (the operator, SO-1-B: "mit kachel-artiger
 *  raster-ansicht").
 *
 *  A grid rather than a list of full-width cards, because what went out is
 *  visual: the picture is how a person recognises a post, and the caption is the
 *  reminder. The first asset fills the tile; the rest are a count, since four
 *  thumbnails at tile size are four things too small to read.
 *
 *  ⚠️ The tile is deliberately NOT a link to a detail page. There is no detail
 *  page in SO-1, and the useful destination is the post itself — so the channel
 *  badges are the links and each one goes where it says.
 *
 *  ⚠️ **"Use again" arrived in SO-2 Teil D** (the operator: "library ist noch nicht
 *  wirklich nutzbar (bspw. re-use this item, oder edit / clone and use)"). It
 *  writes a NEW draft and never touches this entry — the catalogue is the
 *  record, and a record that gets edited when somebody reuses it stops being
 *  one. The copy carries text and pictures; channels and time stay empty,
 *  because those are decisions about one sending rather than properties of the
 *  material.
 */
function ItemTile({
  item,
  onUseAgain,
  busy,
}: {
  item: ContentItem;
  onUseAgain: (id: number) => void;
  busy: boolean;
}) {
  const cover = item.assets[0];
  const extra = item.assets.length - 1;
  // ⚠️ Markers stripped: a pulled article whose oldest material carried
  // pictures but no caption starts with one, and this card would then be
  // headed `[gallery:93]` (BLOG-3).
  const heading = item.title ?? stripMarkers(item.body).split("\n")[0] ?? "";

  return (
    <Card className="overflow-hidden">
      {cover ? (
        <div className="relative">
          <Thumb asset={cover} className="w-full h-40" />
          {extra > 0 && (
            <span className="absolute bottom-1 right-1 rounded bg-bg/80 px-1.5 py-0.5 text-xs text-gray-700">
              +{extra}
            </span>
          )}
        </div>
      ) : (
        // A text-only post still needs a tile of the same height, or the grid
        // develops holes and the eye reads them as missing data.
        <div className="h-40 flex items-center justify-center bg-card-raised border-b border-border px-3">
          <p className="text-sm text-gray-500 line-clamp-4 text-center">{heading}</p>
        </div>
      )}

      <CardBody className="space-y-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone={item.kind === "idea" ? "neutral" : "accent"}>
            {KIND_LABEL[item.kind] ?? item.kind}
          </Badge>
          <span className="text-xs text-gray-400">{formatDate(item.occurred_at)}</span>
          {item.status === "partial" && (
            <Badge tone="warning" title="Reached some channels but not all">
              Partial
            </Badge>
          )}
        </div>

        {cover && heading && (
          <p className="text-sm text-gray-500 line-clamp-3">{heading}</p>
        )}
        {item.kind === "idea" && (
          <p className="text-xs text-gray-400">Never published</p>
        )}

        {item.publications.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            {item.publications.map((pub) => (
              <ChannelBadge key={pub.id} pub={pub} />
            ))}
          </div>
        )}

        <div className="pt-1">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => onUseAgain(item.id)}
            disabled={busy}
          >
            Use again
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}

/** One draft as a row: what it says, where it is going, and when.
 *
 *  A LIST rather than the tile grid above, and the difference is the point.
 *  The catalogue is browsed by picture — that is how a person recognises a post
 *  they made. A draft is worked on, and what matters about it is the TIME and
 *  whether it is complete; a 160px thumbnail says neither.
 */
function DraftRow({ item }: { item: ContentItem }) {
  // ⚠️ Markers stripped: a pulled article whose oldest material carried
  // pictures but no caption starts with one, and this card would then be
  // headed `[gallery:93]` (BLOG-3).
  const heading = item.title ?? stripMarkers(item.body).split("\n")[0] ?? "";
  const cover = item.assets[0];
  // ⚠️ **Three states since SO-2 Teil C, and the third is not cosmetic.** In
  // Teil A "overdue" was shown and nothing else happened, because nothing could
  // send it. Now something can — but only inside a 24-hour window. Past it the
  // bot stops fetching the draft entirely, so painting it "Overdue" like the
  // ones that are still going out would leave a person waiting for a post that
  // is never coming. `sendState` holds the rule and its test writes the
  // boundary values out.
  const state = sendState(item.scheduled_at);

  return (
    <Card>
      <CardBody>
        <Link
          to={`/marketing/content/compose?id=${item.id}`}
          className="flex items-start gap-3 rounded focus:outline-none focus:ring-2 focus:ring-accent-500"
        >
          {cover ? (
            <Thumb asset={cover} className="w-16 h-16 shrink-0" />
          ) : (
            <div className="w-16 h-16 shrink-0 rounded border border-border bg-card-raised" />
          )}
          <div className="min-w-0 flex-1 space-y-1">
            <p className="text-sm text-gray-800 line-clamp-2">
              {heading || "Untitled draft"}
            </p>
            <div className="flex flex-wrap items-center gap-1.5">
              {item.scheduled_at ? (
                <Badge
                  tone={state === "waiting" ? "accent" : state === "too_old" ? "danger" : "warning"}
                  title={
                    state === "too_old"
                      ? `More than ${SEND_GRACE_HOURS} hours late, so it will not be sent automatically any more. Give it a new time.`
                      : state === "overdue"
                        ? "Past its time and still queued — the bot fetches due drafts every few minutes."
                        : undefined
                  }
                >
                  {state === "too_old" ? "Too late to send · " : state === "overdue" ? "Overdue · " : ""}
                  {formatDateTime(item.scheduled_at)} {businessTimeLabel()}
                </Badge>
              ) : (
                <Badge tone="neutral">Not scheduled</Badge>
              )}
              {item.planned_channels.map((channel) => (
                <Badge key={channel} tone="neutral">
                  {CHANNEL_LABEL[channel] ?? channel}
                </Badge>
              ))}
              {/* Instagram only: Facebook posts text (`lib/channelLimits.ts`),
                  and since SOCIAL-VIDEO-1 a video counts as media. */}
              {item.assets.length === 0 && item.planned_channels.includes("instagram") && (
                <Badge
                  tone="warning"
                  title="Instagram will not accept a post without a picture or video"
                >
                  No picture
                </Badge>
              )}
            </div>
          </div>
        </Link>
      </CardBody>
    </Card>
  );
}

/** One entry that left the queue WITHOUT getting all the way out.
 *
 *  ⚠️ **This exists because the drafts list cannot show it.** The two views are
 *  exact negations of one another by construction (`source='manual' AND
 *  status='draft'`, and its inverse), which is what keeps a draft out of "what
 *  went out". The moment the bot reports back, the entry stops being a draft —
 *  so a post that failed on Instagram would DISAPPEAR from the only screen the
 *  person was watching and reappear in a timeline they had no reason to open.
 *
 *  A failure that is merely recorded somewhere is the silence this whole
 *  session exists to end, so the outcome comes back to where the plan was made.
 *
 *  ⚠️ **SO-2 Teil D narrowed WHAT comes back, and the reason came from
 *  the operator’s first real post: "der gepostete artikel liegt immer noch bei
 *  drafts".** He was right about the screen and it was not a bug — the query
 *  asked for the last ten manual entries whatever became of them, so a post
 *  that went out perfectly sat in the drafts view looking unfinished. The
 *  section's own docstring said why it exists (a FAILED channel must not
 *  vanish), and a success is not that case: it belongs in the timeline and
 *  nowhere else. So the filter is now `partial` or `failed`, and it runs in the
 *  database rather than on the ten rows that came back — otherwise an older
 *  failure hides behind ten successes.
 */
function SentRow({
  item,
  onReopen,
  busy,
}: {
  item: ContentItem;
  onReopen: (id: number) => void;
  busy: boolean;
}) {
  // ⚠️ Markers stripped: a pulled article whose oldest material carried
  // pictures but no caption starts with one, and this card would then be
  // headed `[gallery:93]` (BLOG-3).
  const heading = item.title ?? stripMarkers(item.body).split("\n")[0] ?? "";
  const failures = item.publications.filter((pub) => pub.status === "failed");

  return (
    <Card>
      <CardBody>
        <div className="flex items-start gap-3">
          {item.assets[0] ? (
            <Thumb asset={item.assets[0]} className="w-12 h-12 shrink-0" />
          ) : (
            <div className="w-12 h-12 shrink-0 rounded border border-border bg-card-raised" />
          )}
          <div className="min-w-0 flex-1 space-y-1">
            <p className="text-sm text-gray-800 line-clamp-1">{heading || "Untitled"}</p>
            <div className="flex flex-wrap items-center gap-1.5">
              {item.status === "partial" && (
                <Badge tone="warning" title="Reached some channels but not all">
                  Partial
                </Badge>
              )}
              {item.status === "failed" && (
                <Badge tone="danger" title="No channel accepted it">
                  Failed
                </Badge>
              )}
              {item.publications.map((pub) => (
                <ChannelBadge key={pub.id} pub={pub} />
              ))}
            </div>
            {/* The reason in FULL, not only in a tooltip. A hover title is
                unreachable on a phone, and "IG braucht ein Bild" is the one
                sentence that tells somebody what to do next. */}
            {failures.map((pub) => (
              <p key={pub.id} className="text-xs text-warning-600">
                {CHANNEL_LABEL[pub.channel] ?? pub.channel}: {pub.error ?? "no reason recorded"}
              </p>
            ))}
            {/* ⚠️ `failed` only (2026-10-19, after an outage left two rounds
                here with nothing to press). A round that reached NO channel is
                no record of anything, so the same entry goes back to the drafts.
                A `partial` one did reach a channel and stays the record — its
                way out is "Use again" in What went out. */}
            {item.status === "failed" && (
              <div className="pt-1">
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => onReopen(item.id)}
                  disabled={busy}
                >
                  Plan again
                </Button>
              </div>
            )}
          </div>
        </div>
      </CardBody>
    </Card>
  );
}

/** The drafts view: unscheduled and scheduled kept apart, soonest first.
 *
 *  Two lists rather than one, because the two are read for different reasons:
 *  "what is going out and when" is a plan, "what am I still writing" is a pile.
 *  One list sorted by a mostly-empty column would put the pile in an arbitrary
 *  order and call it a schedule.
 *
 *  Three sections since SO-2 Teil C: the third is what became of the last ones,
 *  and `SentRow` above says why it has to be here rather than in the timeline.
 */
function DraftsView({
  data,
  sent,
  loading,
  error,
  onRetry,
  search,
  onSearch,
  onReopen,
  reopening,
}: {
  data?: ContentItemList;
  sent?: ContentItemList;
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  search: string;
  onSearch: (value: string) => void;
  onReopen: (id: number) => void;
  reopening: boolean;
}) {
  if (loading) return <p className="text-sm text-gray-500">Loading the drafts…</p>;
  if (error) {
    return (
      <EmptyState
        title="The drafts could not be loaded."
        action={<Button onClick={onRetry}>Try again</Button>}
      />
    );
  }

  const all = data?.items ?? [];
  const scheduled = all.filter((item) => item.scheduled_at);
  const open = all.filter((item) => !item.scheduled_at);
  const recent = sent?.items ?? [];

  return (
    <>
      <div className="flex flex-wrap items-end gap-2">
        <SearchField
          value={search}
          onSearch={onSearch}
          placeholder="Search drafts"
          ariaLabel="Search the drafts"
        />
      </div>

      {all.length === 0 && recent.length === 0 ? (
        <EmptyState
          title={search ? "No draft matches that." : "No drafts yet."}
          hint={
            search
              ? undefined
              : "New draft opens the composer. Anything written there survives a restart, which is the whole point."
          }
        />
      ) : (
        <div className="space-y-4">
          {scheduled.length > 0 && (
            <section className="space-y-2">
              <Eyebrow>Scheduled</Eyebrow>
              <div className="space-y-2">
                {scheduled.map((item) => (
                  <DraftRow key={item.id} item={item} />
                ))}
              </div>
            </section>
          )}
          {open.length > 0 && (
            <section className="space-y-2">
              <Eyebrow>Not scheduled</Eyebrow>
              <div className="space-y-2">
                {open.map((item) => (
                  <DraftRow key={item.id} item={item} />
                ))}
              </div>
            </section>
          )}
          {recent.length > 0 && (
            <section className="space-y-2">
              <Eyebrow>Needs attention</Eyebrow>
              {/* ⚠️ "some channels but not all" was the first wording and it
                  covers `partial` only — a `failed` round reached NONE, and it
                  shows here too. A heading that describes half of what is under
                  it is the small version of the same problem this section was
                  narrowed to fix. */}
              <p className="text-xs text-gray-400">
                Rounds that did not reach every channel. A channel is never
                retried by itself. A round that reached none can be planned
                again; one that reached some is reused from What went out.
              </p>
              <div className="space-y-2">
                {recent.map((item) => (
                  <SentRow
                    key={item.id}
                    item={item}
                    onReopen={onReopen}
                    busy={reopening}
                  />
                ))}
              </div>
            </section>
          )}

          {/* Where the successful ones went. Without this line the drafts view
              simply loses a post at the moment it succeeds, and "did that go
              out?" has no answer on the screen it was planned from. */}
          <p className="text-xs text-gray-400">
            A round that reached every channel moves to What went out.
          </p>
        </div>
      )}
    </>
  );
}

export default function ContentPage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  // The inbox owns its own query (it needs two), so it reports its count up
  // rather than having this component fetch the same list a second time. A
  // header that says "42 entries" over a screen showing nine is worse than a
  // header saying nothing — the reader believes the number.
  const [inboxTotal, setInboxTotal] = useState<number | undefined>(undefined);

  // ⚠️ **The library had no way IN** (the operator, 2026-09-10: "marketing-content-add
  // a file: nicht verfuegbar"). Assets could only arrive two ways: the bot's
  // importer, or the composer, where an upload attaches itself to the draft
  // being written. Neither helps somebody who just wants a file in the
  // catalogue — a logo, say — and the endpoint for it (`POST /content/assets`)
  // has existed since SO-1. Only the control was missing.
  const [pendingAsset, setPendingAsset] = useState<File | null>(null);
  const [uploadingAsset, setUploadingAsset] = useState(false);

  async function uploadAsset() {
    if (!pendingAsset) return;
    setUploadingAsset(true);
    try {
      const form = new FormData();
      form.append("file", pendingAsset);
      await api.post("/content/assets", form);
      queryClient.invalidateQueries({ queryKey: ["content-assets"] });
      setPendingAsset(null);
      toast("Added to the library.", "success");
    } catch (error: unknown) {
      // The server's own reason where there is one: "image is 22 MB, cap is
      // 15 MB" tells somebody what to do, "Upload failed" does not.
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response
        ?.data?.detail;
      toast(typeof detail === "string" ? detail : "Upload failed.", "error");
    } finally {
      setUploadingAsset(false);
    }
  }

  // ⚠️ **The view moved out of component state and into the URL in SO-2 Teil A**,
  // and that is not tidying. The composer is a route of its own now, so "open a
  // draft, press back" has to land on the DRAFTS view rather than on the
  // catalogue — and `useState` cannot survive a navigation. The filters were
  // already here for the same reason.
  const rawView = params.get("view");
  const view: View = VIEWS.includes(rawView as View) ? (rawView as View) : "timeline";

  // Filters live in the URL (CLAUDE.md), so a filtered catalogue is a link
  // somebody can send rather than a state only they can see.
  const search = params.get("search") ?? "";
  const kind = params.get("kind") ?? "";
  const channel = params.get("channel") ?? "";
  const assetKind = params.get("asset") ?? "";
  const unused = params.get("unused") ?? "";

  const setParam = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };

  const items = useQuery({
    queryKey: ["content-items", search, kind, channel],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams();
      if (search) query.set("search", search);
      if (kind) query.set("kind", kind);
      if (channel) query.set("channel", channel);
      const { data } = await api.get<ContentItemList>(`/content/items?${query}`);
      return data;
    },
  });

  // A query of its own rather than a flag on the one above: the two views ask
  // different questions and neither should refetch when the other's filters
  // change.
  const drafts = useQuery({
    queryKey: ["content-items", "drafts", search],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams({ drafts: "true", limit: "200" });
      if (search) query.set("search", search);
      const { data } = await api.get<ContentItemList>(`/content/items?${query}`);
      return data;
    },
    enabled: view === "drafts",
  });

  // What became of the drafts that already went. `source=manual` is the whole
  // filter: these are the entries written HERE, as opposed to the ones the
  // collection run reconstructed from the channels, and only the first kind was
  // ever planned on this screen. Ten of them, newest first — this is a "did
  // that work?" glance, not a second timeline.
  const sent = useQuery({
    queryKey: ["content-items", "attention", search],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams({ source: "manual", limit: "10" });
      // ⚠️ **The status filter is in the QUERY, not applied to the result**,
      // and that is the whole of the operator’s finding. Fetching the last ten manual
      // entries and keeping the failed ones in the browser misses a failure
      // sitting behind ten successful posts — which is precisely the case this
      // section exists for. `status` takes several values since SO-2 Teil D so
      // the `LIMIT 10` can run after the condition rather than before it.
      query.append("status", "partial");
      query.append("status", "failed");
      if (search) query.set("search", search);
      const { data } = await api.get<ContentItemList>(`/content/items?${query}`);
      return data;
    },
    enabled: view === "drafts",
  });

  const clone = useMutation({
    mutationFn: async (itemId: number) => {
      const { data } = await api.post<ContentItem>(`/content/items/${itemId}/clone`);
      return data;
    },
    onSuccess: (item) => {
      queryClient.invalidateQueries({ queryKey: ["content-items"] });
      // Straight into the composer on the COPY. The point of the button is to
      // keep writing, and landing back on the catalogue would mean hunting the
      // new draft in a list of drafts that all look alike.
      navigate(`/marketing/content/compose?id=${item.id}`);
      toast("Copied into a new draft. Pick channels and a time.", "success");
    },
    onError: () => toast("That entry could not be copied.", "error"),
  });

  // The same entry back to the drafts, for a round that reached no channel.
  // Straight into the composer for the same reason as "Use again": the next
  // thing to do is pick a time, and the old one is gone on purpose.
  const reopen = useMutation({
    mutationFn: async (itemId: number) => {
      const { data } = await api.post<ContentItem>(`/content/items/${itemId}/reopen`);
      return data;
    },
    onSuccess: (item) => {
      queryClient.invalidateQueries({ queryKey: ["content-items"] });
      navigate(`/marketing/content/compose?id=${item.id}`);
      toast("Back in the drafts. Pick a new time.", "success");
    },
    onError: () => toast("That round could not be planned again.", "error"),
  });

  const assets = useQuery({
    queryKey: ["content-assets", search, assetKind, unused],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams();
      if (search) query.set("search", search);
      if (assetKind) query.set("kind", assetKind);
      if (unused) query.set("unused", unused);
      const { data } = await api.get<ContentAssetList>(`/content/assets?${query}`);
      return data;
    },
    enabled: view === "library",
  });

  const pull = useMutation({
    mutationFn: async () => {
      const { data } = await api.post<Record<string, unknown>>("/content/pull");
      return data;
    },
    onSuccess: (report) => {
      queryClient.invalidateQueries({ queryKey: ["content-items"] });
      queryClient.invalidateQueries({ queryKey: ["content-assets"] });
      if (report.skipped) {
        // The honest message. On production the credentials are still a
        // Handgriff, and "nothing happened" without a reason is the kind of
        // silence that gets diagnosed as a bug three weeks later.
        toast(
          report.skipped === "not configured"
            ? "No channel credentials are configured yet, so there was nothing to collect."
            : `Skipped: ${String(report.skipped)}`,
          // There are two toast kinds, success and error, and neither fits a
          // run that correctly did nothing. `success` is the lesser lie: the
          // message carries the meaning, and colouring "not set up yet" as a
          // failure would send someone looking for a bug that is not there.
          "success",
        );
        return;
      }
      const created = Number(report.items_created ?? 0);
      const seen = Number(report.publications_seen ?? 0);
      toast(
        created > 0
          ? `${created} new ${created === 1 ? "entry" : "entries"} collected.`
          : `Nothing new. ${seen} ${seen === 1 ? "publication" : "publications"} confirmed.`,
        "success",
      );
    },
    onError: () => toast("The collection run failed.", "error"),
  });

  // "Marketing" in every state, matching the loaded page and the sidebar. It
  // said "Content" while loading and "Marketing" once loaded, so the heading
  // changed under the reader — small, but it is the kind of flicker that makes
  // a screen feel unfinished.
  if (items.isLoading) return <PageState title="Marketing" state="loading" />;
  if (items.isError) {
    return (
      <PageState
        title="Marketing"
        state="error"
        message="The catalogue could not be loaded."
        action={<Button onClick={() => items.refetch()}>Try again</Button>}
      />
    );
  }

  const list = items.data?.items ?? [];
  const filtered = Boolean(search || kind || channel);

  return (
    <div className="space-y-4">
      {/* Title "Marketing", not "Content": this is a SECTION of that module and
          the sub-nav below says which one — the shape every other multi-screen
          module uses (Rentals, Staff, POS). */}
      <PageHeader
        title="Marketing"
        scope={<ActiveCompanySwitcher />}
        // The count has to follow the VIEW. It read `items.total` in every tab,
        // so the drafts list said "0 entries" with two drafts visible underneath
        // it — a number that contradicts the screen it sits on is worse than no
        // number, because the reader believes the number.
        subtitle={
          view === "inbox"
            ? inboxTotal === 1
              ? "1 piece of material waiting"
              : `${inboxTotal ?? 0} pieces of material waiting`
            : view === "drafts"
              ? drafts.data?.total === 1
                ? "1 draft"
                : `${drafts.data?.total ?? 0} drafts`
              : items.data?.total === 1
                ? "1 entry"
                : `${items.data?.total ?? 0} entries`
        }
        actions={
          <>
            <Button onClick={() => pull.mutate()} disabled={pull.isPending}>
              {pull.isPending ? "Collecting…" : "Collect now"}
            </Button>
            <Link to="/marketing/content/compose">
              <Button variant="primary" icon="plus">New draft</Button>
            </Link>
          </>
        }
      />
      <MarketingNav />

      {/* A line of its own: beside the module's tabs the two read as one. */}
      <div>
      <Segmented<View>
        size="sm"
        value={view}
        onChange={(next) => setParam("view", next === "timeline" ? "" : next)}
        ariaLabel="Catalogue view"
        options={[
          { value: "timeline", label: "What went out" },
          // Second, not first: the default stays "what went out" so nobody's
          // muscle memory moves, but the pipeline reads left to right from here
          // — material becomes a draft becomes a record.
          { value: "inbox", label: "Inbox" },
          { value: "drafts", label: "Drafts" },
          { value: "library", label: "Library" },
        ]}
      />
      </div>

      {view === "timeline" ? (
        <>
          <div className="flex flex-wrap items-end gap-2">
            <SearchField
              value={search}
              onSearch={(value) => setParam("search", value)}
              placeholder="Search text"
              ariaLabel="Search the catalogue"
            />
            <FilterSheet activeCount={[kind, channel].filter(Boolean).length}>
            <Select
              dense
              value={kind}
              onChange={(e) => setParam("kind", e.target.value)}
              aria-label="Filter by type"
            >
              <option value="">All types</option>
              <option value="social">Social</option>
              <option value="blog">Blog</option>
              <option value="reply">Reply</option>
              <option value="interview">Interview</option>
              {/* No "Material" since BLOG-1 — it has the Inbox now, and this
                  view cannot return a single row of it.

                  No "Newsletter" either, and for the same reason rather than an
                  oversight (BLOG-4): this select filters the TIMELINE, which is
                  `~is_material & ~written_here`. A newsletter entry is written
                  here and stays a draft — the campaign it becomes lives in
                  `newsletter_campaigns`, and nothing ever moves the content row
                  to `published`. The option would be a filter that is always
                  empty, which reads as a bug in the data. Newsletters are on
                  the Drafts tab, with a "Newsletter" badge. */}
            </Select>
            <Select
              dense
              value={channel}
              onChange={(e) => setParam("channel", e.target.value)}
              aria-label="Filter by channel"
            >
              <option value="">All channels</option>
              <option value="facebook">Facebook</option>
              <option value="instagram">Instagram</option>
              <option value="x">X</option>
              <option value="website">Website</option>
            </Select>
            </FilterSheet>
          </div>

          {list.length === 0 ? (
            <EmptyState
              title={filtered ? "Nothing matches those filters." : "The catalogue is empty."}
              hint={
                filtered
                  ? undefined
                  : "Collect now reads back what was published on Facebook, Instagram, X and the blog."
              }
            />
          ) : (
            // Same grid as the Library below it, on purpose: the two views
            // answer different questions about the same material, and a
            // different shape for each would make them feel like two features.
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
              {list.map((item) => (
                <ItemTile
                  key={item.id}
                  item={item}
                  onUseAgain={(id) => clone.mutate(id)}
                  busy={clone.isPending}
                />
              ))}
            </div>
          )}
        </>
      ) : view === "inbox" ? (
        // The search box lives inside the view, like the drafts one: the four
        // lists search different things and a single field above them would
        // claim to search all of it.
        <InboxView
          search={search}
          onSearch={(value) => setParam("search", value)}
          onCount={setInboxTotal}
        />
      ) : view === "drafts" ? (
        <DraftsView
          data={drafts.data}
          sent={sent.data}
          loading={drafts.isLoading}
          error={drafts.isError}
          onRetry={() => drafts.refetch()}
          search={search}
          onSearch={(value) => setParam("search", value)}
          onReopen={(id) => reopen.mutate(id)}
          reopening={reopen.isPending}
        />
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-2">
            <SearchField
          value={search}
          onSearch={(value) => setParam("search", value)}
          placeholder="Search descriptions"
          ariaLabel="Search the library"
        />
            <Select
              dense
              value={assetKind}
              onChange={(e) => setParam("asset", e.target.value)}
              aria-label="Filter by media type"
            >
              <option value="">Images and video</option>
              <option value="image">Images</option>
              <option value="video">Video</option>
            </Select>
            <Select
              dense
              value={unused}
              onChange={(e) => setParam("unused", e.target.value)}
              aria-label="Filter by use"
            >
              <option value="">Used and unused</option>
              <option value="false">Used somewhere</option>
              <option value="true">Never used</option>
            </Select>
          </div>

          {/* The way INTO the library. `FilePicker` and never a bare
              `<input type="file">`: the native control labels itself in the
              operating system's language and cannot be translated. */}
          <div className="flex flex-wrap items-center gap-2">
            <FilePicker
              file={pendingAsset}
              onChange={setPendingAsset}
              accept="image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm"
              buttonLabel="Add a file…"
              emptyLabel="No new file chosen"
              disabled={uploadingAsset}
            />
            {pendingAsset && (
              <Button size="sm" onClick={uploadAsset} disabled={uploadingAsset}>
                {uploadingAsset ? "Uploading…" : "Upload"}
              </Button>
            )}
          </div>

          {assets.isLoading ? (
            <p className="text-sm text-gray-500">Loading the library…</p>
          ) : (assets.data?.assets.length ?? 0) === 0 ? (
            <EmptyState title="Nothing in the library yet." />
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
              {assets.data?.assets.map((asset) => (
                <Card key={asset.id}>
                  <CardBody className="space-y-2">
                    <Thumb asset={asset} className="w-full h-32" />
                    <p className="text-xs text-gray-400 line-clamp-2">
                      {asset.alt_text ?? "No description"}
                    </p>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={asset.use_count > 0 ? "success" : "neutral"}>
                        {asset.use_count === 0
                          ? "Unused"
                          : `Used ${asset.use_count}×`}
                      </Badge>
                      <span className="text-xs text-gray-400">
                        {formatBytes(asset.byte_size)}
                      </span>
                    </div>
                  </CardBody>
                </Card>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
