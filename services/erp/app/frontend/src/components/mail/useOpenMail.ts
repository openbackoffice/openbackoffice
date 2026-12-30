import { useEffect, useMemo, useRef } from "react";
import { useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InboxResponse, MailDetail, MailListItem } from "@/lib/types";
import type { useMailActions } from "@/components/mail/useMailActions";

/** The mail that is open, and the conversation around it.
 *
 *  `head` is there at once: who, when and what about stand in the list the tap
 *  came from. Only the text has to be fetched, and "Loading…" on an empty screen
 *  for something that was readable a moment ago is what made the app feel slow
 *  (2026-12-30). */
export function useOpenMail(mailId: number, actions: ReturnType<typeof useMailActions>) {
  const queryClient = useQueryClient();
  const { data: mail, isError, refetch } = useQuery<MailDetail>({
    queryKey: ["mail-detail", mailId],
    queryFn: () => api.get(`/mail/${mailId}`).then((r) => r.data),
  });
  const { data: thread } = useQuery<MailDetail[]>({
    queryKey: ["mail-thread", mail?.thread_id],
    queryFn: () => api.get(`/mail/threads/${mail!.thread_id}`).then((r) => r.data),
    enabled: !!mail,
  });

  const fromList = useMemo<MailListItem | undefined>(
    () =>
      queryClient
        .getQueriesData<InfiniteData<InboxResponse>>({ queryKey: ["mail-inbox"] })
        .flatMap(([, data]) => data?.pages.flatMap((p) => p.items) ?? [])
        .find((m) => m.id === mailId),
    [queryClient, mailId],
  );

  /* Opening an unread inbox mail marks it read (S8 spec item 2) — but ONCE per
   * opening (FB10 Teil 2b).
   *
   * Without the guard this effect and the "Mark unread" button fought each
   * other, and the button lost: the click PATCHes {read:false}, the mail comes
   * back with `read_at === null`, the `mail` dependency changes, and the effect
   * immediately PATCHes {read:true} again. Measured in the browser at ~330ms —
   * fast enough that it looked like the click had simply not registered.
   *
   * The ref records the mail this component has already DECIDED about, and
   * "decided" has to include deciding NOT to mark — that is the whole fix, and
   * the first attempt got it wrong. Storing the id only when it actually
   * patched left the ref empty for a mail that was already read on opening, so
   * the click that turned it unread was the first unread state the effect ever
   * saw, and it dutifully marked it read again.
   *
   * Keying on the id rather than a bare boolean keeps the feature intact:
   * re-opening the mail LATER still marks it read. What must not happen is
   * marking it again while the person is still looking at the mail they just
   * marked unread. No reset effect, so there is no effect ordering to get wrong.
   */
  const decidedFor = useRef<number | null>(null);
  useEffect(() => {
    if (!mail || decidedFor.current === mail.id) return;
    decidedFor.current = mail.id;
    if (mail.read_at !== null || mail.imap_folder !== "INBOX") return;
    void actions.setRead(mail, true);
  }, [mail, actions]);

  return {
    mail,
    head: mail ?? fromList,
    failed: isError && !mail,
    retry: () => void refetch(),
    /** Newest first, without the one that is open. */
    others: useMemo(
      () =>
        (thread ?? [])
          .filter((m) => m.id !== mailId)
          .sort((a, b) => b.received_at.localeCompare(a.received_at)),
      [thread, mailId],
    ),
  };
}
