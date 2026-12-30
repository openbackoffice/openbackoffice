import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  AssistantGap,
  KbExportRun,
  KbExportStatus,
  KbFileRef,
  KbFolderNode,
  KbSearchHit,
  KbStatus,
  KbTopic,
  TenantBasic,
} from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import { useToast } from "@/components/Toast";
import { useTenants } from "@/components/TenantBadge";
import KbFilePreview, { KbFileRow } from "@/components/knowledge/KbFilePreview";
import { GapList, LearnedList } from "./LearnedPanel";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  FilterSheet,
  Input,
  PageHeader,
  Segmented,
  Select,
  StickyToolbar,
  TOOLBAR_CLEARANCE,
  TOUCH_TARGET,
  cx,
} from "@/components/ui";

// The knowledge base gets its own screen (Session 19). It deliberately did not
// have one until now ("keine eigene Sidebar", Session 1-C) — but the topic
// structure the operator asked for is invisible from a contact card, and the corpus is
// ~1800 files. D63 already gave the module its own permission key; this closes
// the gap that made it the one key without a sidebar entry.
//
// THREE axes since Session KB-N, deliberately different in kind (CLAUDE.md
// section 4):
//   folder   where a document is filed — the OneDrive tree, one node per
//            stripped path. The corpus is 2'172 rows and one folder-derived
//            topic holds 62 % of them, so the topic list alone stopped being
//            navigation a long time before anybody said so.
//   topic    what a document is about — folder-derived, or assigned by hand.
//   company  which company filed it — a FILTER you choose, never automatic;
//            the active company only affects the order the backend returns.
//
// Folder and topic are mutually exclusive by design (see the invariant below):
// two filters that both narrow the same list, with no way to tell which one
// emptied it, is not a feature.
//
// Filters live in the URL (project rule), so a filtered view is linkable.

/** How many rows the file list renders before it stops and says so. */
const LIST_CAP = 200;

/** LEARN-1: the documents, what the assistant was taught, what it lacks. */
const VIEWS = ["documents", "learned", "gaps"] as const;
type View = (typeof VIEWS)[number];

/** Indentation per level, capped so a deep corpus cannot squeeze the label out
 *  of an 18rem column.
 *
 *  The cap is 4 and not 3, which was measured rather than guessed: the backend
 *  renders depth 0…4, so a cap of 3 draws a depth-4 node at exactly the same
 *  offset as its depth-3 PARENT'S SIBLING, and `a person Home` (a child
 *  of `Invoices`) lines up with `Paid by a colleague` (a sibling of it). That is the
 *  same wrong-parent reading the segment sort in `folder_tree` exists to
 *  prevent, reintroduced in pixels. The extra level costs 12px of a label that
 *  measured 208px — the one label long enough to clip was clipping already. */
const INDENT_PX = 12;
const INDENT_MAX_DEPTH = 4;

const FOCUS_RING =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500";

/* ------------------------------------------------------------------ Folders */

type FolderTreeNode = KbFolderNode & { children: FolderTreeNode[] };

/** Flat node list -> real tree, plus the "not in a folder" row it never owns.
 *
 *  The parent comes from the LAST slash, not from `split("/")[0]`: for a root
 *  like "Rentals" that returns "Rentals" itself, every root would become its own
 *  parent, "has children?" would be true everywhere, and this recursion would
 *  not terminate. It is also not read off the ORDER of the array — the backend
 *  sorts parents before children, but a renderer that depends on that is one
 *  backend change away from silently reparenting rows.
 */
function buildFolderTree(folders: KbFolderNode[]): {
  roots: FolderTreeNode[];
  loose: KbFolderNode | null;
} {
  const byPath = new Map<string, FolderTreeNode>();
  const roots: FolderTreeNode[] = [];
  let loose: KbFolderNode | null = null;
  for (const node of folders) {
    if (!node.path) {
      loose = node; // the "" node is nobody's child and nobody's parent
      continue;
    }
    const branch: FolderTreeNode = { ...node, children: [] };
    byPath.set(node.path, branch);
    const cut = node.path.lastIndexOf("/");
    const parent = cut === -1 ? undefined : byPath.get(node.path.slice(0, cut));
    if (parent) parent.children.push(branch);
    else roots.push(branch); // top level, or an orphan we would rather show
  }
  return { roots, loose };
}

