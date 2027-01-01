import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import type { KbLink, KbFileRef, KbSearchHit, KbStatus } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import KbFilePreview, { KbFileRow } from "@/components/knowledge/KbFilePreview";
import {
  Badge, Button, Card, CardBody, CardHeader, EmptyState, Input, REVEAL_ON_HOVER, ScrollArea,
  TOUCH_TARGET, cx,
} from "@/components/ui";

// Shared Knowledge section for person + company detail pages.
// targetType: "person" | "company" (kb API uses singular).
//
// UX (Optimierungsrunde Knowledge, 2026-07-14, the operator’s decision): only the
// manually-linked files load by default — they are the curated, relevant ones.
// Auto-match + search are noisy AND expensive (they read the whole KB), so they
// live behind an expander and only fire when the user opens it. Every row is
// clickable to preview the Markdown inline before deciding to link it.
//
// Session 19: rows, badges and the preview modal come from the shared knowledge
// components, so a contact card and the Knowledge page show the same topic, the
// same company badge and the same resolved [[wikilinks]] — they used to be one
// implementation here and nothing anywhere else.

export default function KbSection({
  targetType,
  targetId,
}: {
  targetType: "person" | "company";
  targetId: number;
}) {
  const qc = useQueryClient();
  const { can } = useAuth();
  const [expanded, setExpanded] = useState(false);
  const [kbSearch, setKbSearch] = useState("");
  const [preview, setPreview] = useState<string | null>(null);
  const mayRead = can("knowledge");
  const mayLink = can("knowledge", "manage");

  // Every query is gated on `mayRead` as well as on the server. Without that the
  // component would fire four requests that all come back 403 for a user who
  // simply may not open the document store (D63).
  const { data: links = [] } = useQuery<KbLink[]>({
    queryKey: ["kb-links", targetType, targetId],
    queryFn: () =>
      api.get("/kb/links", { params: { target_type: targetType, target_id: targetId } }).then((r) => r.data),
    enabled: mayRead,
  });

  // Lazy: only when the discovery area is open.
  const { data: status } = useQuery<KbStatus>({
    queryKey: ["kb-status"],
    queryFn: () => api.get("/kb/status").then((r) => r.data),
    enabled: mayRead && expanded,
    staleTime: 60_000,
  });

  const { data: autoMatches = [], isFetching: autoLoading } = useQuery<KbFileRef[]>({
    queryKey: ["kb-auto-match", targetType, targetId],
    queryFn: () =>
      api.get("/kb/auto-match", { params: { entity_type: targetType, entity_id: targetId } }).then((r) => r.data),
    enabled: mayRead && expanded,
    staleTime: 60_000,
  });

  const { data: searchResults = [], isFetching: searchLoading } = useQuery<KbSearchHit[]>({
    queryKey: ["kb-search", kbSearch],
    queryFn: () => api.get("/kb/search", { params: { q: kbSearch } }).then((r) => r.data),
    enabled: mayRead && expanded && kbSearch.length >= 2,
  });

  async function addLink(path: string) {
    await api.post("/kb/links/manual", { target_type: targetType, target_id: targetId, kb_path: path });
    qc.invalidateQueries({ queryKey: ["kb-links", targetType, targetId] });
  }

  async function removeLink(linkId: number) {
    await api.delete(`/kb/links/${linkId}`);
    qc.invalidateQueries({ queryKey: ["kb-links", targetType, targetId] });
  }

  // Hooks first, gate after: a user without the knowledge module gets no section
  // at all rather than an empty one that hints at what is behind it.
  if (!mayRead) return null;

  const linkedPaths = new Set(links.map((l) => l.kb_path));
  const newAutoMatches = autoMatches.filter((m) => !linkedPaths.has(m.path));
  const newSearchResults = searchResults.filter((r) => !linkedPaths.has(r.path));
  const isSearching = kbSearch.length >= 2;

  const LinkAction = ({ path }: { path: string }) =>
    mayLink ? (
      <button
        onClick={() => addLink(path)}
        className="text-accent-500 hover:underline flex-shrink-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
      >
        Link
      </button>
    ) : null;

  return (
    <Card>
      <CardHeader
        title="Knowledge"
        subtitle={links.length > 0 ? `${links.length} linked file${links.length === 1 ? "" : "s"}` : undefined}
        actions={
          <div className="flex items-center gap-2">
            <Link
              to="/knowledge"
              className="text-xs text-gray-400 hover:text-gray-700 hover:underline"
            >
              Browse
            </Link>
            <Button size="sm" onClick={() => setExpanded((v) => !v)} aria-expanded={expanded}>
              {expanded ? "Hide search" : "Find in Knowledge Base"}
            </Button>
          </div>
        }
      />
      <CardBody className="space-y-2">
        {/* Curated links — always visible */}
        {links.length === 0 && (
          <EmptyState
            compact
            title="No knowledge files linked yet."
            hint="Search above to attach a document from the knowledge base."
          />
        )}
        {links.map((lnk) => (
          <div
            key={lnk.id}
            className="flex flex-wrap items-center justify-between gap-x-2 text-xs py-1.5 px-2 bg-accent-50 rounded-lg group"
          >
            <button
              onClick={() => setPreview(lnk.kb_path)}
              className="min-w-0 grow basis-40 max-md:min-h-[44px] text-accent-700 font-medium truncate text-left hover:underline"
              title="Preview"
            >
              {lnk.title}
            </button>
            <div className="flex gap-2 items-center flex-shrink-0">
              <Badge tone="neutral">{lnk.source}</Badge>
              {mayLink && (
                <button
                  onClick={() => removeLink(lnk.id)}
                  className={cx("text-gray-400 hover:text-red-600 max-md:-mb-1.5 max-md:-mr-2", TOUCH_TARGET, REVEAL_ON_HOVER)}
                  aria-label={`Unlink ${lnk.title}`}
                  title="Unlink"
                >
                  <Icon name="close" inline />
                </button>
              )}
            </div>
          </div>
        ))}

        {/* Discovery — lazy, behind the expander */}
        {expanded && (
          <div className="space-y-2 pt-2 border-t border-border">
            {status && !status.connected && (
              <p className="text-xs text-amber-700">Knowledge-Base not connected.</p>
            )}

            {/* The search box stays put at the top and results always render
                below it. While searching, the auto-match list is hidden so the
                box does not slide into the middle of a long list. */}
            <Input
              dense
              fluid
              type="search"
              placeholder="Search knowledge base, e.g. toyota+hilux"
              value={kbSearch}
              onChange={(e) => setKbSearch(e.target.value)}
              className="w-full"
            />

            {isSearching ? (
              <div className="space-y-1">
                {searchLoading && <p className="text-xs text-gray-400">Searching…</p>}
                {!searchLoading && newSearchResults.length === 0 && (
                  <p className="text-xs text-gray-400">No matches.</p>
                )}
                <ScrollArea max="md" className="space-y-1 -mr-1 pr-1">
                  {newSearchResults.map((r) => (
                    <KbFileRow
                      key={r.path}
                      file={r}
                      snippet={r.snippet}
                      onPreview={() => setPreview(r.path)}
                      action={<LinkAction path={r.path} />}
                    />
                  ))}
                </ScrollArea>
              </div>
            ) : (
              <div className="space-y-1">
                <p className="text-xs text-gray-400">Auto-matched{autoLoading ? " (searching…)" : ""}:</p>
                {!autoLoading && newAutoMatches.length === 0 && (
                  <p className="text-xs text-gray-400">No auto-matches.</p>
                )}
                <ScrollArea max="md" className="space-y-1 -mr-1 pr-1">
                  {newAutoMatches.map((m) => (
                    <KbFileRow
                      key={m.path}
                      file={m}
                      onPreview={() => setPreview(m.path)}
                      action={<LinkAction path={m.path} />}
                    />
                  ))}
                </ScrollArea>
              </div>
            )}
          </div>
        )}
      </CardBody>

      {preview && (
        <KbFilePreview path={preview} onClose={() => setPreview(null)} onNavigate={setPreview} />
      )}
    </Card>
  );
}
