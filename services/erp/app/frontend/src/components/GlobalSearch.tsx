import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "@/lib/api";
import type { SearchHit, SearchResponse } from "@/lib/types";
import { ICON_BUTTON, Input } from "@/components/ui";
import TenantBadge from "@/components/TenantBadge";
import { useAuth } from "@/contexts/AuthContext";

/** Global search (SUCHE-1): a magnifier in the page header and Ctrl+K / Cmd+K.
 *
 *  An icon rather than a wide field: the header strip already carries the
 *  page's own actions next to these utilities (D155), and a 220px field would
 *  push them onto a second line on every screen narrower than a desktop.
 *
 *  Which groups appear is the SERVER's decision, per source and per module —
 *  this component renders what came back and nothing else. Hiding the button
 *  for an account without modules is only so it is not offered a 403. */

const MIN_QUERY = 2;
const DEBOUNCE_MS = 200;

/** What to press, said in the keyboard's own words: ⌘K on a Mac, Ctrl+K elsewhere. */
const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
const SHORTCUT = IS_MAC ? "⌘K" : "Ctrl+K";
const BROWSER_FIND = IS_MAC ? "⌘F" : "Ctrl+F";

function useDebounced(value: string, ms: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return debounced;
}

function SearchIcon({ className }: { className: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      className={className}
      aria-hidden="true"
    >
      <circle cx="11" cy="11" r="6.5" />
      <path d="M16 16l4.5 4.5" />
    </svg>
  );
}

function SearchDialog({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [active, setActive] = useState(0);
  const q = useDebounced(text.trim(), DEBOUNCE_MS);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => inputRef.current?.focus(), []);

  const { data, isFetching, isError } = useQuery<SearchResponse>({
    queryKey: ["global-search", q],
    queryFn: () => api.get("/search", { params: { q } }).then((r) => r.data),
    enabled: q.length >= MIN_QUERY,
    staleTime: 30_000,
  });

  const groups = q.length >= MIN_QUERY ? data?.groups ?? [] : [];
  const flat = useMemo(() => groups.flatMap((g) => g.hits), [groups]);

  // A new result set starts at the top; an index into the old one could point
  // past the end or at a different row.
  useEffect(() => setActive(0), [data]);

  useEffect(() => {
    listRef.current
      ?.querySelector(`[data-index="${active}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [active]);

  function open(hit: SearchHit) {
    onClose();
    navigate(hit.url);
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
    } else if (e.key === "ArrowDown" && flat.length) {
      e.preventDefault();
      setActive((i) => (i + 1) % flat.length);
    } else if (e.key === "ArrowUp" && flat.length) {
      e.preventDefault();
      setActive((i) => (i - 1 + flat.length) % flat.length);
    } else if (e.key === "Enter" && flat[active]) {
      e.preventDefault();
      open(flat[active]);
    }
  }

  let status: string | null = null;
  if (text.trim().length < MIN_QUERY) status = "Type at least two characters.";
  else if (isError) status = "Search failed. Try again.";
  else if (q !== text.trim() || (isFetching && !data)) status = "Searching…";
  else if (!flat.length) status = `Nothing found for “${q}”.`;

  let index = -1;
  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 p-4 pt-[10vh] !m-0"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      role="presentation"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Search"
        className="w-full max-w-xl bg-card border border-border rounded-xl shadow-overlay flex flex-col max-h-[75vh]"
        onKeyDown={onKeyDown}
      >
        <div className="flex items-center gap-2 p-3 border-b border-border">
          <SearchIcon className="w-5 h-5 flex-shrink-0 text-gray-400" />
          <Input
            ref={inputRef}
            fluid
            className="flex-1"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Search contacts, invoices, bookings, mail…"
            aria-label="Search everything"
            role="combobox"
            aria-expanded={flat.length > 0}
            aria-controls="global-search-results"
            aria-activedescendant={flat.length ? `global-search-hit-${active}` : undefined}
            maxLength={100}
          />
        </div>
        <div ref={listRef} id="global-search-results" role="listbox" className="overflow-y-auto py-1">
          {status && <p className="px-4 py-6 text-sm text-gray-500 text-center">{status}</p>}
          {/* the operator, UPD-1 round: he knew Ctrl+F, which opens the BROWSER's
              find-in-page, and only found this by the magnifier. Said where the
              eye already is — on the empty dialog — and only from `sm` up,
              because a phone has no Ctrl key. */}
          {text.trim() === "" && (
            <p className="hidden sm:block px-4 pb-6 -mt-3 text-xs text-gray-400 text-center">
              Tip: <kbd className="font-sans font-semibold text-gray-500">{SHORTCUT}</kbd> opens
              this search from any page. {BROWSER_FIND} only searches the page you are on.
            </p>
          )}
          {!status &&
            groups.map((group) => (
              <div key={group.kind} role="group" aria-label={group.label}>
                <p className="px-4 pt-3 pb-1 text-xs font-semibold uppercase tracking-wide text-gray-500">
                  {group.label}
                </p>
                {group.hits.map((hit) => {
                  index += 1;
                  const i = index;
                  const selected = i === active;
                  return (
                    <button
                      key={`${hit.kind}-${hit.id}`}
                      type="button"
                      id={`global-search-hit-${i}`}
                      data-index={i}
                      role="option"
                      aria-selected={selected}
                      onMouseMove={() => setActive(i)}
                      onClick={() => open(hit)}
                      className={`w-full flex items-center gap-3 px-4 py-2 text-left ${
                        selected ? "bg-card-raised" : ""
                      }`}
                    >
                      <span className="min-w-0 flex-1">
                        <span className="block text-sm text-gray-900 truncate">{hit.title}</span>
                        {hit.subtitle && (
                          <span className="block text-xs text-gray-500 truncate">{hit.subtitle}</span>
                        )}
                      </span>
                      <TenantBadge tenantId={hit.tenant_id} short className="flex-shrink-0" />
                    </button>
                  );
                })}
              </div>
            ))}
        </div>
        <p className="hidden sm:block px-4 py-2 border-t border-border text-xs text-gray-400">
          ↑ ↓ to move · Enter to open · Esc to close
        </p>
      </div>
    </div>
  );
}

export default function GlobalSearch() {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const hasModules = Object.keys(user?.modules ?? {}).length > 0;

  useEffect(() => {
    if (!hasModules) return;
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [hasModules]);

  if (!hasModules) return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`Search (${SHORTCUT})`}
        title={`Search (${SHORTCUT})`}
        className={ICON_BUTTON}
      >
        <SearchIcon className="w-5 h-5" />
      </button>
      {open && <SearchDialog onClose={() => setOpen(false)} />}
    </>
  );
}
