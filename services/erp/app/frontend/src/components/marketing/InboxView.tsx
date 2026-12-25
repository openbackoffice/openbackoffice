import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import AssetThumb from "@/components/marketing/AssetThumb";
import SearchField from "@/components/marketing/SearchField";
import { api } from "@/lib/api";
import {
  businessTimeLabel,
  apiToBusinessLocal,
  businessLocalToApi,
  formatDateTime,
} from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import type { ContentAsset, ContentItem, ContentItemList } from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  EmptyState,
  Eyebrow,
  Input,
  Modal,
  Select,
  Textarea,
  TOUCH_TARGET,
  cx,
} from "@/components/ui";

/** The blog inbox — the stage before the composer (Session BLOG-1).
 *
 *  WHAT THIS SCREEN IS FOR
 *  -----------------------
 *  The bot collects raw material under `~/knowledge/blog-inbox/` — a caption, a
 *  date and some pictures per folder — and the importer pulls it in as
 *  `kind='idea'`. Nine of those had been sitting in the database since June with
 *  no way to touch them: not sortable, not editable, not discardable. The
 *  composer was meant to turn them into text without anybody having said which
 *  of them are the same afternoon twice, which are dead, and in what order the
 *  story runs.
 *
 *  So this screen answers four questions, and the operator’s scope sync (2026-08-27)
 *  settled each of them:
 *
 *    * **what is here** — tiles, oldest first
 *    * **what does it really say** — the text is editable in place. ⚠️ ONE text
 *      field, not a separate notes column: *"dort kann ich reinschreiben,
 *      ergänzungen, anekdoten, anpassungen vornehmen"*. The ERP row is the
 *      working copy; the folder on the box is never touched and keeps the
 *      original caption.
 *    * **in what order** — the DATE is the ordering, and it can be corrected.
 *      Chosen over a drag-and-drop rank column: a second sort key that is only
 *      sometimes filled drifts from the date and nobody can say why a tile sits
 *      where it does.
 *    * **what belongs together, and what is dead** — select tiles, then either
 *      merge them into one or pull them into a new article. Or discard.
 *
 *  ⚠️ **DISCARD IS NOT DELETE, AND THAT IS MEASURED.** The collection job
 *  re-reads the folder every run and recognises material by its folder name, so
 *  a deleted row is recreated within the hour. The row stays and changes state;
 *  `models/content.py` carries the measurement. That is also why the button says
 *  Discard and why there is no delete on this screen at all.
 */

/** The catalogue tile, with this screen's wording and its own answer to
 *  `controls`. The shared component is [AssetThumb]; see there for why a video
 *  needs both the `#t=0.1` seek and the badge. */
function Thumb({ asset, className }: { asset: ContentAsset; className?: string }) {
  return (
    <AssetThumb
      asset={asset}
      className={className}
      controls={true}
      altFallback="Collected picture without a description"
    />
  );
}

/** "13 Aug 2026, 17:30 SAST" — business time, English, never the viewer's locale.
 *
 *  ⚠️ `occurred_at` is naive UTC with no zone suffix; `lib/datetime.ts` exists
 *  because `new Date(s)` reads such a string as LOCAL time and would file a
 *  photo taken at 01:30 SAST under the previous day. */
function formatMoment(iso: string): string {
  return `${formatDateTime(iso, {
    day: "2-digit",
    month: "short",
    year: "numeric",
  })}, ${formatDateTime(iso, { hour: "2-digit", minute: "2-digit" })}`;
}

/** One piece of material, editable where it stands.
 *
 *  A tile rather than a row, because material is recognised by its picture —
 *  the operator’s own framing for the catalogue, and it holds twice as hard here where
 *  the text is a bot-written caption nobody has read yet.
 *
 *  ⚠️ **Editing is local until Save**, not a debounced autosave. Two reasons,
 *  and the second is the real one: the date is the ORDERING, so saving on every
 *  keystroke would make the tile jump out from under the cursor mid-sentence.
 */