/** Every ancestor path of a folder, shallowest first. */
function ancestorsOf(path: string): string[] {
  const segments = path.split("/");
  return segments.slice(0, -1).map((_, i) => segments.slice(0, i + 1).join("/"));
}

function FolderRow({
  label,
  count,
  depth,
  hasMore,
  title,
  active,
  onSelect,
  expandable,
  open,
  onToggle,
}: {
  label: string;
  count: number;
  depth: number;
  hasMore?: boolean;
  title?: string;
  active: boolean;
  onSelect: () => void;
  expandable: boolean;
  open?: boolean;
  onToggle?: () => void;
}) {
  return (
    <div
      className="flex items-center gap-1"
      style={{ paddingLeft: Math.min(depth, INDENT_MAX_DEPTH) * INDENT_PX }}
    >
      {expandable ? (
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-label={`${open ? "Collapse" : "Expand"} ${label}`}
          className={cx(
            "flex-shrink-0 flex items-center justify-center rounded-lg px-1",
            "text-gray-400 hover:text-gray-900 hover:bg-card-raised",
            TOUCH_TARGET,
            FOCUS_RING,
          )}
        >
          <svg
            viewBox="0 0 16 16"
            className={cx("h-3 w-3 transition-transform", open && "rotate-90")}
            aria-hidden="true"
          >
            <path
              d="M6 3.5 10.5 8 6 12.5"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </button>
      ) : (
        // Keeps the labels of leaves lined up with the labels of branches.
        <span className="flex-shrink-0 w-5 md:w-4" aria-hidden="true" />
      )}
      <button
        onClick={onSelect}
        aria-current={active ? "true" : undefined}
        className={cx(
          "flex-1 min-w-0 flex items-center justify-between gap-2 text-left text-sm rounded-lg px-2 py-1.5",
          TOUCH_TARGET,
          FOCUS_RING,
          active
            ? "bg-accent-50 text-accent-700 font-medium"
            : "text-gray-600 hover:bg-card-raised hover:text-gray-900",
        )}
      >
        <span className="truncate" title={title ?? label}>
          {label}
        </span>
        <span className="text-xs text-gray-400 flex-shrink-0">
          {/* "…" says the count includes files that no node below represents.
              Without it the deepest node looks like a leaf, and looking like a
              leaf is a claim that there is nothing further down. */}
          {count}
          {hasMore ? " …" : ""}
        </span>
      </button>
    </div>
  );
}

function FolderBranch({
  nodes,
  level,
  selected,
  expanded,
  onSelect,
  onToggle,
}: {
  nodes: FolderTreeNode[];
  level: number;
  selected: string | null;
  expanded: Set<string>;
  onSelect: (path: string) => void;
  onToggle: (path: string) => void;
}) {
  return (
    <ul className="space-y-0.5">
      {nodes.map((node) => {
        const open = expanded.has(node.path);
        return (
          <li key={node.path} aria-level={level}>
            <FolderRow
              label={node.label}
              count={node.file_count}
              depth={node.depth}
              hasMore={node.has_more}
              title={node.path}
              active={selected === node.path}
              onSelect={() => onSelect(node.path)}
              expandable={node.children.length > 0}
              open={open}
              onToggle={() => onToggle(node.path)}
            />
            {open && node.children.length > 0 && (
              <FolderBranch
                nodes={node.children}
                level={level + 1}
                selected={selected}
                expanded={expanded}
                onSelect={onSelect}
                onToggle={onToggle}
              />
            )}
          </li>
        );
      })}
    </ul>
  );
}

