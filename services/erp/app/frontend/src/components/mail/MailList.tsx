import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InboxResponse, MailAccount, MailListItem, Person } from "@/lib/types";
import { useIsMobile } from "@/lib/useIsMobile";
import { usePullToRefresh } from "@/lib/usePullToRefresh";
import Icon from "@/components/Icon";
import SwipeRow from "@/components/SwipeRow";
import { DesktopMailRow, PhoneMailRow, isUnread } from "@/components/mail/MailRow";
import type { useMailActions } from "@/components/mail/useMailActions";
import { Button, FilterChip, Input, RowList, Segmented, Sheet, SkeletonRows, cx } from "@/components/ui";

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
  actions: ReturnType<typeof useMailActions>;
  /** The mails as they stand on the screen, for stepping through them. */
  shown: RefObject<MailListItem[]> & { current: MailListItem[] | null };
  searchField: RefObject<HTMLInputElement>;
  onSelect: (id: number) => void;
  onFilterChange: (filter: MailFilter, contactId: number | null) => void;
  onSearchChange: (search: string) => void;
  /** A mail left the list by a button of its own row. */
  onTrash: (mail: MailListItem) => void;
  onSync: () => void;
  syncing: boolean;
  /** Stands beside the search field of the desktop's list. */
  mailbox?: ReactNode;
}

/** CRM autocomplete for the Contact filter — persons only (mail links resolve
 *  to persons/companies, but a person picker covers the daily case). */