function MaterialTile({
  item,
  selected,
  onSelect,
  onSaved,
  busy,
}: {
  item: ContentItem;
  selected: boolean;
  onSelect: (checked: boolean) => void;
  onSaved: () => void;
  busy: boolean;
}) {
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [body, setBody] = useState(item.body);
  const [when, setWhen] = useState(apiToBusinessLocal(item.occurred_at));

  const save = useMutation({
    mutationFn: async () => {
      const { data } = await api.patch<ContentItem>(
        `/content/items/${item.id}`,
        { body, occurred_at: businessLocalToApi(when) },
      );
      return data;
    },
    onSuccess: () => {
      setEditing(false);
      onSaved();
      toast("Saved.", "success");
    },
    onError: () => toast("That could not be saved.", "error"),
  });

  const discard = useMutation({
    mutationFn: async () => {
      const { data } = await api.post<ContentItem>(
        `/content/items/${item.id}/discard`,
      );
      return data;
    },
    onSuccess: () => {
      onSaved();
      toast("Discarded. You can put it back under Handled.", "success");
    },
    onError: () => toast("That could not be discarded.", "error"),
  });

  const cover = item.assets[0];
  const extra = item.assets.length - 1;

  return (
    <Card className={cx("overflow-hidden", selected && "border-accent-500")}>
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
        <div className="h-40 flex items-center justify-center bg-card-raised border-b border-border px-3">
          <p className="text-sm text-gray-500 text-center">No picture</p>
        </div>
      )}

      <CardBody className="space-y-2">
        <label
          className={cx(
            TOUCH_TARGET,
            "flex items-center gap-2 text-xs text-gray-500 cursor-pointer",
          )}
        >
          <input
            type="checkbox"
            checked={selected}
            onChange={(e) => onSelect(e.target.checked)}
            aria-label={`Select the material from ${formatMoment(item.occurred_at)}`}
          />
          Select
        </label>

        {editing ? (
          <div className="space-y-2">
            <Textarea
              value={body}
              onChange={(e) => setBody(e.target.value)}
              rows={5}
              aria-label="What this material says"
            />
            <Input
              type="datetime-local"
              value={when}
              onChange={(e) => setWhen(e.target.value)}
              aria-label={`When this happened (${businessTimeLabel()})`}
            />
            {/* The field is the ordering, so the screen says so rather than
                leaving somebody to work out why a tile moved. */}
            <p className="text-xs text-gray-400">
              This date is the order the inbox is in, in {businessTimeLabel()}.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="primary"
                onClick={() => save.mutate()}
                disabled={save.isPending || !when}
              >
                {save.isPending ? "Saving…" : "Save"}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setBody(item.body);
                  setWhen(apiToBusinessLocal(item.occurred_at));
                  setEditing(false);
                }}
                disabled={save.isPending}
              >
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          <>
            <p className="text-xs text-gray-400">
              {formatMoment(item.occurred_at)}
            </p>
            <p className="text-sm text-gray-700 whitespace-pre-wrap line-clamp-5">
              {item.body || "No text was collected with this."}
            </p>
            <div className="flex flex-wrap gap-2 pt-1">
              {/* ⚠️ **Seeded when the form OPENS, not when the tile mounts**, and
                  the difference is a silent revert. `useState(item.body)` runs
                  once; React then reconciles this tile by `item.id`, so after a
                  merge the instance survives with the PRE-merge text in its
                  state. The tile shows the merged text (view mode reads the
                  prop), Edit would show the old one, and Save would put it
                  back — undoing the merge with no error anywhere.

                  Residual, named rather than hidden: if a merge lands while
                  this form is already open, the form still holds what it was
                  seeded with. Only the operator holds `marketing` today, and he
                  cannot merge and type in the same instant. */}
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  setBody(item.body);
                  setWhen(apiToBusinessLocal(item.occurred_at));
                  setEditing(true);
                }}
              >
                Edit
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => discard.mutate()}
                disabled={discard.isPending || busy}
              >
                {discard.isPending ? "Discarding…" : "Discard"}
              </Button>
            </div>
          </>
        )}
      </CardBody>
    </Card>
  );
}

/** One piece of material that has left the inbox, and what became of it.
 *
 *  A row rather than a tile: this list is consulted ("where did that photo end
 *  up?"), not browsed, and a picture the size of a thumbnail answers neither
 *  half of that question. */
