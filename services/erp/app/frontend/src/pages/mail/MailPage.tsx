import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { MailAccount, MailDetail } from "@/lib/types";
import { textToEditorHtml } from "@/lib/mailFormat";
import { forwardQuoteHtml, replyQuoteHtml } from "@/lib/mailQuote";
import { sanitizeMailHtml } from "@/components/mail/sanitize";
import { useToast } from "@/components/Toast";
import MailList, { type MailFilter } from "@/components/mail/MailList";
import MailContent from "@/components/mail/MailContent";
import ReplyEditor, { type ComposeKind, type ReplyEditorHandle } from "@/components/mail/ReplyEditor";
import { useMailSync } from "@/components/mail/useMailSync";
import AiReplyCard from "@/components/mail/AiReplyCard";
import ContextCard from "@/components/mail/ContextCard";
import { useMailDraft, type MailDraft } from "@/components/mail/useMailDraft";
import { Button, PageHeader, cx } from "@/components/ui";

// Session 8 — the mail workspace: three columns (list / content / AI+context),
// below 1280px the right column folds into a toggleable overlay. All view
// state lives in URL query params (project rule); drafts persist per mail in
// localStorage and survive tab switches.

interface ComposerState {
  kind: ComposeKind;
  parent: MailDetail | null;
  /** Prefills applied once, only into empty fields of the (possibly restored) draft. */
  seed: Partial<MailDraft> | null;
}

function draftKeyFor(composer: ComposerState): string {
  if (composer.kind === "forward") return `mail-draft-fwd-${composer.parent!.id}`;
  if (composer.kind === "new") return "mail-draft-new";
  return `mail-draft-${composer.parent!.id}`;
}

