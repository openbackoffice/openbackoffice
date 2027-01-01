import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { KbFileContent, KbFileRef, KbSearchHit } from "@/lib/types";
import Markdown, { WIKILINK_HREF_PREFIX } from "@/components/Markdown";
import TenantBadge, { useTenants } from "@/components/TenantBadge";
import { Badge, Modal, Select } from "@/components/ui";

// Shared knowledge-file preview (Session 19). One implementation for the
// Knowledge page and the Knowledge card on a contact — before this session the
// contact card carried its own copy and the page did not exist.

/** Rewrite `[[target]]` / `[[target|label]]` into markdown links the renderer
 *  can carry, but only where the corpus actually resolves them.
 *
 *  An unresolved link is left exactly as written: `[[does-not-exist]]` renders
 *  literally, which is the honest rendering — the corpus points at something
 *  that is not there, and hiding that would make the gap invisible. */
export function linkifyWikilinks(
  content: string,
  resolved: Map<string, string>,
): string {
  return content.replace(
    /\[\[([^\]\[|]+?)(?:\|([^\]\[]*))?\]\]/g,
    (whole, target: string, label?: string) => {
      const path = resolved.get(target.trim());
      if (!path) return whole;
      const text = (label ?? target).trim();
      return `[${text}](${WIKILINK_HREF_PREFIX}${encodeURIComponent(path)})`;
    },
  );
}

export function RelationHintBadge({ hint }: { hint: "supplier" | "customer" | null }) {
  if (!hint) return null;
  return (
    <Badge tone={hint === "supplier" ? "warning" : "success"} className="ml-2 flex-shrink-0">
      {hint === "supplier" ? "Supplier" : "Customer"}
    </Badge>
  );
}

/** The company a file is filed under, derived from its folder (D103).
 *  Most of the corpus carries none — those documents concern both companies. */
export function KbTenantBadge({ tenant }: { tenant: string | null }) {
  const tenants = useTenants();
  if (!tenant) return null;
  const match = tenants.find((t) => t.name === tenant);
  if (!match) return null;
  return <TenantBadge tenantId={match.id} short className="flex-shrink-0" />;
}

/** One row in any list of knowledge files: preview on the title, optional
 *  action on the right, topic and company on the second line. */
export function KbFileRow({
  file,
  snippet,
  onPreview,
  action,
}: {
  file: KbFileRef | KbSearchHit;
  snippet?: string | null;
  onPreview: () => void;
  action?: ReactNode;
}) {
  return (
    <div className="text-xs py-1.5 px-2 bg-card-raised rounded-lg">
      <div className="flex items-center justify-between gap-2">
        <button
          onClick={onPreview}
          title={file.path}
          className="text-gray-700 hover:text-gray-900 truncate flex items-center text-left hover:underline min-w-0"
        >
          <span className="truncate">{file.title}</span>
          <RelationHintBadge hint={file.relation_hint} />
        </button>
        {action}
      </div>
      <div className="flex items-center gap-1.5 mt-0.5 min-w-0">
        <span className="text-gray-400 truncate">
          {file.topic}
          {file.subtopic ? ` · ${file.subtopic}` : ""}
        </span>
        <KbTenantBadge tenant={file.tenant} />
      </div>
      {snippet && <p className="text-xs text-gray-400 mt-0.5 line-clamp-2">…{snippet}…</p>}
    </div>
  );
}

export default function KbFilePreview({
  path,
  onClose,
  onNavigate,
  topics,
  onAssignTopic,
}: {
  path: string;
  onClose: () => void;
  /** Follow a [[wikilink]] or backlink without leaving the modal. */
  onNavigate: (path: string) => void;
  /** Topic list for the re-assign control; omit to hide it. */
  topics?: string[];
  onAssignTopic?: (path: string, topic: string | null) => void;
}) {
  const { data, isLoading, isError } = useQuery<KbFileContent>({
    queryKey: ["kb-file", path],
    queryFn: () => api.get("/kb/file", { params: { path } }).then((r) => r.data),
  });

  const resolved = new Map<string, string>();
  for (const link of data?.links ?? []) {
    if (link.path) resolved.set(link.target, link.path);
  }
  const body = data ? linkifyWikilinks(data.content, resolved) : "";
  const meta = data?.meta ?? null;

  return (
    <Modal
      wide
      onClose={onClose}
      title={
        <span className="block min-w-0">
          <span className="block truncate">{data?.title ?? "Knowledge file"}</span>
          <span className="block text-xs font-normal text-gray-400 truncate">{path}</span>
        </span>
      }
    >
      <div className="text-sm text-gray-700 break-words [overflow-wrap:anywhere] space-y-3">
        {isLoading && <p className="text-gray-400 text-xs">Loading…</p>}
        {isError && <p className="text-red-600 text-xs">Could not load this file.</p>}

        {meta && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge tone="accent">{meta.topic}</Badge>
            {meta.subtopic && <span className="text-gray-400">{meta.subtopic}</span>}
            <KbTenantBadge tenant={meta.tenant} />
            {onAssignTopic && topics && (
              <label className="flex items-center gap-1.5 ml-auto text-gray-400">
                Topic
                <Select
                  dense
                  value={meta.topic}
                  onChange={(e) =>
                    onAssignTopic(path, e.target.value === "__derived__" ? null : e.target.value)
                  }
                >
                  {!topics.includes(meta.topic) && <option value={meta.topic}>{meta.topic}</option>}
                  {topics.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                  <option value="__derived__">Reset to derived</option>
                </Select>
              </label>
            )}
          </div>
        )}

        {data && <Markdown onWikilink={onNavigate}>{body}</Markdown>}

        {data && data.backlinks.length > 0 && (
          <div className="pt-2 border-t border-border">
            <p className="text-xs text-gray-400 mb-1">Mentioned in</p>
            <div className="md:space-y-1">
              {data.backlinks.map((b) => (
                <button
                  key={b.path}
                  onClick={() => onNavigate(b.path)}
                  title={b.path}
                  className="block max-md:min-h-[44px] text-xs text-accent-600 hover:underline truncate max-w-full text-left"
                >
                  {b.title}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