function FolderTree({
  folders,
  selected,
  expanded,
  onSelect,
  onToggle,
  loading,
  failed,
  onRetry,
  connected,
}: {
  folders: KbFolderNode[];
  selected: string | null;
  expanded: Set<string>;
  onSelect: (path: string | null) => void;
  onToggle: (path: string) => void;
  loading: boolean;
  failed: boolean;
  onRetry: () => void;
  connected: boolean;
}) {
  const { roots, loose } = useMemo(() => buildFolderTree(folders), [folders]);

  if (loading) {
    return (
      <div className="space-y-1.5" aria-hidden="true">
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} className="h-6 rounded-lg bg-card-raised" />
        ))}
      </div>
    );
  }
  if (failed) {
    // The topic list beside this one keeps working; a failed tree is not a
    // failed screen.
    return (
      <div className="space-y-2">
        <p className="text-sm text-gray-500">Could not load the folders.</p>
        <Button size="sm" variant="secondary" onClick={onRetry}>
          Retry
        </Button>
      </div>
    );
  }
  if (folders.length === 0) {
    return (
      <p className="text-sm text-gray-400">
        {connected
          ? "No folders you can see."
          : "The knowledge base is not mounted."}
      </p>
    );
  }

  // The count here is the TREE's own total, not the topic total: /kb/topics
  // takes no company, so with ?company= set that number would not be the sum of
  // the rows underneath it. The "" node carries depth 0 and is included.
  const treeTotal = folders.reduce(
    (sum, node) => (node.depth === 0 ? sum + node.file_count : sum),
    0,
  );

  return (
    <nav aria-label="Folders" className="space-y-0.5">
      <FolderRow
        label="All files"
        count={treeTotal}
        depth={0}
        active={selected === null}
        onSelect={() => onSelect(null)}
        expandable={false}
      />
      <FolderBranch
        nodes={roots}
        level={1}
        selected={selected}
        expanded={expanded}
        onSelect={onSelect}
        onToggle={onToggle}
      />
      {loose && (
        // Not a button: "" means "no filter", so there is nothing to select.
        // It is here so the rows above add up to the "All files" line — without
        // it the first card a reader sees would not.
        <p className="flex items-center justify-between gap-2 text-sm text-gray-400 px-2 py-1.5">
          <span className="truncate">{loose.label}</span>
          <span className="text-xs flex-shrink-0">{loose.file_count}</span>
        </p>
      )}
    </nav>
  );
}

/* ------------------------------------------------------------------- Topics */

function TopicList({
  topics,
  selected,
  onSelect,
  totalFiles,
}: {
  topics: KbTopic[];
  selected: string | null;
  onSelect: (slug: string | null) => void;
  totalFiles: number;
}) {
  return (
    <nav className="space-y-0.5" aria-label="Topics">
      <TopicButton
        label="All topics"
        count={totalFiles}
        active={selected === null}
        onClick={() => onSelect(null)}
      />
      {topics.map((topic) => (
        <TopicButton
          key={topic.slug}
          label={topic.topic}
          count={topic.file_count}
          curated={topic.curated}
          active={selected === topic.slug}
          onClick={() => onSelect(topic.slug)}
        />
      ))}
    </nav>
  );
}

function TopicButton({
  label,
  count,
  active,
  curated,
  onClick,
}: {
  label: string;
  count: number;
  active: boolean;
  curated?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      aria-current={active ? "true" : undefined}
      className={cx(
        "w-full flex items-center justify-between gap-2 text-left text-sm rounded-lg px-2 py-1.5",
        FOCUS_RING,
        // 32px rows, stacked with no gap: this is the topic navigation of a
        // 1800-file corpus and it is a list you scroll with a thumb (23-D).
        TOUCH_TARGET,
        active
          ? "bg-accent-50 text-accent-700 font-medium"
          : "text-gray-600 hover:bg-card-raised hover:text-gray-900",
      )}
    >
      <span className="truncate" title={curated ? `${label} (from the topic index)` : label}>
        {label}
      </span>
      <span className="text-xs text-gray-400 flex-shrink-0">{count}</span>
    </button>
  );
}

