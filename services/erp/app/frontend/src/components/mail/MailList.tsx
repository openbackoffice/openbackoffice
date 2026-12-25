import { useEffect, useMemo, useRef, useState } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InboxResponse, MailAccount, Person } from "@/lib/types";
import { formatMailDate, senderLabel } from "@/lib/mailFormat";
import { useToast } from "@/components/Toast";
import { useMailSync } from "@/components/mail/useMailSync";
import MailboxBadge from "@/components/mail/MailboxBadge";
import { Button, FilterChip, FilterSheet, Input, Segmented, Select } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";

const PAGE_SIZE = 50;

export type MailFilter = "all" | "unread" | "starred" | "contact";

interface Props {
  folder: string;
  filter: MailFilter;
  contactId: number | null;
  search: string;
  selectedId: number | null;
  /** null = every mailbox this user may read (D97 default). */
  accountKey: string | null;
  accounts: MailAccount[];
  onSelect: (id: number) => void;
  onFilterChange: (filter: MailFilter, contactId: number | null) => void;
  onFolderChange: (folder: string) => void;
  onSearchChange: (search: string) => void;
  onAccountChange: (key: string | null) => void;
}

const FILTER_TABS: { key: MailFilter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "unread", label: "Unread" },
  { key: "starred", label: "Starred" },
  { key: "contact", label: "Contact" },
];

/** CRM autocomplete for the Contact filter — persons only (mail links resolve
 *  to persons/companies, but a person picker covers the daily case). */
