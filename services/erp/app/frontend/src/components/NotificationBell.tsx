import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import Icon from "@/components/Icon";
import { Badge, Button, ICON_BUTTON, Sheet, TOUCH_TARGET, cx } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import type {
  NotificationFeed,
  NotificationItem,
  NotificationSourceKey,
} from "@/lib/types";

/** The header bell (Session 23-A).
 *
 *  Everything here is DERIVED server-side, which shapes two things about this
 *  component that would otherwise look odd:
 *
 *  - There is no "dismiss" on a line. An item disappears when the fact behind
 *    it stops being true — finish the task, approve the leave — and a dismiss
 *    button would promise a per-item state the backend deliberately does not
 *    keep.
 *  - "Mark all as read" writes ONE timestamp. Anything that became true before
 *    that instant is read from then on, including items that arrive in the list
 *    later but happened earlier (an invoice that went overdue last week).
 *
 *  Mail and Streams are absent on purpose: both badge in the sidebar already,
 *  and the operator’s rule (2026-08-01) is that the menu and the header never announce
 *  the same thing twice. */

const POLL_MS = 60_000;

/** Where "N more in X" goes. The screen that holds the full list, not a
 *  filtered view of it: the point of the link is to leave the panel behind. */
const MODULE_ROUTES: Record<NotificationSourceKey, string> = {
  tasks: "/",
  bookings: "/rentals",
  finance: "/finance",
  staff_inbox: "/staff/inbox",
  // Contacts rather than a queue screen of its own: a suggestion is answered on
  // the contact it is about, where the note it would become already lives.
  suggestions: "/contacts",
  // NL-WEB-1: unreadable website sign-ups and bounces, settled on the list
  // of what arrived from the website.
  newsletter: "/marketing?intake=1",
  // UPD-1 (admins only): where the "Update now" button lives. Missing until
  // 2026-11-23, when the type gained the key and the compiler asked for it.
  updates: "/settings/instance",
};

function relative(iso: string): string {
  const then = new Date(iso).getTime();
  const days = Math.floor((Date.now() - then) / 86_400_000);
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 7) return `${days} days ago`;
  if (days < 30) return `${Math.floor(days / 7)}w ago`;
  return `${Math.floor(days / 30)}mo ago`;
}

function Row({ item, onGo }: { item: NotificationItem; onGo: (url: string) => void }) {
  return (
    <button
      type="button"
      onClick={() => onGo(item.url)}
      className={`w-full text-left px-3 py-2.5 rounded-lg transition-colors hover:bg-card-raised focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 ${
        item.unread ? "bg-card-raised/60" : ""
      }`}
    >
      <div className="flex items-start gap-2">
        {/* The unread mark is a dot, not a colour on the text: the text still
            has to clear AA whether it is new or not. */}
        <span
          aria-hidden
          className={`mt-1.5 w-1.5 h-1.5 rounded-full flex-shrink-0 ${
            item.unread ? "bg-accent-500" : "bg-transparent"
          }`}
        />
        <span className="min-w-0 flex-1">
          <span
            className={`block text-sm truncate ${
              item.severity === "warn" ? "text-amber-700" : "text-gray-800"
            }`}
          >
            {item.title}
          </span>
          {item.detail && (
            <span className="block text-xs text-gray-400 truncate">{item.detail}</span>
          )}
          <span className="mt-0.5 flex items-center gap-2">
            <span className="text-xs text-gray-400">{relative(item.since)}</span>
            {item.tenant_name && (
              <span className="text-xs text-gray-400">· {item.tenant_name}</span>
            )}
          </span>
        </span>
      </div>
    </button>
  );
}

