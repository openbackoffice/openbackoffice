import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "@/lib/api";
import type { SearchHit, SearchResponse } from "@/lib/types";
import { ICON_BUTTON, Input, cx } from "@/components/ui";
import Icon from "@/components/Icon";
import TenantBadge from "@/components/TenantBadge";
import { useAuth } from "@/contexts/AuthContext";
import { useIsMobile } from "@/lib/useIsMobile";
import { useVisualViewport } from "@/lib/useVisualViewport";

/** Global search (SUCHE-1): a magnifier in the page header and Ctrl+K / Cmd+K.
 *
 *  An icon rather than a wide field: the header strip already carries the
 *  page's own actions next to these utilities (D155), and a 220px field would
 *  push them onto a second line on every screen narrower than a desktop.
 *
 *  Which groups appear is the SERVER's decision, per source and per module —
 *  this component renders what came back and nothing else. Hiding the button
 *  for an account without modules is only so it is not offered a 403. */

/** One of the hits, or the way into the mail list with the same words. */
type Row = SearchHit | typeof IN_MAIL;
const IN_MAIL = "in-mail";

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

function SearchDialog({ onClose, mail }: { onClose: () => void; mail: boolean }) {
  const navigate = useNavigate();
  const location = useLocation();
  const onMailPage = location.pathname === "/mail";
  const [text, setText] = useState("");
  const [active, setActive] = useState(0);
  const q = useDebounced(text.trim(), DEBOUNCE_MS);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  // On a phone the results end where the keyboard begins (MOB-MAIL).
  const box = useVisualViewport(useIsMobile());

  useEffect(() => inputRef.current?.focus(), []);

  const { data, isFetching, isError } = useQuery<SearchResponse>({
    queryKey: ["global-search", q],
    queryFn: () => api.get("/search", { params: { q } }).then((r) => r.data),
    enabled: q.length >= MIN_QUERY,
    staleTime: 30_000,
  });

  const groups = q.length >= MIN_QUERY ? data?.groups ?? [] : [];
  // The server answers with a handful of mails. All of them are in the mail list,
  // which on a phone has no search field of its own: the magnifier in its header
  // is this one. So there the way into the list comes first, and does not wait
  // for the server either.
  const typed = text.trim();
  const offerMail = mail && typed.length >= MIN_QUERY;
  const flat = useMemo<Row[]>(() => {
    const hits = groups.flatMap((g): Row[] => g.hits);
    if (!offerMail) return hits;
    return onMailPage ? [IN_MAIL, ...hits] : [...hits, IN_MAIL];
  }, [groups, offerMail, onMailPage]);

  // A new result set starts at the top; an index into the old one could point
  // past the end or at a different row.
  useEffect(() => setActive(0), [data]);

  useEffect(() => {
    listRef.current
      ?.querySelector(`[data-index="${active}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [active]);

  function open(row: Row) {
    onClose();
    if (row !== IN_MAIL) {
      navigate(row.url);
      return;
    }
    // From the mail page the folder and the mailbox stay as they are.
    const next = new URLSearchParams(onMailPage ? location.search : "");
    for (const key of ["mail", "filter", "contact"]) next.delete(key);
    next.set("search", typed);
    navigate({ pathname: "/mail", search: next.toString() });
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
  else if (!groups.length) status = `Nothing found for “${q}”.`;

  let index = -1;
  const inMail = () => {
    index += 1;
    const i = index;
    return (
      <button
        type="button"
        id={`global-search-hit-${i}`}
        data-index={i}
        role="option"
        aria-selected={i === active}
        onMouseMove={() => setActive(i)}
        onClick={() => open(IN_MAIL)}
        className={cx("flex min-h-11 w-full items-center gap-3 px-4 py-2 text-left text-sm", i === active && "bg-card-raised")}
      >
        <Icon name="mail" className="h-4 w-4 text-gray-500" />
        <span className="min-w-0 truncate text-gray-900">All mail with “{typed}”</span>
      </button>
    );
  };
  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 p-4 pt-[10vh] max-md:p-2 !m-0"
      style={box ? { top: box.top, height: box.height, bottom: "auto" } : undefined}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      role="presentation"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Search"
        className="w-full max-w-xl bg-card border border-border rounded-xl shadow-overlay flex flex-col max-h-[75vh] max-md:max-h-full"
        onKeyDown={onKeyDown}
      >
        <div className="flex items-center gap-2 p-3 border-b border-border">
          <Icon name="search" className="w-5 h-5 text-gray-400" />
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
          {offerMail && onMailPage && inMail()}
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
          {offerMail && !onMailPage && inMail()}
        </div>
        <p className="hidden sm:block px-4 py-2 border-t border-border text-xs text-gray-400">
          Arrow keys to move · Enter to open · Esc to close
        </p>
      </div>
    </div>
  );
}

export default function GlobalSearch() {
  const { user, can } = useAuth();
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
        <Icon name="search" className="w-5 h-5" />
      </button>
      {open && <SearchDialog mail={can("mail", "view")} onClose={() => setOpen(false)} />}
    </>
  );
}