export default function MailPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [composer, setComposer] = useState<ComposerState | null>(null);
  // SNAG-1: both mail actions live in the page header now. They used to sit in
  // the list column, which is ~400px wide, where they wrapped onto a second
  // line under the folder switch.
  const { sync, syncing } = useMailSync();
  const [forwardFiles, setForwardFiles] = useState<File[]>([]);
  const [showAiPanel, setShowAiPanel] = useState(false); // <xl overlay toggle
  const editorRef = useRef<ReplyEditorHandle | null>(null);

  const folder = searchParams.get("folder") ?? "INBOX";
  const filter = (searchParams.get("filter") ?? "all") as MailFilter;
  const contactId = searchParams.get("contact") ? Number(searchParams.get("contact")) : null;
  const search = searchParams.get("search") ?? "";
  const selectedId = searchParams.get("mail") ? Number(searchParams.get("mail")) : null;
  // D97: absent = all mailboxes. In the URL like every other view state, so a
  // link to "the tenant A inbox" is a link and not a click path.
  const accountKey = searchParams.get("mailbox");

  // The mailboxes this user may work with — one query, shared by the switcher,
  // the row badges and the sender picker.
  const { data: accounts = [] } = useQuery<MailAccount[]>({
    queryKey: ["mail-accounts"],
    queryFn: () => api.get("/mail/accounts").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  const setParam = useCallback((patch: Record<string, string | null>) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const [key, value] of Object.entries(patch)) {
        if (value === null || value === "") next.delete(key);
        else next.set(key, value);
      }
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  const draftKey = composer ? draftKeyFor(composer) : selectedId !== null ? `mail-draft-${selectedId}` : null;
  const { draft, update, clear } = useMailDraft(draftKey);

  // Apply composer seed once — only into fields the restored draft left empty.
  useEffect(() => {
    if (!composer?.seed) return;
    const patch: Partial<MailDraft> = {};
    if (composer.seed.cc && !draft.cc) patch.cc = composer.seed.cc;
    if (composer.seed.to && !draft.to) patch.to = composer.seed.to;
    if (composer.seed.subject && !draft.subject) patch.subject = composer.seed.subject;
    if (composer.seed.body_html && !draft.body_html) patch.body_html = composer.seed.body_html;
    if (composer.seed.account_key && !draft.account_key) patch.account_key = composer.seed.account_key;
    if (Object.keys(patch).length > 0) update(patch);
    setComposer((c) => (c ? { ...c, seed: null } : c));
  }, [composer, draft, update]);

  function openReply(mail: MailDetail, kind: "reply" | "reply-all") {
    // The original goes under the reply, the same way a forward carries it
    // (the operator, 2026-12-07: "the original mail is missing in the reply").
    const seed: Partial<MailDraft> = { body_html: replyQuoteHtml(mail, sanitizeMailHtml) };
    if (kind === "reply-all") {
      // Everyone on the original except the sender (the server sets To=sender).
      // Our own mailbox address may remain — the cc field stays editable.
      const cc = [...mail.to_addrs, ...mail.cc_addrs].filter((a) => a !== mail.from_addr);
      seed.cc = cc.join(", ");
    }
    setForwardFiles([]);
    setComposer({ kind, parent: mail, seed });
  }

  async function openForward(mail: MailDetail) {
    // Re-attach the originals: fetch through the auth'd endpoint, send as new
    // uploads (there is no server-side forward — /send is generic, S7 note).
    let files: File[] = [];
    if (mail.attachments.length > 0) {
      toast("Preparing forward, loading original attachments…");
      const results = await Promise.all(mail.attachments.map(async (att) => {
        try {
          const { data } = await api.get(`/mail/attachments/${att.id}/download`, { responseType: "blob" });
          return new File([data], att.filename, { type: att.mime_type });
        } catch {
          toast(`Attachment "${att.filename}" could not be loaded; forward continues without it.`, "error");
          return null;
        }
      }));
      files = results.filter((f): f is File => f !== null);
    }
    const quoted = forwardQuoteHtml(mail, sanitizeMailHtml);
    setForwardFiles(files);
    setComposer({
      kind: "forward",
      parent: mail,
      seed: {
        subject: mail.subject?.toLowerCase().startsWith("fwd:") ? mail.subject : `Fwd: ${mail.subject ?? ""}`.trim(),
        body_html: quoted,
      },
    });
  }

  function openCompose(seed?: Partial<MailDraft>) {
    setForwardFiles([]);
    // Composing while one mailbox is selected sends from that mailbox — the
    // switcher is the closest thing to a stated intent the screen has.
    setComposer({
      kind: "new",
      parent: null,
      seed: { ...(accountKey ? { account_key: accountKey } : {}), ...seed },
    });
  }

  // ?compose=1&to=… opens the composer prefilled (extra round, 2026-07-29).
  // This is what makes "New email" on a contact page a plain link rather than a
  // second composer built into the CRM: one composer, one draft store, one set
  // of rules about which mailbox a mail leaves from.
  useEffect(() => {
    if (searchParams.get("compose") !== "1") return;
    openCompose({ to: searchParams.get("to") ?? "" });
    // Consumed immediately: a reload must not reopen a composer over a draft
    // the user has since abandoned, and the URL should read as "the mailbox".
    setParam({ compose: null, to: null });
    // Mount-only on purpose — setParam clears the trigger, so there is nothing
    // for a re-run to react to.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function closeComposer(dirty: boolean) {
    if (dirty) {
      const discard = window.confirm("Discard this draft?\n\nCancel keeps it; it reopens the next time you reply to this mail.");
      if (discard) clear();
      else toast("Draft kept.");
    }
    setComposer(null);
  }

  function onSent() {
    clear();
    setComposer(null);
    setForwardFiles([]);
    queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
    if (composer?.parent) {
      queryClient.invalidateQueries({ queryKey: ["mail-detail", composer.parent.id] });
      queryClient.invalidateQueries({ queryKey: ["mail-thread", composer.parent.thread_id] });
    }
  }

  /** AI draft → editor. Opens a reply composer first if none is open.
   *  The quote under the body stays: the editor keeps it when it is open, and
   *  a reply opened from here gets it like any other reply. */
  function applyAiDraft(text: string) {
    const html = textToEditorHtml(text);
    if (composer && editorRef.current) {
      editorRef.current.setBodyHtml(html);
      return;
    }
    if (selectedId === null) {
      update({ body_html: html });
      return;
    }
    // Draft is written for the selected mail — open its reply composer. The
    // draft key is the same with and without the composer, so writing the
    // body before opening lands in the reply draft.
    api.get<MailDetail>(`/mail/${selectedId}`).then(
      (r) => {
        update({ body_html: html + replyQuoteHtml(r.data, sanitizeMailHtml) });
        setComposer({ kind: "reply", parent: r.data, seed: null });
      },
      // Without the mail there is no quote, but the draft is not lost.
      () => update({ body_html: html }),
    );
  }

  function currentDraftText(): string {
    if (composer && editorRef.current) return editorRef.current.getBodyText();
    return draft.body_html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
  }

  const aiTargetId = composer?.parent?.id ?? selectedId;

  const rightColumn = (
    <div className="flex flex-col gap-3 h-full min-h-0">
      <AiReplyCard
        mailId={aiTargetId}
        draft={draft}
        onInstructionsChange={(instructions) => update({ instructions })}
        onDraft={applyAiDraft}
        getCurrentDraftText={currentDraftText}
      />
      <div className="flex-1 min-h-0">
        <ContextCard
          context={draft.context}
          onChange={(context) => update({ context })}
          currentMailId={aiTargetId}
        />
      </div>
    </div>
  );

  return (
    // Mail was the one module without a page title (the operator, 2026-07-26). The
    // three columns still own the rest of the height: the header is a fixed
    // row, the column strip is `flex-1 min-h-0`, so the list and the reading
    // pane keep scrolling inside themselves rather than growing the page.
    // Everything else about this screen is package (f) in 14-C, including the
    // compose action, which stays where it is rather than becoming a second
    // primary button up here.
    <div className="flex flex-col gap-4 h-full min-h-0">
      {/* The AI panel's opener lives HERE below xl since 23-B, not as a
          floating button over the list. As a `fixed bottom-5 right-5` control
          it sat exactly where the list keeps its star toggles and covered the
          bottom row's — and no amount of bottom padding fixes that, because a
          floating button covers whatever scrolls under it, not just the last
          row. The page header has an actions slot; a screen does not need an
          overlay to reach one button. */}
      <PageHeader
        title="Mail"
        actions={
          <>
            {/* Demoted from primary in SNAG-1: the design rule allows a screen
                exactly one primary action, and on this screen that is "+ New
                mail". Two filled buttons side by side answer "what do I do
                here?" with "either". */}
            <Button className="xl:hidden" onClick={() => setShowAiPanel(true)}>
              ✨ AI
            </Button>
            {/* Hidden below md, matching the decision this button already
                carried in the list column: the poller runs every five minutes,
                so on a phone it buys seconds and costs header width. The
                filter sheet still offers it there. */}
            <Button
              className="hidden md:inline-flex"
              onClick={sync}
              disabled={syncing}
              title="Pull new mail from the server now (it also syncs every 5 minutes)"
            >
              {syncing ? "Syncing…" : "⟳ Sync"}
            </Button>
            <Button variant="primary" onClick={() => openCompose()}>
              + New mail
            </Button>
          </>
        }
      />

      {/* Below md the three columns become ONE (D156, scope sync 23-B): the
          list until you pick something, the mail once you have, and a way back.
          Hidden rather than unmounted, so returning to the list keeps its
          scroll position and its place in an infinite feed — a rebuilt list
          that jumps to the top is the thing that makes a phone mail client feel
          broken. The selection already lives in `?mail=`, so Back is the
          browser's own history, not a second state machine. */}
      <div className="flex gap-4 flex-1 min-h-0">
        {/* LEFT — list (~25%; the whole screen below md) */}
        <div
          className={cx(
            "flex flex-col min-h-0 w-full md:w-[27%] md:min-w-64",
            selectedId !== null && "max-md:hidden",
          )}
        >
          <MailList
            folder={folder}
            filter={filter}
            contactId={contactId}
            search={search}
            selectedId={selectedId}
            accountKey={accountKey}
            accounts={accounts}
            onSelect={(id) => setParam({ mail: String(id) })}
            onFilterChange={(f, c) => setParam({ filter: f === "all" ? null : f, contact: c !== null ? String(c) : null })}
            onFolderChange={(f) => setParam({ folder: f === "INBOX" ? null : f, mail: null })}
            onSearchChange={(s) => setParam({ search: s })}
            // Switching mailbox clears the selection: the open mail usually
            // belongs to the one being switched away from, and a reading pane
            // showing something the list no longer contains reads as a bug.
            onAccountChange={(key) => setParam({ mailbox: key, mail: null })}
          />
        </div>

        {/* MIDDLE — content + composer (~45%) */}
        <div
          className={cx(
            "flex-1 min-w-0 flex flex-col min-h-0 md:border-l md:border-gray-200 md:pl-4",
            selectedId === null && !composer && "max-md:hidden",
          )}
        >
          {/* Only where the list is not also on screen. Above md both are, and
              a Back button that goes nowhere visible is worse than none.
              It clears the SELECTION only and never touches the composer: an
              open draft has its own discard rules (`closeComposer` asks when
              dirty), and a back arrow that silently threw away typed text would
              be the worst possible reading of "back". */}
          {selectedId !== null && (
            <button
              type="button"
              onClick={() => setParam({ mail: null })}
              className="md:hidden self-start mb-2 -ml-1 inline-flex items-center gap-1 min-h-[44px] px-2 text-sm text-gray-500 hover:text-gray-900"
            >
              <span aria-hidden>←</span> All mail
            </button>
          )}
          <div className="flex-1 overflow-y-auto min-h-0">
            {selectedId !== null ? (
              <MailContent
                mailId={selectedId}
                onReply={openReply}
                onForward={openForward}
                onDeleted={() => setParam({ mail: null })}
              />
            ) : (
              <div className="h-full flex items-center justify-center text-sm text-gray-400">
                Select a mail, or start a new one.
              </div>
            )}
          </div>
          {composer && (
            // min-h-0 lets the composer shrink to the column, so Send stays on
            // screen however long the quoted thread is (ReplyEditor scrolls
            // its text area instead).
            <div className="pt-3 min-h-0 flex flex-col">
              <ReplyEditor
                key={draftKey ?? "composer"}
                ref={editorRef}
                kind={composer.kind}
                parent={composer.parent}
                draft={draft}
                onDraftChange={update}
                onSent={onSent}
                onCancel={closeComposer}
                initialFiles={forwardFiles}
                accounts={accounts}
              />
            </div>
          )}
        </div>

        {/* RIGHT — AI + context (~28%), folds into an overlay below xl */}
        <div className="hidden xl:flex w-[28%] min-w-72 flex-col min-h-0">
          {rightColumn}
        </div>
      </div>

      {/* The overlay is `fixed`, so it sits outside the column strip. */}
      {showAiPanel && (
        <div className="xl:hidden fixed inset-0 z-40 bg-black/60" onClick={() => setShowAiPanel(false)}>
          <div
            className="absolute right-0 top-0 bottom-0 w-96 max-w-full bg-surface border-l border-border p-4 overflow-y-auto shadow-overlay"
            onClick={(e) => e.stopPropagation()}
          >
            <button onClick={() => setShowAiPanel(false)} className="text-xs text-gray-400 hover:text-gray-700 mb-2">
              ✕ Close
            </button>
            {rightColumn}
          </div>
        </div>
      )}
    </div>
  );
}