export default function NotificationBell() {
  const [open, setOpen] = useState(false);
  const isMobile = useIsMobile();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);

  const { data, isLoading } = useQuery<NotificationFeed>({
    queryKey: ["notifications"],
    queryFn: () => api.get("/notifications").then((r) => r.data),
    refetchInterval: POLL_MS,
    staleTime: POLL_MS - 5_000,
  });

  const markSeen = useMutation({
    mutationFn: () => api.post("/notifications/seen").then((r) => r.data),
    // The endpoint answers with the fresh feed, so the badge clears without a
    // second round trip.
    onSuccess: (fresh: NotificationFeed) => qc.setQueryData(["notifications"], fresh),
  });

  // Close on outside click and on Escape. Both, because a panel that only
  // closes one way strands whoever reached for the other.
  useEffect(() => {
    // On a phone the sheet closes itself, by its own scrim.
    if (!open || isMobile) return;
    function onDown(e: MouseEvent) {
      const target = e.target as Node;
      if (panelRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setOpen(false);
        buttonRef.current?.focus();
      }
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, isMobile]);

  const unread = data?.unread ?? 0;
  const visible = (data?.sources ?? []).filter((s) => s.available);
  const blocked = (data?.sources ?? []).filter((s) => !s.available);
  const total = visible.reduce((sum, s) => sum + s.items.length, 0);

  function go(url: string) {
    setOpen(false);
    navigate(url);
  }

  const markAll = unread > 0 && (
    <Button variant="ghost" size="sm" onClick={() => markSeen.mutate()} disabled={markSeen.isPending}>
      Mark all as read
    </Button>
  );
  const list = (
    <div className="flex-1 overflow-y-auto p-2 space-y-3">
      {isLoading && <p className="px-2 py-4 text-sm text-gray-400">Loading…</p>}

      {!isLoading && total === 0 && (
        <p className="px-2 py-6 text-sm text-gray-400 text-center">
          Nothing needs you right now.
        </p>
      )}

      {visible
        .filter((source) => source.items.length > 0)
        .map((source) => {
          const hidden = source.total - source.items.length;
          return (
            <div key={source.key}>
              <div className="px-3 pb-1 flex items-baseline justify-between gap-2">
                <span className="text-xs font-medium uppercase tracking-wide text-gray-400">
                  {source.label}
                </span>
                {/* Never truncate in silence: a list that stops without
                    saying so reads as "that is everything". */}
                {hidden > 0 && (
                  <span className="text-xs text-gray-400">
                    {source.items.length} of {source.total}
                  </span>
                )}
              </div>
              <div className="space-y-0.5">
                {source.items.map((item) => (
                  <Row key={item.key} item={item} onGo={go} />
                ))}
                {hidden > 0 && (
                  <button
                    type="button"
                    onClick={() => go(MODULE_ROUTES[source.key])}
                    className={cx(
                      "w-full text-left px-3 py-1.5 text-xs text-accent-700 hover:underline rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                      // 28px, stacked against the row above it (23-D). A
                      // closed panel is not in the DOM, which is why five
                      // sessions of route sweeps never saw these two.
                      TOUCH_TARGET,
                      "flex items-center",
                    )}
                  >
                    {hidden} more in {source.label} →
                  </button>
                )}
              </div>
            </div>
          );
        })}

      {/* An unavailable source says so rather than vanishing. Without it a
          user who lost a module reads a quiet bell as a quiet week. */}
      {blocked.length > 0 && (
        <div className="px-3 pt-1 flex flex-wrap gap-1.5">
          {blocked.map((source) => (
            <Badge key={source.key} tone="neutral" title="You do not have this module">
              {source.label} hidden
            </Badge>
          ))}
        </div>
      )}
    </div>
  );
  const footer = (
    <div className="flex items-center justify-between gap-2 px-3 py-2 border-t border-border">
      <button
        type="button"
        onClick={() => go("/settings/profile")}
        className={cx(
          "text-xs text-gray-400 hover:text-gray-800 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
          TOUCH_TARGET,
          "inline-flex items-center",
        )}
      >
        Choose what appears here
      </button>
      {isMobile && markAll}
    </div>
  );

  return (
    <div className="relative">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label={unread > 0 ? `Notifications, ${unread} unread` : "Notifications"}
        aria-expanded={open}
        aria-haspopup="dialog"
        className={ICON_BUTTON}
      >
        <span className="relative">
          <Icon name="bell" className="w-5 h-5" />
          {unread > 0 && (
            <span className="absolute -right-2 -top-1.5 min-w-4 h-4 px-1 rounded-full bg-accent-fill text-accent-fg text-xs font-semibold leading-4 text-center">
              {unread > 9 ? "9+" : unread}
            </span>
          )}
        </span>
      </button>

      {open && isMobile && (
        <Sheet title="Notifications" onClose={() => setOpen(false)} flush>
          {list}
          {footer}
        </Sheet>
      )}
      {open && !isMobile && (
        <div
          ref={panelRef}
          role="dialog"
          aria-label="Notifications"
          className="absolute right-0 mt-2 w-[22rem] max-h-[70vh] flex flex-col rounded-xl border border-border bg-card shadow-overlay z-40"
        >
          <div className="flex items-center justify-between gap-2 px-3 py-2.5 border-b border-border">
            <span className="text-sm font-medium text-gray-800">Notifications</span>
            {markAll}
          </div>
          {list}
          {footer}
        </div>
      )}
    </div>
  );
}