function HandledRow({
  item,
  onRestored,
}: {
  item: ContentItem;
  onRestored: () => void;
}) {
  const toast = useToast();
  const restore = useMutation({
    mutationFn: async () => {
      const { data } = await api.post<ContentItem>(
        `/content/items/${item.id}/restore`,
      );
      return data;
    },
    onSuccess: () => {
      onRestored();
      toast("Back in the inbox.", "success");
    },
    onError: () => toast("That could not be put back.", "error"),
  });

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
            <p className="text-sm text-gray-700 line-clamp-2">
              {item.body || "No text was collected with this."}
            </p>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs text-gray-400">
                {formatMoment(item.occurred_at)}
              </span>
              {item.status === "used" ? (
                <Badge tone="accent" title="Its text and pictures are in another entry">
                  Used
                </Badge>
              ) : (
                <Badge tone="neutral" title="Thrown away, but kept out of the way">
                  Discarded
                </Badge>
              )}
              {/* The link is what earns the column its place: without it there
                  is no way to answer "where did that end up?" once the tile is
                  gone from the inbox. */}
              {item.merged_into_item_id !== null && (
                <Link
                  to={`/marketing/content/compose?id=${item.merged_into_item_id}`}
                  className={cx(
                    TOUCH_TARGET,
                    "inline-flex items-center text-xs text-accent-600 underline rounded",
                    "focus:outline-none focus:ring-2 focus:ring-accent-500",
                  )}
                >
                  Open what it went into
                </Link>
              )}
            </div>
          </div>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => restore.mutate()}
            disabled={restore.isPending}
            // ⚠️ Says what it will DO, not merely that it undoes something. For
            // a `used` piece the text is already in an article, so putting it
            // back really does produce a second copy in front of the writer.
            title={
              item.status === "used"
                ? "Puts it back in the inbox. Its text is also in the entry it went into."
                : "Puts it back in the inbox."
            }
          >
            {restore.isPending ? "…" : "Put back"}
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}

/** The dialog that asks the one question `POST /content/items/combine` needs
 *  answering: which of the selected tiles survives.
 *
 *  Only merge needs it — an article has no survivor, it is a new entry. */
function MergeDialog({
  items,
  onClose,
  onConfirm,
  busy,
}: {
  items: ContentItem[];
  onClose: () => void;
  onConfirm: (keepId: number) => void;
  busy: boolean;
}) {
  const [keepId, setKeepId] = useState(items[0]?.id ?? 0);

  return (
    <Modal
      title="Merge into one"
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => onConfirm(keepId)} disabled={busy}>
            {busy ? "Merging…" : "Merge"}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-gray-500">
          The pictures and the text of the others move onto the one you keep, in
          date order. The others stay under Handled and can be put back.
        </p>
        <label className="block space-y-1">
          <span className="text-sm text-gray-700">Keep</span>
          <Select value={String(keepId)} onChange={(e) => setKeepId(Number(e.target.value))}>
            {items.map((item) => (
              <option key={item.id} value={item.id}>
                {formatMoment(item.occurred_at)} ·{" "}
                {(item.body || "no text").slice(0, 60)}
              </option>
            ))}
          </Select>
        </label>
      </div>
    </Modal>
  );
}