function ContactPicker({ onPick }: { onPick: (id: number) => void }) {
  const [term, setTerm] = useState("");
  const { data: persons } = useQuery<Person[]>({
    queryKey: ["mail-contact-search", term],
    queryFn: () => api.get("/persons", { params: { search: term } }).then((r) => r.data),
    enabled: term.length >= 2,
  });
  return (
    <div className="space-y-2">
      <Input
        value={term}
        onChange={(e) => setTerm(e.target.value)}
        placeholder="Whose mail? Type a name…"
        aria-label="Contact"
        autoFocus
      />
      {term.length >= 2 && persons && (
        <ul className="divide-y divide-border">
          {persons.length === 0 && <li className="px-1 py-2 text-sm text-gray-500">Nobody by that name.</li>}
          {persons.slice(0, 8).map((p) => (
            <li key={p.id}>
              <button
                type="button"
                onClick={() => onPick(p.id)}
                className="min-h-[44px] w-full rounded-lg px-1 py-1.5 text-left text-sm text-gray-800 hover:bg-card-raised md:min-h-0"
              >
                {p.first_name} {p.last_name}
                {p.primary_email && <span className="block truncate text-xs text-gray-500">{p.primary_email}</span>}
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
function Empty({ folder, narrowed, accounts }: { folder: string; narrowed: boolean; accounts: MailAccount[] }) {
  let text = "No mail here.";
  if (narrowed) text = "Nothing matches.";
  else if (folder === "TRASH") text = "Trash is empty.";
  else if (accounts.length === 0) {
    text =
      "No mailbox is connected yet. An admin adds the shared ones under Settings, Company, Integrations; your own goes in Settings, Profile.";
  }
  return <p className="px-6 py-12 text-center text-sm text-gray-500">{text}</p>;
}

/** The list of mails, for the page on a phone and for the column on a desktop.
 *  It is the content of this module, so everything around it stays small: one row
 *  of filters, and the search is the one in the header on a phone. */
export default function MailList({
  folder, filter, contactId, search, selectedId, accountKey, accounts, actions, shown, searchField,
  onSelect, onFilterChange, onSearchChange, onTrash, onSync, syncing, mailbox,
}: Props) {
  const queryClient = useQueryClient();
  const isMobile = useIsMobile();
  const list = useRef<HTMLDivElement | null>(null);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const [picking, setPicking] = useState(false);
  const [searchInput, setSearchInput] = useState(search);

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

  const { data, isPlaceholderData, isError, refetch, fetchNextPage, hasNextPage, isFetchingNextPage } =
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
      // The old list stays, faded, until the new one is there. It used to go
      // blank on every filter.
      placeholderData: (previous) => previous,
    });
  const { data: contact } = useQuery<Person>({
    queryKey: ["person", contactId],
    queryFn: () => api.get(`/persons/${contactId}`).then((r) => r.data),
    enabled: contactId !== null,
  });
  const contactName = contact ? `${contact.first_name} ${contact.last_name}`.trim() : "Contact";

  const mails = useMemo(() => data?.pages.flatMap((p) => p.items) ?? [], [data]);
  shown.current = mails;
  const unread = data?.pages[0]?.unread ?? 0;

  // Infinite scroll. The next page is asked for a screen ahead of the end.
  useEffect(() => {
    const el = sentinel.current;
    if (!el) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0].isIntersecting && hasNextPage && !isFetchingNextPage) void fetchNextPage();
      },
      { rootMargin: "600px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  // Stepping through the mails with the keyboard must not walk out of sight.
  useEffect(() => {
    if (isMobile || selectedId === null) return;
    list.current?.querySelector(`[data-mail="${selectedId}"]`)?.scrollIntoView({ block: "nearest" });
  }, [isMobile, selectedId]);

  // Fetch the mail while the finger is still down. That is a tenth of a second
  // on a phone, and on a good line it is the whole wait.
  const soon = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const onSoon = useCallback(
    (id: number) => {
      clearTimeout(soon.current);
      soon.current = setTimeout(
        () =>
          void queryClient.prefetchQuery({
            queryKey: ["mail-detail", id],
            queryFn: () => api.get(`/mail/${id}`).then((r) => r.data),
          }),
        isMobile ? 0 : 80,
      );
    },
    [queryClient, isMobile],
  );
  const select = useRef(onSelect);
  select.current = onSelect;
  const onOpen = useCallback((mail: MailListItem) => select.current(mail.id), []);

  const pull = usePullToRefresh(list, isMobile && selectedId === null, onSync);

  function pickFilter(next: MailFilter) {
    if (next === "contact") setPicking(true);
    else onFilterChange(next, null);
  }
  const filters: { value: MailFilter; label: string; count?: number }[] = [
    { value: "all", label: "All" },
    // Unread is a thing of the inbox; a sent mail has nobody to read it here.
    ...(folder === "INBOX"
      ? [{ value: "unread" as const, label: "Unread", count: unread > 0 ? unread : undefined }]
      : []),
    { value: "starred", label: "Starred" },
    { value: "contact", label: filter === "contact" && contactId !== null ? contactName : "Contact" },
  ];
  const picker = (
    <ContactPicker
      onPick={(id) => {
        setPicking(false);
        onFilterChange("contact", id);
      }}
    />
  );

  /** Which mailbox a mail came to. On every row as soon as there are two, also
   *  while one of them is selected: "which of my addresses was this sent to" is
   *  what people ask of a list, and the header is far from the line they read. */
  const accountOf = (mail: MailListItem) =>
    accounts.length > 1 ? accounts.find((a) => a.account_key === mail.account_key) : undefined;

  const swipes = (mail: MailListItem) => {
    if (folder === "TRASH") {
      return {
        right: { label: "Restore", icon: "undo" as const, removes: true, onSwipe: () => void actions.restore(mail) },
      };
    }
    const isNew = isUnread(mail);
    return {
      left: { label: "Trash", icon: "trash" as const, removes: true, onSwipe: () => onTrash(mail) },
      right:
        mail.imap_folder === "INBOX"
          ? {
              label: isNew ? "Read" : "Unread",
              icon: isNew ? ("mailOpen" as const) : ("mail" as const),
              onSwipe: () => void actions.setRead(mail, isNew),
            }
          : undefined,
    };
  };

  const tools = (mail: MailListItem) => [
    {
      label: mail.starred ? "Remove star" : "Star",
      icon: "star" as const,
      filled: mail.starred,
      onClick: () => void actions.setStarred(mail, !mail.starred),
    },
    ...(mail.imap_folder === "INBOX"
      ? [
          {
            label: isUnread(mail) ? "Mark read" : "Mark unread",
            icon: isUnread(mail) ? ("mailOpen" as const) : ("mail" as const),
            onClick: () => void actions.setRead(mail, isUnread(mail)),
          },
        ]
      : []),
    folder === "TRASH"
      ? { label: "Restore", icon: "undo" as const, onClick: () => void actions.restore(mail) }
      : { label: "Move to Trash", icon: "trash" as const, onClick: () => onTrash(mail) },
  ];

  const body = !data ? (
    isError ? (
      <div className="space-y-3 px-6 py-12 text-center text-sm text-gray-500">
        <p>The mails could not be loaded.</p>
        <Button onClick={() => void refetch()}>Try again</Button>
      </div>
    ) : (
      <SkeletonRows className={isMobile ? undefined : ""} />
    )
  ) : mails.length === 0 ? (
    <Empty folder={folder} narrowed={Boolean(search) || filter !== "all"} accounts={accounts} />
  ) : isMobile ? (
    <RowList label="Mails" className={cx("transition-opacity", isPlaceholderData && "opacity-50")}>
      {mails.map((mail) => (
        <li key={mail.id}>
          <SwipeRow {...swipes(mail)}>
            <PhoneMailRow
              mail={mail}
              account={accountOf(mail)}
              accounts={accounts}
              onOpen={onOpen}
              onSoon={onSoon}
            />
          </SwipeRow>
        </li>
      ))}
    </RowList>
  ) : (
    <ul aria-label="Mails" className={cx("divide-y divide-border transition-opacity", isPlaceholderData && "opacity-50")}>
      {mails.map((mail) => (
        <li key={mail.id}>
          <DesktopMailRow
            mail={mail}
            account={accountOf(mail)}
            accounts={accounts}
            onOpen={onOpen}
            onSoon={onSoon}
            selected={mail.id === selectedId}
            tools={tools(mail)}
          />
        </li>
      ))}
    </ul>
  );
  const end = (
    <>
      <div ref={sentinel} className="h-px" />
      {isFetchingNextPage && <p className="py-3 text-center text-xs text-gray-500">Loading more…</p>}
    </>
  );

  if (isMobile) {
    return (
      <>
        <div data-chrome="toolbar">
          <Segmented
            tabs
            ariaLabel="Which mails"
            value={filter}
            onChange={pickFilter}
            options={filters.map((f) => ({ value: f.value, label: f.count ? `${f.label} ${f.count}` : f.label }))}
          />
          {search && (
            <p className="mt-1 flex items-center gap-2 text-sm text-gray-500">
              <span className="min-w-0 truncate">Mails with “{search}”</span>
              <Button variant="ghost" size="sm" onClick={() => onSearchChange("")}>
                Clear
              </Button>
            </p>
          )}
        </div>
        <div ref={list} className="!mt-4">
          <PullHint pull={pull} syncing={syncing} />
          {body}
          {end}
        </div>
        {picking && (
          <Sheet title="Mails with a contact" onClose={() => setPicking(false)}>
            {picker}
          </Sheet>
        )}
      </>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <div data-chrome="toolbar" className="space-y-2 pb-3 pr-3">
        <div className="flex items-center gap-2">
          <div className="relative min-w-0 flex-1">
            <Icon name="search" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-gray-400" />
            <Input
              ref={searchField}
              type="search"
              fluid
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search mail"
              aria-label="Search mail"
              className="w-full !pl-9"
            />
          </div>
        {mailbox}
        </div>
        <div className="flex flex-wrap gap-1">
          {filters.map((f) => (
            <FilterChip
              key={f.value}
              label={f.label}
              count={f.count}
              active={filter === f.value}
              onToggle={() => pickFilter(f.value)}
            />
          ))}
        </div>
        {picking && (
          <div className="rounded-lg border border-border p-3">
            {picker}
            <Button size="sm" variant="ghost" className="mt-2" onClick={() => setPicking(false)}>
              Cancel
            </Button>
          </div>
        )}
      </div>
      <div ref={list} className="min-h-0 flex-1 overflow-y-auto border-t border-border">
        {body}
        {end}
      </div>
    </div>
  );
}

/** What the gap says that opens above the list while it is pulled. */
function PullHint({ pull, syncing }: { pull: number; syncing: boolean }) {
  if (pull === 0 && !syncing) return null;
  return (
    <div
      role="status"
      className="flex items-center justify-center gap-2 overflow-hidden text-xs text-gray-500"
      style={{ height: syncing && pull === 0 ? 40 : pull * 64 }}
    >
      <Icon
        name="refresh"
        className={cx("h-4 w-4", syncing && "animate-spin", !syncing && pull >= 1 && "text-accent-700")}
      />
      {syncing ? "Checking for mail…" : pull >= 1 ? "Let go to check" : "Pull to check"}
    </div>
  );
}