/** A navigation card that folds away below `lg`, and only there.
 *
 *  Below `lg` the grid is one column, so the left-hand column sits ABOVE the
 *  file list — after this session that would be folder tree, then topic list,
 *  then the export card, before the first file. `lg:block` re-opens the body
 *  regardless of the state, so a desktop reader never meets a closed card and
 *  the state never has to be reset on resize. The collapsed header carries the
 *  current selection, because otherwise a phone shows a filtered list with no
 *  way to see what is filtering it. */
function NavCard({
  title,
  subtitle,
  summary,
  open,
  onToggle,
  children,
}: {
  title: string;
  subtitle: string;
  summary: string;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  return (
    <Card as="section">
      <CardHeader
        title={
          <>
            {title}
            {!open && (
              <span className="lg:hidden font-normal text-gray-500"> · {summary}</span>
            )}
          </>
        }
        subtitle={subtitle}
        actions={
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={open}
            aria-label={`${open ? "Hide" : "Show"} ${title.toLowerCase()}`}
            className={cx(
              "lg:hidden inline-flex items-center rounded-full px-3 text-sm",
              "text-gray-600 hover:bg-card-raised hover:text-gray-900",
              TOUCH_TARGET,
              FOCUS_RING,
            )}
          >
            {open ? "Hide" : "Show"}
          </button>
        }
      />
      <CardBody className={cx(open ? "block" : "hidden", "lg:block")}>{children}</CardBody>
    </Card>
  );
}

/** Where the ERP writes its own records back into the corpus (D100).
 *  Sitting on this page rather than in Settings on purpose: it is the same
 *  knowledge base, and the number that matters is how many files are out
 *  there. */
function ExportCard() {
  const { can } = useAuth();
  const { assistantName } = useInstanceBranding();
  const qc = useQueryClient();
  const toast = useToast();
  const [running, setRunning] = useState(false);
  const { data } = useQuery<KbExportStatus>({
    queryKey: ["kb-export-status"],
    queryFn: () => api.get("/kb/export/status").then((r) => r.data),
  });
  if (!data) return null;

  async function rebuild() {
    setRunning(true);
    try {
      const r = await api.post<KbExportRun>("/kb/export/run");
      toast(`Export rebuilt: ${r.data.written} written, ${r.data.removed} removed.`);
      qc.invalidateQueries({ queryKey: ["kb-export-status"] });
      qc.invalidateQueries({ queryKey: ["kb-files"] });
      qc.invalidateQueries({ queryKey: ["kb-topics"] });
      // The rebuild writes into `raw/company/erp/`, which IS a branch of the
      // tree — its count moves even though no topic did.
      qc.invalidateQueries({ queryKey: ["kb-folders"] });
    } catch {
      toast("Could not rebuild the export.", "error");
    } finally {
      setRunning(false);
    }
  }

  return (
    <Card as="section">
      <CardHeader title="ERP records" subtitle="What this system writes back into the knowledge base" />
      <CardBody className="space-y-2 text-xs text-gray-500">
        {/* the operator, review round 2026-07-29: "das mit erp records und rebuild now
            verstehe ich nicht". Both were named but never explained, and a
            reader has no way to guess that one is a topic and the other a
            repair tool. The explanation belongs here, not in a document. */}
        <p>
          Contacts, relationships, notes, open follow-ups and mail from the
          shared mailboxes are written here as Markdown, so the knowledge base
          and {assistantName} can find them. They appear under the topic{" "}
          <span className="text-gray-700">ERP Records</span>.
        </p>
        {!data.enabled && (
          <p>
            Not switched on. The ERP keeps its records to itself until an export
            folder is configured.
          </p>
        )}
        {data.enabled && (
          <>
            <p>
              {data.file_count} file{data.file_count === 1 ? "" : "s"} written to{" "}
              <span className="text-gray-700">{data.path}</span>.
            </p>
            {!data.writable && (
              <p className="text-amber-700">
                The folder cannot be written to right now, so records are out of date.
              </p>
            )}
            {can("knowledge", "manage") && (
              <div className="pt-1 space-y-1">
                <Button size="sm" onClick={rebuild} disabled={running}>
                  {running ? "Rebuilding…" : "Rebuild now"}
                </Button>
                <p>
                  Rewrites every file plus the topic catalogue. Normally not
                  needed, because each save updates its own file. Use it if the
                  export was switched off for a while, if a write failed, or to
                  refresh the catalogue after moving files between topics.
                </p>
              </div>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}

export default function KnowledgePage() {
  const [params, setParams] = useSearchParams();
  const qc = useQueryClient();
  const toast = useToast();
  const { can } = useAuth();
  const tenants: TenantBasic[] = useTenants();

  // The open file lives in the URL since Session 22-B, not in component state.
  // A channel can pin a knowledge-base file (D133), and a pinned thing has to
  // be a LINK — the panel that shows it is on another screen. It also brings
  // this screen in line with the project rule that view state is addressable.
  // It replaces rather than pushes, so wikilink navigation inside the preview
  // leaves no history behind it; the back button belongs to the SELECTION.
  const preview = params.get("file");

  const search = params.get("q") ?? "";
  const topic = params.get("topic");
  const folder = params.get("folder");
  const tenant = params.get("company");
  const view: View = VIEWS.find((v) => v === params.get("view")) ?? "documents";
  const isSearching = search.trim().length >= 2;
  const mayAssign = can("knowledge", "manage");

  // History, deliberately in three parts. `q` and `company` REPLACE: the search
  // box fires on every keystroke and would bury the back button under one entry
  // per letter. Folder and topic PUSH, so Back returns to the previous
  // selection instead of leaving /knowledge altogether. `file` replaces.
  function setParam(key: string, value: string | null, push = false) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: !push });
  }

  // One axis at a time: picking a folder drops the topic and the other way
  // round. Both are cleared in ONE navigation, so Back undoes one step.
  function selectAxis(key: "folder" | "topic", value: string | null) {
    const next = new URLSearchParams(params);
    next.delete("folder");
    next.delete("topic");
    if (value) next.set(key, value);
    setParams(next, { replace: false });
  }

  // ... and the same rule on arrival. A hand-built or shared link can carry
  // both; folder wins and topic goes. Without this it is a click convention
  // rather than an invariant, and an empty list cannot say which of the two
  // emptied it.
  useEffect(() => {
    if (!folder || !topic) return;
    const next = new URLSearchParams(params);
    next.delete("topic");
    setParams(next, { replace: true });
  }, [folder, topic, params, setParams]);

  const { data: status } = useQuery<KbStatus>({
    queryKey: ["kb-status"],
    queryFn: () => api.get("/kb/status").then((r) => r.data),
    staleTime: 60_000,
  });

  const { data: topics = [] } = useQuery<KbTopic[]>({
    queryKey: ["kb-topics"],
    queryFn: () => api.get("/kb/topics").then((r) => r.data),
  });

  const {
    data: folders = [],
    isLoading: foldersLoading,
    isError: foldersFailed,
    refetch: refetchFolders,
  } = useQuery<KbFolderNode[]>({
    queryKey: ["kb-folders", tenant],
    queryFn: () =>
      api
        .get("/kb/folders", { params: { tenant: tenant ?? undefined } })
        .then((r) => r.data),
  });

  const { data: files = [], isFetching: filesLoading } = useQuery<KbFileRef[]>({
    queryKey: ["kb-files", topic, folder, tenant],
    queryFn: () =>
      api
        .get("/kb/files", {
          params: {
            topic: topic ?? undefined,
            // `||`, not `??`: "" is not nullish and would be sent as an empty
            // filter. The service treats it as "no filter" anyway, but a query
            // string carrying a filter that filters nothing is a trap.
            folder: folder || undefined,
            tenant: tenant ?? undefined,
          },
        })
        .then((r) => r.data),
    enabled: !isSearching,
  });

  const { data: hits = [], isFetching: searchLoading } = useQuery<KbSearchHit[]>({
    queryKey: ["kb-search", search, topic, folder, tenant],
    queryFn: () =>
      api
        .get("/kb/search", {
          params: {
            q: search,
            topic: topic ?? undefined,
            folder: folder || undefined,
            tenant: tenant ?? undefined,
          },
        })
        .then((r) => r.data),
    enabled: isSearching,
  });

  // Asked for on every view: the number on the switch is what tells somebody
  // that there is something to answer.
  const { data: gaps = [], isLoading: gapsLoading } = useQuery<AssistantGap[]>({
    queryKey: ["kb-gaps"],
    queryFn: () => api.get("/kb/gaps").then((r) => r.data),
  });

  // The tree opens at the top level only. The ancestors of the CURRENT
  // selection are seeded in, so a shared ?folder=A/B/C link lands on an open
  // tree with the node marked — seeded rather than derived, so the reader can
  // still collapse a branch they were handed.
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  useEffect(() => {
    if (!folder) return;
    setExpanded((prev) => {
      const missing = ancestorsOf(folder).filter((p) => !prev.has(p));
      if (missing.length === 0) return prev; // same set, no re-render
      const next = new Set(prev);
      for (const path of missing) next.add(path);
      return next;
    });
  }, [folder]);

  function toggleFolder(path: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (!next.delete(path)) next.add(path);
      return next;
    });
  }

  // Both nav cards start folded on a phone. The folder card does not when a
  // ?folder= arrived with the URL — otherwise the deep-link promise above could
  // not be kept on the device most links are opened on.
  const [foldersOpen, setFoldersOpen] = useState(() => folder !== null);
  const [topicsOpen, setTopicsOpen] = useState(false);

  async function assignTopic(path: string, newTopic: string | null) {
    try {
      await api.put("/kb/topics/assign", { kb_path: path, topic: newTopic });
      toast(newTopic ? `Moved to ${newTopic}.` : "Back on its derived topic.");
      qc.invalidateQueries({ queryKey: ["kb-topics"] });
      qc.invalidateQueries({ queryKey: ["kb-files"] });
      qc.invalidateQueries({ queryKey: ["kb-file", path] });
      // Not ["kb-folders"]: a topic assignment moves no file on disk, so no
      // folder count can have changed. Please do not add it "to be safe".
    } catch {
      toast("Could not change the topic.", "error");
    }
  }

  const totalFiles = topics.reduce((sum, t) => sum + t.file_count, 0);
  const allRows: (KbFileRef | KbSearchHit)[] = isSearching ? hits : files;
  // The corpus is ~2200 files and "Accounting" alone holds 1361 of them.
  // Rendering every row is a wall nobody reads, so the list stops and SAYS it
  // stopped — a silent cut would read as "that is all there is".
  const rows = allRows.slice(0, LIST_CAP);
  const capped = allRows.length - rows.length;
  const loading = isSearching ? searchLoading : filesLoading;
  const activeTopic = topics.find((t) => t.slug === topic);
  const activeFolder = folder ? folders.find((n) => n.path === folder) : undefined;

  // A ?folder= with no node has TWO causes and they must not share a message.
  // A path below the tree's depth limit has no node and does have files; a
  // wrong path has neither. Only the RESULT can tell them apart, which is why
  // this hangs off the row count and not off the tree.
  const folderMissing =
    folder !== null && !foldersLoading && !foldersFailed && !activeFolder;
  const folderUnknown = folderMissing && !loading && allRows.length === 0;
  const folderTooDeep = folderMissing && allRows.length > 0;
  const folderLabel = folder ? folder.split("/").pop() ?? folder : null;

  const viewSwitch = (
    <Segmented
      tabs
      ariaLabel="View"
      value={view}
      onChange={(v) => {
        // A new view starts clean: a document search means nothing to the gaps.
        setParams(v === "documents" ? {} : { view: v }, { replace: false });
      }}
      options={[
        { value: "documents", label: "Documents" },
        { value: "learned", label: "Learned" },
        { value: "gaps", label: gaps.length ? `Gaps (${gaps.length})` : "Gaps" },
      ]}
    />
  );

  if (view !== "documents") {
    return (
      <div className="space-y-4">
        <PageHeader title="Knowledge" />
        {viewSwitch}
        {view === "learned" ? (
          <>
            <Input
              type="search"
              placeholder="Search what the assistant learned"
              aria-label="Search what the assistant learned"
              value={search}
              onChange={(e) => setParam("q", e.target.value || null)}
            />
            <LearnedList search={search.trim()} onOpenFile={(path) => setParam("file", path)} />
          </>
        ) : (
          <GapList gaps={gaps} loading={gapsLoading} />
        )}
        {preview && (
          <KbFilePreview
            path={preview}
            onClose={() => setParam("file", null)}
            onNavigate={(path) => setParam("file", path)}
          />
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* No subtitle (the operator 2026-08-02: "bei knowledge rutscht sie etwas
          runter, weil der file counter im header ist"). A subtitle makes THIS
          header taller than every other one, and since the sidebar's brand
          block takes its height from `--page-header-h`, the shared rule moved
          down on this route alone — the one place the alignment was supposed to
          be invariant. The count belongs next to the search box anyway: it
          describes what you are searching, and it CHANGES as you filter, which
          is not something a page title should do. */}
      <PageHeader title="Knowledge" />
      {viewSwitch}

      <section className={TOOLBAR_CLEARANCE}>
        <StickyToolbar>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              dense
              fluid
              type="search"
              className="flex-1 min-w-48"
              placeholder="Search the knowledge base, e.g. toyota+hilux"
              value={search}
              onChange={(e) => setParam("q", e.target.value || null)}
            />
            {/* MOB-1: the search box stays on the phone row — it is what this
                page is FOR, and a search field behind a tap is a search field
                nobody uses. Everything else goes into the sheet.

                `activeCount` counts the company filter only, not `topic` or
                `folder`. Those two are also narrowing the list, but they are
                selected in the tree below and shown there as the selected axis,
                so they are not hidden by a closed sheet — which is the one
                thing the counter exists to prevent. Counting them would read as
                "two filters in the sheet" and send the operator looking for controls
                that are not in it. */}
            <FilterSheet title="Filters" activeCount={tenant ? 1 : 0}>
              <span className="text-xs text-gray-400 max-md:block max-md:text-sm md:whitespace-nowrap">
                {status && !status.connected
                  ? "Not connected — the knowledge base is not mounted."
                  : `${totalFiles} files · ${topics.length} topics`}
              </span>
              <Select
                dense
                fluid
                value={tenant ?? ""}
                onChange={(e) => setParam("company", e.target.value || null)}
                aria-label="Company"
              >
                <option value="">All companies</option>
                {tenants.map((t) => (
                  <option key={t.id} value={t.name}>
                    {t.display_name}
                  </option>
                ))}
              </Select>
              {(topic || folder || tenant || search) && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setParams(new URLSearchParams(), { replace: true })}
                >
                  Clear
                </Button>
              )}
            </FilterSheet>
          </div>
        </StickyToolbar>
      </section>

      {/* `minmax(0,1fr)`, not a bare `1fr` (23-D): a bare fr track never shrinks
          below its own min-content, so with long file names the two columns
          measured 782px inside a 737px grid and the page scrolled sideways at
          1024. Same family as the `minmax(20rem,1fr)` finding on Rentals, and
          the rule was already written down at InvoiceDetailPage:325. */}
      <div className="grid grid-cols-1 lg:grid-cols-[18rem_minmax(0,1fr)] gap-4 items-start">
        {/* `contents` below `lg`, a real column from `lg` up. Dissolving the
            wrapper makes the three cards direct grid items, which is the only
            way `order` can move the export card past the file list on a phone;
            from `lg` the wrapper comes back and stacks them in the left column.
            No `space-y-4` while dissolved — the grid's own `gap-4` owns the
            spacing there, and both at once would double it. */}
        <div className="contents lg:block lg:space-y-4">
          <NavCard
            title="Folders"
            subtitle="Where a document is filed, as it syncs from OneDrive"
            summary={activeFolder?.label ?? folderLabel ?? "All files"}
            open={foldersOpen}
            onToggle={() => setFoldersOpen((v) => !v)}
          >
            <FolderTree
              folders={folders}
              selected={folder}
              expanded={expanded}
              onSelect={(path) => selectAxis("folder", path)}
              onToggle={toggleFolder}
              loading={foldersLoading}
              failed={foldersFailed}
              onRetry={() => void refetchFolders()}
              connected={status?.connected !== false}
            />
          </NavCard>

          <NavCard
            title="Topics"
            subtitle="What a document is about, from the folders and by hand"
            summary={activeTopic?.topic ?? "All topics"}
            open={topicsOpen}
            onToggle={() => setTopicsOpen((v) => !v)}
          >
            <TopicList
              topics={topics}
              selected={topic}
              onSelect={(slug) => selectAxis("topic", slug)}
              totalFiles={totalFiles}
            />
          </NavCard>

          {/* Below `lg` this drops BELOW the file list: two navigation cards
              plus an explainer before the first file is not a phone screen. */}
          <div className="max-lg:order-last">
            <ExportCard />
          </div>
        </div>

        <Card as="section">
          <CardHeader
            title={
              isSearching
                ? "Search results"
                : activeFolder
                  ? activeFolder.label
                  : folder
                    ? folderLabel
                    : activeTopic
                      ? activeTopic.topic
                      : "All files"
            }
            subtitle={
              loading ? (
                "Loading…"
              ) : (
                <>
                  {allRows.length} file{allRows.length === 1 ? "" : "s"}
                  {isSearching && " (best 50)"}
                  {/* The path, because "Invoices" exists under several parents
                      and the heading alone does not say which. Dropped for the
                      export folder: at depth 0 the path IS the slug that
                      "ERP Records" exists to hide. */}
                  {folder && folder !== "erp" && ` · ${folder}`}
                  {/* Why the count is about twice what a person would count in
                      OneDrive. Only where there is something to explain: on an
                      empty list it is noise, and on "Folder not found" it reads
                      like an excuse. */}
                  {folder && allRows.length > 0 && (
                    <span title="The knowledge base files every document twice, once under raw/ and once under wiki/, so each one appears as two rows with the same title.">
                      {" · each document is filed twice"}
                    </span>
                  )}
                </>
              )
            }
          />
          <CardBody className="space-y-1">
            {folderTooDeep && (
              <p className="text-xs text-gray-400 pb-1">
                This folder sits below the folder tree's depth limit, so it has
                no row in the tree. The files are all here.
              </p>
            )}
            {!loading && rows.length === 0 && (
              <EmptyState
                title={folderUnknown ? "Folder not found" : "Nothing here"}
                hint={
                  folderUnknown
                    ? `Nothing is filed under "${folder}" that you can see.`
                    : isSearching
                      ? "Try fewer words. A space means either word, a plus means both."
                      : folder
                        ? "No files in this folder for the selected company."
                        : "No files under this topic for the selected company."
                }
                action={
                  folderUnknown ? (
                    <Button size="sm" variant="secondary" onClick={() => selectAxis("folder", null)}>
                      Show all files
                    </Button>
                  ) : undefined
                }
              />
            )}
            {rows.map((row) => (
              <KbFileRow
                key={row.path}
                file={row}
                snippet={"snippet" in row ? row.snippet : null}
                onPreview={() => setParam("file", row.path)}
              />
            ))}
            {capped > 0 && (
              <p className="text-xs text-gray-400 pt-2">
                Showing the first {LIST_CAP} of {allRows.length}. Open a
                sub-folder, pick a topic, or search to narrow it down.
              </p>
            )}
          </CardBody>
        </Card>
      </div>

      {preview && (
        <KbFilePreview
          path={preview}
          onClose={() => setParam("file", null)}
          onNavigate={(path) => setParam("file", path)}
          topics={mayAssign ? topics.map((t) => t.topic) : undefined}
          onAssignTopic={mayAssign ? assignTopic : undefined}
        />
      )}
    </div>
  );
}