export default function InboxView({
  search,
  onSearch,
  onCount,
}: {
  search: string;
  onSearch: (value: string) => void;
  /** How many pieces are pending, so the page header can say a number that
   *  matches the screen it sits on rather than the timeline's. */
  onCount: (total: number | undefined) => void;
}) {
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<number[]>([]);
  const [showHandled, setShowHandled] = useState(false);
  const [merging, setMerging] = useState(false);

  const pending = useQuery({
    queryKey: ["content-items", "inbox", search],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams({
        inbox: "true",
        status: "draft",
        limit: "200",
      });
      if (search) query.set("search", search);
      const { data } = await api.get<ContentItemList>(`/content/items?${query}`);
      return data;
    },
  });

  // Its own query, only fetched when the section is open: "what did I do with
  // that?" is asked far less often than "what is still here", and the two must
  // not refetch each other.
  const handled = useQuery({
    queryKey: ["content-items", "inbox-handled", search],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams({ inbox: "true", limit: "200" });
      query.append("status", "used");
      query.append("status", "discarded");
      if (search) query.set("search", search);
      const { data } = await api.get<ContentItemList>(`/content/items?${query}`);
      return data;
    },
    enabled: showHandled,
  });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["content-items"] });
  };

  const combine = useMutation({
    mutationFn: async (payload: {
      mode: "merge" | "article" | "newsletter";
      item_ids: number[];
      keep_id?: number;
    }) => {
      const { data } = await api.post<ContentItem>(
        "/content/items/combine",
        payload,
      );
      return data;
    },
    onSuccess: (item, variables) => {
      setSelected([]);
      setMerging(false);
      refresh();
      if (variables.mode === "merge") {
        toast("Merged. The others are under Handled.", "success");
        return;
      }
      // Straight into the composer on the new draft. The point of both buttons
      // is to start writing, and landing back on a list of tiles that have just
      // disappeared answers nothing.
      navigate(`/marketing/content/compose?id=${item.id}`);
      toast(
        variables.mode === "article"
          ? "Pulled into a new article draft."
          : "Pulled into a new newsletter draft.",
        "success",
      );
    },
    onError: () => toast("That could not be combined.", "error"),
  });

  const items = pending.data?.items ?? [];
  const chosen = items.filter((item) => selected.includes(item.id));

  // ⚠️ Reported up in an effect, not during render: setting a parent's state
  // while rendering a child is what React warns about, and the warning is the
  // useful half — it would loop.
  useEffect(() => {
    onCount(pending.data?.total);
  }, [pending.data?.total, onCount]);

  if (pending.isLoading) {
    return <p className="text-sm text-gray-500">Loading the inbox…</p>;
  }
  if (pending.isError) {
    return (
      <EmptyState
        title="The inbox could not be loaded."
        action={<Button onClick={() => pending.refetch()}>Try again</Button>}
      />
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <SearchField
          value={search}
          onSearch={onSearch}
          placeholder="Search material"
          ariaLabel="Search the collected material"
        />
        <Button
          variant="primary"
          size="sm"
          disabled={chosen.length === 0 || combine.isPending}
          onClick={() =>
            combine.mutate({
              mode: "article",
              item_ids: chosen.map((item) => item.id),
            })
          }
        >
          {combine.isPending && !merging
            ? "Working…"
            : `Pull into an article${chosen.length ? ` (${chosen.length})` : ""}`}
        </Button>
        {/* BLOG-4. Secondary rather than primary: the same pile of material can
            become either, and the article is the path the operator walks most. The
            two buttons deliberately look like siblings, because the choice
            between them is the whole feature — the material does not know yet
            which it is. */}
        <Button
          variant="secondary"
          size="sm"
          disabled={chosen.length === 0 || combine.isPending}
          onClick={() =>
            combine.mutate({
              mode: "newsletter",
              item_ids: chosen.map((item) => item.id),
            })
          }
        >
          {`Pull into a newsletter${chosen.length ? ` (${chosen.length})` : ""}`}
        </Button>
        <Button
          variant="secondary"
          size="sm"
          disabled={chosen.length < 2 || combine.isPending}
          onClick={() => setMerging(true)}
          title={
            chosen.length < 2
              ? "Pick at least two tiles that are the same thing"
              : undefined
          }
        >
          Merge duplicates
        </Button>
        {selected.length > 0 && (
          <Button variant="ghost" size="sm" onClick={() => setSelected([])}>
            Clear selection
          </Button>
        )}
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setShowHandled((open) => !open)}
          aria-expanded={showHandled}
        >
          {showHandled ? "Hide handled" : "Show handled"}
        </Button>
      </div>

      {items.length === 0 ? (
        <EmptyState
          title={
            search ? "No material matches that." : "Nothing is waiting here."
          }
          hint={
            search
              ? undefined
              : "Material arrives from the blog inbox on the box. Collect now brings in what is new."
          }
        />
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
          {items.map((item) => (
            <MaterialTile
              key={item.id}
              item={item}
              selected={selected.includes(item.id)}
              busy={combine.isPending}
              onSelect={(checked) =>
                setSelected((current) =>
                  checked
                    ? [...current, item.id]
                    : current.filter((id) => id !== item.id),
                )
              }
              onSaved={refresh}
            />
          ))}
        </div>
      )}

      {/* Where the material goes when it leaves. Said on the screen rather than
          left to be discovered, because a tile that vanishes on Discard with no
          word about where it went is the silence this module keeps paying for. */}
      <p className="text-xs text-gray-400">
        Material that is used or discarded leaves this list and stays under
        Handled.
      </p>

      {showHandled && (
        <section className="space-y-2">
          <Eyebrow>Handled</Eyebrow>
          {handled.isLoading ? (
            <p className="text-sm text-gray-500">Loading…</p>
          ) : (handled.data?.items.length ?? 0) === 0 ? (
            <p className="text-sm text-gray-500">
              Nothing has been used or discarded yet.
            </p>
          ) : (
            <div className="space-y-2">
              {handled.data?.items.map((item) => (
                <HandledRow key={item.id} item={item} onRestored={refresh} />
              ))}
            </div>
          )}
        </section>
      )}

      {merging && (
        <MergeDialog
          items={chosen}
          busy={combine.isPending}
          onClose={() => setMerging(false)}
          onConfirm={(keepId) =>
            combine.mutate({
              mode: "merge",
              item_ids: chosen.map((item) => item.id),
              keep_id: keepId,
            })
          }
        />
      )}
    </div>
  );
}