function ContactPicker({ contactId, onPick }: { contactId: number | null; onPick: (id: number | null) => void }) {
  const [term, setTerm] = useState("");
  const { data: persons } = useQuery<Person[]>({
    queryKey: ["mail-contact-search", term],
    queryFn: () => api.get("/persons", { params: { search: term } }).then((r) => r.data),
    enabled: term.length >= 2,
  });
  const { data: selected } = useQuery<Person>({
    queryKey: ["person", contactId],
    queryFn: () => api.get(`/persons/${contactId}`).then((r) => r.data),
    enabled: contactId !== null,
  });

  if (contactId !== null) {
    return (
      <div className="flex items-center gap-1.5 text-xs bg-accent-50 border border-accent-200 rounded-lg px-2 py-1.5">
        <span className="truncate">
          {selected ? `${selected.first_name} ${selected.last_name}` : `Person #${contactId}`}
        </span>
        <button onClick={() => onPick(null)} className="text-gray-400 hover:text-gray-700 ml-auto" title="Clear contact filter">
          ✕
        </button>
      </div>
    );
  }
  return (
    <div className="relative">
      <Input
        type="text"
        dense
        fluid
        value={term}
        onChange={(e) => setTerm(e.target.value)}
        placeholder="Type a name…"
        autoFocus
        className="w-full"
      />
      {term.length >= 2 && persons && (
        <ul className="absolute z-20 left-0 right-0 mt-1 bg-card-raised border border-border rounded-lg shadow-overlay max-h-48 overflow-auto">
          {persons.length === 0 && <li className="px-3 py-2 text-xs text-gray-400">No matches</li>}
          {persons.slice(0, 8).map((p) => (
            <li key={p.id}>
              <button
                onClick={() => onPick(p.id)}
                className="w-full text-left px-3 py-2 text-xs hover:bg-gray-100"
              >
                {p.first_name} {p.last_name}
                {p.primary_email && <span className="text-gray-400 ml-1">{p.primary_email}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Company mailboxes are CROSS-TENANT (D29: all three users host guests through
 *  tenant B), so an empty inbox only ever means "nothing connected" or genuinely
 *  no mail. Since Session 18 the fix is a screen, not a file on the server. */
function EmptyInboxHint({ accounts }: { accounts: MailAccount[] }) {
  if (accounts.length === 0) {
    return (
      <p>
        No mailbox is connected yet. An admin adds the shared ones under
        Settings → Company → Integrations; your own goes in Settings → Profile.
      </p>
    );
  }
  return (
    <p>
      {accounts.map((a) => a.address).join(", ")} connected;
      "Sync" pulls new mail (it also syncs every 5 minutes).
    </p>
  );
}

/** The mailbox switcher (D97). Absent while only one mailbox exists — a picker
 *  with a single option is noise — and defaulting to "All" rather than to a
 *  remembered choice, so new mail in a second mailbox cannot sit unseen. */
function MailboxSwitcher({
  accounts, value, onChange,
}: {
  accounts: MailAccount[];
  value: string | null;
  onChange: (key: string | null) => void;
}) {
  if (accounts.length < 2) return null;
  return (
    <Select
      dense
      fluid
      aria-label="Mailbox"
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value || null)}
      className="mb-2"
    >
      <option value="">All mailboxes</option>
      {accounts.map((a) => (
        <option key={a.account_key} value={a.account_key}>
          {a.scope === "personal" ? "🔒 " : ""}{a.address}
        </option>
      ))}
    </Select>
  );
}

export default function MailList({
  folder, filter, contactId, search, selectedId, accountKey, accounts,
  onSelect, onFilterChange, onFolderChange, onSearchChange, onAccountChange,
}: Props) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const isMobile = useIsMobile();
  const [searchInput, setSearchInput] = useState(search);
  // SNAG-1: the sync logic moved into a hook so the page header can trigger it
  // too. The mobile button below still uses it — on a phone the header is too
  // narrow for three actions, so Sync stays in the filter sheet there.
  const { sync, syncing } = useMailSync();
  const sentinelRef = useRef<HTMLDivElement | null>(null);

  // What NARROWS the list. The folder is not a filter — it is which pile you are
  // standing in — and the sync button changes nothing about what is shown.
  const activeFilterCount =
    (search ? 1 : 0) + (filter !== "all" ? 1 : 0) + (accountKey ? 1 : 0);

  // Debounce the search box into the URL param.
  useEffect(() => {
    const t = setTimeout(() => {
      if (searchInput !== search) onSearchChange(searchInput);
    }, 350);
    return () => clearTimeout(t);
  }, [searchInput, search, onSearchChange]);
  useEffect(() => setSearchInput(search), [search]);

  const params = useMemo(() => {
    const p: Record<string, string | number | boolean> = { folder, limit: PAGE_SIZE };
    if (filter === "unread") p.read = false;
    if (filter === "starred") p.starred = true;
    if (filter === "contact" && contactId !== null) p.contact_person_id = contactId;
    if (search) p.search = search;
    if (accountKey) p.account_key = accountKey;
    // Trash is not a folder — it is the soft-delete flag across both of them.
    if (folder === "TRASH") p.deleted = true;
    return p;
  }, [folder, filter, contactId, search, accountKey]);

  const { data, isLoading, fetchNextPage, hasNextPage, isFetchingNextPage } =
    useInfiniteQuery<InboxResponse>({
      queryKey: ["mail-inbox", params],
      queryFn: ({ pageParam }) =>
        api.get("/mail/inbox", { params: { ...params, offset: pageParam ?? 0 } }).then((r) => r.data),
      initialPageParam: 0,
      getNextPageParam: (last, pages) => {
        const loaded = pages.reduce((n, page) => n + page.items.length, 0);
        return loaded < last.total ? loaded : undefined;
      },
      refetchInterval: 60_000, // scheduler polls IMAP every 5 min; UI follows within a minute
    });

  // The contact filter is a server-side param (S8 backend addition) — with a
  // contact picked but none of their mails in this folder, the list is just empty.
  const visibleItems = useMemo(() => {
    if (filter === "contact" && contactId === null) return []; // picker open, nothing chosen yet
    return data?.pages.flatMap((p) => p.items) ?? [];
  }, [data, filter, contactId]);

  // Infinite scroll via IntersectionObserver (S8 spec item 2).
  useEffect(() => {
    const el = sentinelRef.current;
    if (!el) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries[0].isIntersecting && hasNextPage && !isFetchingNextPage) fetchNextPage();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);


  async function toggleStar(e: React.MouseEvent, id: number, starred: boolean) {
    e.stopPropagation();
    try {
      await api.patch(`/mail/${id}`, { starred: !starred });
      queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
    } catch {
      toast("Could not update the star.", "error");
    }
  }

  return (
    <div className="flex flex-col h-full">
      {/* Four control rows stood between the header and the first mail on a
          phone (23-D, the operator’s phone test). `data-chrome` so the audit's
          chrome-share check can see them at all — it reads declared regions,
          and a hand-built toolbar that never declared itself was invisible to
          the one check meant to find exactly this. */}
      <div data-chrome="toolbar" className="contents">
      {/* Folder switch.
          `flex-wrap` is a leftover with a reason to stay: until SNAG-1 this row
          also carried "⟳ Sync" and "+ New mail", and in a ~400px column three
          folder pills plus two buttons broke mid-label (screenshots from the operator,
          2026-08-09). The buttons moved to the page header; the wrap stays so a
          narrower column or a larger text scale still cannot force the Segmented
          into a scrollbar. */}
      <div className="flex flex-wrap items-center gap-2 pb-2">
        <Segmented
          value={folder}
          options={[
            { value: "INBOX", label: "Inbox" },
            { value: "Sent", label: "Sent" },
            { value: "TRASH", label: "Trash" },
          ]}
          onChange={onFolderChange}
          size="sm"
          ariaLabel="Folder"
        />
        {/* SNAG-1: "⟳ Sync" and "+ New mail" used to sit here and did not fit.
            This column is ~400px on a laptop; with three folder pills the row
            wrapped and both actions dropped onto a second line, below the
            folder switch, where nobody looks for a primary action. They now
            live in the page header (MailPage), which is where the design rule
            puts a screen primary action anyway. */}
      </div>

      <FilterSheet activeCount={activeFilterCount}>
      {isMobile && (
        <Button className="w-full" onClick={sync} disabled={syncing}>
          {syncing ? "Syncing…" : "⟳ Sync now"}
        </Button>
      )}
      <MailboxSwitcher accounts={accounts} value={accountKey} onChange={onAccountChange} />

      {/* Search */}
      <Input
        type="text"
        dense
        fluid
        value={searchInput}
        onChange={(e) => setSearchInput(e.target.value)}
        placeholder="Search subject and body…"
        className="w-full mb-2"
      />

      {/* Filter tabs. The third copy of the counting chip found in 23-B, after
          Contacts and Finance — same class string, same tones, same
          tabular-nums count. It lives in @/components/ui now. */}
      <div className="flex gap-1 mb-2 flex-wrap">
        {FILTER_TABS.map((t) => {
          const count =
            t.key === "unread" && data?.pages[0] && data.pages[0].unread > 0
              ? data.pages[0].unread
              : undefined;
          return (
            <FilterChip
              key={t.key}
              label={t.label}
              count={count}
              active={filter === t.key}
              onToggle={() => onFilterChange(t.key, t.key === "contact" ? contactId : null)}
            />
          );
        })}
      </div>
      {filter === "contact" && (
        <div className="mb-2">
          <ContactPicker contactId={contactId} onPick={(id) => onFilterChange("contact", id)} />
        </div>
      )}
      </FilterSheet>
      </div>

      {/* List */}
      <div className="flex-1 overflow-y-auto -mx-1 px-1">
        {isLoading && <p className="text-xs text-gray-400 py-4 text-center">Loading…</p>}
        {!isLoading && visibleItems.length === 0 && (
          <div className="text-xs text-gray-400 py-6 text-center space-y-2 px-3">
            <p>{folder === "TRASH" ? "Nothing deleted." : "No mails here."}</p>
            {!search && (filter === "all" || filter === "unread") && (
              <EmptyInboxHint accounts={accounts} />
            )}
          </div>
        )}
        <ul className="space-y-1">
          {visibleItems.map((mail) => {
            const unread = mail.read_at === null && mail.imap_folder === "INBOX";
            // Shown on every row as soon as a second mailbox exists — including
            // while the switcher is filtering. The first version hid it when
            // filtered, on the theory that the header already said which
            // mailbox; in practice the header is far from the row you are
            // reading, and "which of my addresses was this sent to" is the
            // question people actually ask of a list.
            const rowAccount =
              accounts.length > 1
                ? accounts.find((a) => a.account_key === mail.account_key)
                : undefined;
            return (
              <li key={mail.id}>
                <button
                  onClick={() => onSelect(mail.id)}
                  className={`w-full text-left rounded-lg px-3 py-2 border transition-colors ${
                    selectedId === mail.id
                      ? "bg-accent-50 border-accent-300"
                      : "bg-card border-gray-100 hover:border-gray-300"
                  }`}
                >
                  <div className="flex items-center gap-1.5">
                    {unread && <span className="w-2 h-2 rounded-full bg-accent-600 flex-shrink-0" title="Unread" />}
                    <span className={`text-xs truncate ${unread ? "font-semibold text-gray-900" : "text-gray-700"}`}>
                      {senderLabel(mail)}
                    </span>
                    <span className="text-xs text-gray-400 ml-auto flex-shrink-0">{formatMailDate(mail.received_at)}</span>
                    <span
                      role="button"
                      tabIndex={0}
                      onClick={(e) => toggleStar(e, mail.id, mail.starred)}
                      onKeyDown={(e) => { if (e.key === "Enter") toggleStar(e as unknown as React.MouseEvent, mail.id, mail.starred); }}
                      className={`flex-shrink-0 cursor-pointer ${mail.starred ? "text-amber-400" : "text-gray-400 hover:text-amber-400"}`}
                      title={mail.starred ? "Unstar" : "Star"}
                    >
                      ★
                    </span>
                  </div>
                  <p className={`text-xs truncate mt-0.5 ${unread ? "font-medium text-gray-900" : "text-gray-600"}`}>
                    {/* Shared-inbox semantics (D29): once ANY of the three
                        users replies, everyone sees the ↩ here. */}
                    {mail.replied_at && (
                      <span className="text-emerald-600 mr-1" title="Replied, visible to everyone">↩</span>
                    )}
                    {mail.subject || "(no subject)"}
                    {mail.attachment_count > 0 && <span className="text-gray-400 ml-1">📎</span>}
                  </p>
                  {mail.snippet && <p className="text-xs text-gray-400 truncate mt-0.5">{mail.snippet}</p>}
                  {rowAccount && (
                    <span className="flex mt-1">
                      <MailboxBadge account={rowAccount} size="xs" />
                    </span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
        <div ref={sentinelRef} className="h-6" />
        {isFetchingNextPage && <p className="text-xs text-gray-400 text-center pb-2">Loading more…</p>}
      </div>
    </div>
  );
}
