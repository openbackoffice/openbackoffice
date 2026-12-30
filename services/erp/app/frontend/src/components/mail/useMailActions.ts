import { useCallback, useMemo } from "react";
import { useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InboxResponse, MailAccount, MailDetail, MailListItem } from "@/lib/types";
import { changeInPages } from "@/lib/mailPages";
import { useToast } from "@/components/Toast";

type Mail = Pick<MailListItem, "id" | "account_key" | "imap_folder">;

/** Read, star, trash: what one does to a mail without opening a form.
 *
 *  Each of them shows its result at once and asks the server afterwards
 *  (2026-12-30). They used to wait for the answer and then for a fresh list, so
 *  on a phone line a tap did nothing visible for a second. If the server says no,
 *  the old state comes back and a message says why.
 *
 *  Moving to Trash has a way back in its message instead of a question before it:
 *  it is one flag on our row, nothing on the mail server is touched. */
export function useMailActions(accounts: MailAccount[]) {
  const queryClient = useQueryClient();
  const toast = useToast();

  const change = useCallback(
    async (
      id: number,
      body: Record<string, boolean>,
      item: (mail: MailListItem) => MailListItem | null,
      failed: string,
    ): Promise<boolean> => {
      // A list on its way from before the tap would put the old state back.
      await queryClient.cancelQueries({ queryKey: ["mail-inbox"] });
      const lists = queryClient.getQueriesData<InfiniteData<InboxResponse>>({ queryKey: ["mail-inbox"] });
      const detail = queryClient.getQueryData<MailDetail>(["mail-detail", id]);
      for (const [key, data] of lists) {
        if (data) queryClient.setQueryData(key, changeInPages(data, id, item));
      }
      if (detail) {
        const next = item(detail);
        queryClient.setQueryData(["mail-detail", id], {
          ...detail,
          ...(next ?? {}),
          ...("soft_deleted" in body ? { soft_deleted: body.soft_deleted } : {}),
        });
      }
      try {
        await api.patch(`/mail/${id}`, body);
        return true;
      } catch {
        for (const [key, data] of lists) queryClient.setQueryData(key, data);
        if (detail) queryClient.setQueryData(["mail-detail", id], detail);
        toast(failed, "error");
        return false;
      } finally {
        void queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
        void queryClient.invalidateQueries({ queryKey: ["mail-unread-badge"] });
      }
    },
    [queryClient, toast],
  );

  return useMemo(() => {
    const setRead = (mail: Mail, read: boolean) =>
      change(
        mail.id,
        { read },
        (m) => ({ ...m, read_at: read ? new Date().toISOString() : null }),
        "Could not change that. The mail is as it was.",
      );

    const setStarred = (mail: Mail, starred: boolean) =>
      change(mail.id, { starred }, (m) => ({ ...m, starred }), "Could not update the star.");

    async function restore(mail: Mail) {
      const done = await change(
        mail.id,
        { soft_deleted: false },
        () => null,
        "Could not restore the mail. It is still in Trash.",
      );
      if (done) toast("Restored.");
    }

    async function trash(mail: Mail) {
      // Say who it disappears for. On a shared mailbox the flag sits on the mail
      // row, so this hides it for the whole team, the same way one person's reply
      // marks it answered for everyone.
      const personal = accounts.find((a) => a.account_key === mail.account_key)?.scope === "personal";
      const done = change(
        mail.id,
        { soft_deleted: true },
        () => null,
        "Could not delete the mail. It is back in the list.",
      );
      toast(personal ? "Moved to Trash." : "Moved to Trash, for everyone on this mailbox.", "success", {
        label: "Undo",
        // The first request may still be on its way when "Undo" is pressed.
        onClick: () => void done.then((moved) => (moved ? restore(mail) : undefined)),
      });
      return done;
    }

    return { setRead, setStarred, trash, restore };
  }, [accounts, change, toast]);
}
