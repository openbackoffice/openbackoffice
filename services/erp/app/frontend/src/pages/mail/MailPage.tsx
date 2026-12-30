import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { MailAccount, MailDetail, MailListItem } from "@/lib/types";
import { textToEditorHtml } from "@/lib/mailFormat";
import { forwardQuoteHtml, replyQuoteHtml } from "@/lib/mailQuote";
import { holdKeyboard } from "@/lib/holdKeyboard";
import { useShortcuts } from "@/lib/useShortcuts";
import { sanitizeMailHtml } from "@/components/mail/sanitize";
import { toEditorHtml } from "@/components/mail/editorSetup";
import { useToast } from "@/components/Toast";
import Icon from "@/components/Icon";
import MailList, { type MailFilter } from "@/components/mail/MailList";
import { MailScope, MailTitle, MailboxSelect } from "@/components/mail/MailFolders";
import MailContent, { type AnswerKind } from "@/components/mail/MailContent";
import MailShortcuts from "@/components/mail/MailShortcuts";
import ReplyEditor, { type ComposeKind, type ReplyEditorHandle } from "@/components/mail/ReplyEditor";
import { useMailActions } from "@/components/mail/useMailActions";
import { useMailSync } from "@/components/mail/useMailSync";
import { useAiDraft } from "@/components/mail/useAiDraft";
import AiReplyCard from "@/components/mail/AiReplyCard";
import ContextCard from "@/components/mail/ContextCard";
import { contextCount, useMailDraft, type MailDraft } from "@/components/mail/useMailDraft";
import { Button, ICON_BUTTON, PageHeader, Sheet, cx } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import { useStepBack } from "@/lib/useStepBack";
import { useVisualViewport } from "@/lib/useVisualViewport";

// The mail workspace (Session 8, weights redone 2026-12-30). All view state
// lives in URL query params (project rule); drafts persist per mail in
// localStorage and survive tab switches.
//
// On a desktop the list and the mail stand side by side. The third column, what
// the AI should know and how it should write, appears when somebody writes and
// not before: it took 28% of the width from a mail one only wanted to read.
//
// On a phone it is SCREENS, one at a time: the list, and over it the mail, with
// the reply as a panel under the mail it answers (MOB-MAIL). Each is a step in
// the browser history, so the back gesture does what it does everywhere else.

/** What this page puts into a history entry. */
interface MailHistory {
  /** Opened by a tap in the list, so the entry below this one IS the list. */
  fromList?: boolean;
  /** The composer is open on a phone. */
  composer?: boolean;
}

interface ComposerState {
  kind: ComposeKind;
  parent: MailDetail | null;
  /** Prefills applied once, only into empty fields of the (possibly restored) draft. */
  seed: Partial<MailDraft> | null;
  /** The AI writes the first draft; nobody is about to type. */
  byAi?: boolean;
}

const STILL_SENDING = "Still sending. You will be told when it is out.";

/** What somebody wrote, as one line of text. */
function plain(html: string): string {
  return html.replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ").replace(/\s+/g, " ").trim();
}

function replyQuote(mail: MailDetail): string {
  return toEditorHtml(replyQuoteHtml(mail, sanitizeMailHtml));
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
  const location = useLocation();
  const navigate = useNavigate();
  const history = (location.state ?? {}) as MailHistory;
  const isMobile = useIsMobile();
  const [composer, setComposer] = useState<ComposerState | null>(null);
  const { sync, syncing } = useMailSync();
  const [files, setFiles] = useState<File[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(0);
  /** Counts composers, so that files fetched for one never land in the next. */
  const composerRun = useRef(0);
  const [showAiPanel, setShowAiPanel] = useState(false); // <2xl only
  const [showShortcuts, setShowShortcuts] = useState(false);
  /** The list as it stands on the screen, and its search field. */
  const shown = useRef<MailListItem[]>([]);
  const searchField = useRef<HTMLInputElement | null>(null);
  const editorRef = useRef<ReplyEditorHandle | null>(null);
  /** Takes the "Draft kept." message away again. */
  const hideKept = useRef<() => void>(() => {});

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

  const actions = useMailActions(accounts);

  const setParam = useCallback((patch: Record<string, string | null>) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      for (const [key, value] of Object.entries(patch)) {
        if (value === null || value === "") next.delete(key);
        else next.set(key, value);
      }
      return next;
    }, { replace: true, state: location.state });
  }, [setSearchParams, location.state]);

  const stepBack = useStepBack();

  function selectMail(id: number) {
    const next = new URLSearchParams(searchParams);
    next.set("mail", String(id));
    // List → mail is a step; mail → mail (desktop, both on screen) is not, or
    // Back would walk through every mail of the morning.
    if (selectedId === null) navigate({ search: next.toString() }, { state: { fromList: true } });
    else navigate({ search: next.toString() }, { replace: true, state: location.state });
  }

  function leaveMail() {
    const clearSelection = () => setParam({ mail: null });
    if (isMobile && history.fromList) stepBack(clearSelection);
    else clearSelection();
  }

  /** The one after or before the open mail. */
  function neighbour(by: 1 | -1): number | null {
    const at = shown.current.findIndex((m) => m.id === selectedId);
    if (at < 0) return shown.current[0]?.id ?? null;
    return shown.current[at + by]?.id ?? null;
  }

  function step(by: 1 | -1) {
    const next = neighbour(by);
    if (next !== null) selectMail(next);
  }

  /** On a phone back to the list, on a desktop on to the next mail: whoever
   *  clears an inbox wants to see what is left, not an empty pane. */
  function trash(mail: MailListItem) {
    if (mail.id === selectedId) {
      const next = isMobile ? null : neighbour(1) ?? neighbour(-1);
      if (next !== null) selectMail(next);
      else leaveMail();
    }
    void actions.trash(mail);
  }

  const draftKey = composer ? draftKeyFor(composer) : selectedId !== null ? `mail-draft-${selectedId}` : null;
  const { draft, update, updateFor, clearFor } = useMailDraft(draftKey);
  const saveBody = useCallback(
    (body_html: string) => { if (draftKey) updateFor(draftKey, { body_html }); },
    [draftKey, updateFor],
  );

  const composerBox = useVisualViewport(isMobile && composer !== null);

  /** Open the composer, on a phone as a step of its own. */
  function present(next: ComposerState) {
    // "Discard" is about a closed draft, and on a phone the message would lie
    // over the composer that is opening.
    hideKept.current();
    composerRun.current += 1;
    setLoadingFiles(0);
    setComposer(next);
    if (isMobile && !history.composer) {
      navigate({ search: location.search }, { state: { ...history, composer: true } });
    }
  }

  function forgetComposer() {
    composerRun.current += 1;
    setLoadingFiles(0);
    setComposer(null);
  }

  /** A closed composer keeps what was written, always, and says so. It used to ask
   *  ("Keep this draft?"), which is a question at the moment somebody wants out,
   *  and the answer was yes nearly every time. */
  function announceDraft() {
    const key = draftKey;
    if (!key) return;
    hideKept.current = toast(
      files.length > 0 ? "Draft kept, without its attachments." : "Draft kept.",
      "success",
      { label: "Discard", onClick: () => clearFor(key) },
    );
  }

  function dismiss() {
    forgetComposer();
    if (history.composer) {
      stepBack(() => navigate({ search: location.search }, { replace: true, state: null }));
    }
  }

  // The back gesture while writing. It leaves the composer, not the mail, and it
  // never asks: the draft is saved, and a gesture that opens a question is the
  // dead end this round is about.
  const hadComposerStep = useRef(false);
  const hasComposerStep = Boolean(history.composer);
  useEffect(() => {
    if (hadComposerStep.current && !hasComposerStep && composer) {
      if (editorRef.current?.isSending()) toast(STILL_SENDING);
      else if (editorRef.current?.getBodyText()) announceDraft();
      forgetComposer();
    } else if (!hadComposerStep.current && hasComposerStep && !composer) {
      // A reload, or Forward into a step whose composer is gone.
      navigate({ search: location.search }, { replace: true, state: { ...history, composer: undefined } });
    }
    hadComposerStep.current = hasComposerStep;
    // Reacts to the history step alone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasComposerStep]);

  // The AI panel covers the screen below 2xl; whoever navigates has left it.
  useEffect(() => setShowAiPanel(false), [location.key]);

  // Apply composer seed once — only into fields the restored draft left empty.
  useEffect(() => {
    if (!composer?.seed) return;
    const patch: Partial<MailDraft> = {};
    if (composer.seed.cc && !draft.cc) patch.cc = composer.seed.cc;
    if (composer.seed.to && !draft.to) patch.to = composer.seed.to;
    if (composer.seed.subject && !draft.subject) patch.subject = composer.seed.subject;
    // Not into a draft that has text: it either has its quote, or the user took
    // it out, or it was saved with the quote inside the body.
    if (composer.seed.quote_html && !draft.quote_html && !draft.body_html) {
      patch.quote_html = composer.seed.quote_html;
    }
    if (composer.seed.account_key && !draft.account_key) patch.account_key = composer.seed.account_key;
    if (Object.keys(patch).length > 0) update(patch);
    setComposer((c) => (c ? { ...c, seed: null } : c));
  }, [composer, draft, update]);

  function openReply(mail: MailDetail, kind: "reply" | "reply-all", byAi = false) {
    // The original goes under the reply, the same way a forward carries it
    // (the operator, 2026-12-07: "the original mail is missing in the reply").
    const seed: Partial<MailDraft> = { quote_html: replyQuote(mail) };
    if (kind === "reply-all") {
      // Everyone on the original except the sender (the server sets To=sender)
      // and ourselves. The field stays editable.
      const own = new Set(accounts.map((a) => a.address.toLowerCase()));
      seed.cc = [...mail.to_addrs, ...mail.cc_addrs]
        .filter((a) => a !== mail.from_addr && !own.has(a.toLowerCase()))
        .join(", ");
    }
    const next: ComposerState = { kind, parent: mail, seed, byAi };
    // Reply → Reply all on the same mail is the same draft, attachments included.
    if (!composer || draftKeyFor(composer) !== draftKeyFor(next)) setFiles([]);
    present(next);
  }

  function answer(mail: MailDetail, kind: AnswerKind) {
    if (kind === "forward") void openForward(mail);
    else openReply(mail, kind);
  }

  function answerWithAi(mail: MailDetail) {
    if (!composer || composer.parent?.id !== mail.id) openReply(mail, "reply", true);
    if (!ai.busy) void ai.generate(mail.id, draft, currentDraftText());
  }

  async function openForward(mail: MailDetail) {
    setFiles([]);
    present({
      kind: "forward",
      parent: mail,
      seed: {
        subject: mail.subject?.toLowerCase().startsWith("fwd:") ? mail.subject : `Fwd: ${mail.subject ?? ""}`.trim(),
        quote_html: toEditorHtml(forwardQuoteHtml(mail, sanitizeMailHtml)),
      },
    });
    if (mail.attachments.length === 0) return;
    // Re-attach the originals: fetch through the auth'd endpoint, send as new
    // uploads (there is no server-side forward — /send is generic, S7 note).
    // The composer is open meanwhile and Send waits for them. It used to open
    // only when the last one was there, which on a phone line looked like a
    // button that does nothing (MOB-MAIL).
    const run = composerRun.current;
    setLoadingFiles(mail.attachments.length);
    const results = await Promise.all(mail.attachments.map(async (att) => {
      try {
        const { data } = await api.get(`/mail/attachments/${att.id}/download`, { responseType: "blob" });
        return new File([data], att.filename, { type: att.mime_type });
      } catch {
        if (run === composerRun.current) {
          toast(`Attachment "${att.filename}" could not be loaded; forward continues without it.`, "error");
        }
        return null;
      }
    }));
    if (run !== composerRun.current) return;
    setLoadingFiles(0);
    setFiles((own) => [...results.filter((f): f is File => f !== null), ...own]);
  }

  function newMail(seed?: Partial<MailDraft>): ComposerState {
    // Composing while one mailbox is selected sends from that mailbox — the
    // switcher is the closest thing to a stated intent the screen has.
    return {
      kind: "new",
      parent: null,
      seed: { ...(accountKey ? { account_key: accountKey } : {}), ...seed },
    };
  }

  function openCompose() {
    holdKeyboard();
    setFiles([]);
    present(newMail());
  }

  // ?compose=1&to=… opens the composer prefilled (extra round, 2026-07-29).
  // This is what makes "New email" on a contact page a plain link rather than a
  // second composer built into the CRM: one composer, one draft store, one set
  // of rules about which mailbox a mail leaves from.
  useEffect(() => {
    if (searchParams.get("compose") !== "1") return;
    setComposer(newMail({ to: searchParams.get("to") ?? "" }));
    // Consumed immediately: a reload must not reopen a composer over a draft
    // the user has since abandoned, and the URL should read as "the mailbox".
    // On a phone this entry itself becomes the composer step, so closing it
    // returns to the contact the link was on.
    const next = new URLSearchParams(searchParams);
    next.delete("compose");
    next.delete("to");
    navigate({ search: next.toString() }, { replace: true, state: isMobile ? { composer: true } : null });
    // Mount-only on purpose — the trigger is gone from the URL, so there is
    // nothing for a re-run to react to.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function closeComposer(dirty: boolean) {
    if (editorRef.current?.isSending()) {
      toast(STILL_SENDING);
      dismiss();
      return;
    }
    if (dirty) {
      announceDraft();
      dismiss();
      return;
    }
    // Nothing written: do not leave the quote behind as a "draft". A new mail
    // may have a recipient by now, and context picked for the AI is work too.
    const isReply = composer?.kind === "reply" || composer?.kind === "reply-all";
    if (isReply && draftKey && contextCount(draft.context) === 0 && !draft.instructions) clearFor(draftKey);
    dismiss();
  }

  // Runs with the values of the render in which Send was pressed, so
  // `draftKey` and `composer` are those of THIS mail, whatever is open by now.
  function onSent(stillOpen: boolean) {
    if (draftKey) clearFor(draftKey);
    if (stillOpen) {
      dismiss();
      setFiles([]);
    }
    queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
    if (composer?.parent) {
      queryClient.invalidateQueries({ queryKey: ["mail-detail", composer.parent.id] });
      queryClient.invalidateQueries({ queryKey: ["mail-thread", composer.parent.thread_id] });
    }
  }

  /** What the AI wrote, into the reply it was written for. Which may be closed by
   *  now: ten seconds is long enough to open another mail. */
  const ai = useAiDraft((mailId, text) => {
    const html = textToEditorHtml(text);
    if (composer?.parent?.id === mailId && composer.kind !== "forward" && editorRef.current) {
      // Below 2xl the panel lies over the draft it has just written.
      setShowAiPanel(false);
      editorRef.current.setBodyHtml(html);
      return;
    }
    const mail = queryClient.getQueryData<MailDetail>(["mail-detail", mailId]);
    updateFor(`mail-draft-${mailId}`, { body_html: html, ...(mail ? { quote_html: replyQuote(mail) } : {}) });
    toast("The AI has written a draft. It opens with Reply.");
  });

  function currentDraftText(): string {
    if (composer && editorRef.current) return editorRef.current.getBodyText();
    return plain(draft.body_html);
  }

  // The composer the AI writes for: a reply or a forward, never a new mail.
  const aiPanel = composer?.parent && (
    <div className="space-y-5">
      <AiReplyCard
        ai={ai}
        mailId={composer.parent.id}
        draft={draft}
        onInstructionsChange={(instructions) => update({ instructions })}
        getCurrentDraftText={currentDraftText}
      />
      <ContextCard
        context={draft.context}
        onChange={(context) => update({ context })}
        currentMailId={composer.parent.id}
      />
    </div>
  );

  // Not before the seed is in the draft: the editor reads its content once, at
  // mount (see the long note in ReplyEditor).
  const editorPane = composer && composer.seed === null && (
    <ReplyEditor
      key={draftKey ?? "composer"}
      ref={editorRef}
      kind={composer.kind}
      parent={composer.parent}
      draft={draft}
      onDraftChange={update}
      onBodyChange={saveBody}
      onSent={onSent}
      onCancel={closeComposer}
      files={files}
      onFilesChange={setFiles}
      loadingFiles={loadingFiles}
      onOpenAi={composer.parent ? () => setShowAiPanel(true) : undefined}
      aiWriting={ai.busy}
      autoFocus={!composer.byAi}
      accounts={accounts}
    />
  );

  // On a phone a reply belongs under the mail it answers; whatever answers
  // nothing gets a screen of its own.
  const docked = isMobile && (composer?.kind === "reply" || composer?.kind === "reply-all");
  const openMail = selectedId !== null && (
    <MailContent
      mailId={selectedId}
      accounts={accounts}
      actions={actions}
      onAnswer={answer}
      onAnswerWithAi={answerWithAi}
      onTrash={trash}
      onLeave={() => {
        // The arrow leaves what is on top: first the reply, then the mail.
        if (docked && editorRef.current) closeComposer(editorRef.current.getBodyText().length > 0);
        else leaveMail();
      }}
      draftText={composer ? "" : plain(draft.body_html)}
      composer={docked ? editorPane : null}
      answering={composer !== null && composer.parent?.id === selectedId}
    />
  );

  const selected = useCallback(
    () => (selectedId === null ? undefined : queryClient.getQueryData<MailDetail>(["mail-detail", selectedId])),
    [queryClient, selectedId],
  );
  /** Runs on the open mail, and does nothing while there is none. */
  const onOpenMail = (run: (mail: MailDetail) => void) => () => {
    const mail = selected();
    if (mail) run(mail);
  };
  useShortcuts(
    {
      j: () => step(1),
      k: () => step(-1),
      r: onOpenMail((m) => answer(m, "reply")),
      a: onOpenMail((m) => answer(m, "reply-all")),
      f: onOpenMail((m) => answer(m, "forward")),
      "#": onOpenMail(trash),
      Delete: onOpenMail(trash),
      u: onOpenMail((m) => void actions.setRead(m, !m.read_at)),
      s: onOpenMail((m) => void actions.setStarred(m, !m.starred)),
      c: openCompose,
      "/": () => searchField.current?.focus(),
      "?": () => setShowShortcuts(true),
    },
    !isMobile,
  );

  const folders = useMemo(
    () => ({
      folder,
      onFolder: (f: string) => setParam({ folder: f === "INBOX" ? null : f, filter: null, contact: null, mail: null }),
      accountKey,
      // Switching mailbox clears the selection: the open mail usually belongs to
      // the one being switched away from, and a reading pane showing something
      // the list no longer contains reads as a bug.
      onAccount: (key: string | null) => setParam({ mailbox: key, mail: null }),
      accounts,
    }),
    [folder, accountKey, accounts, setParam],
  );

  const list = (
    <MailList
      folder={folder}
      filter={filter}
      contactId={contactId}
      search={search}
      selectedId={selectedId}
      accountKey={accountKey}
      accounts={accounts}
      actions={actions}
      shown={shown}
      searchField={searchField}
      onSelect={selectMail}
      onFilterChange={(f, c) => setParam({ filter: f === "all" ? null : f, contact: c !== null ? String(c) : null })}
      onSearchChange={(s) => setParam({ search: s })}
      onTrash={trash}
      onSync={() => void sync()}
      syncing={syncing}
      mailbox={<MailboxSelect {...folders} />}
    />
  );
  const newMailButton = (
    // While somebody writes, Send is the one loud button.
    <Button variant={composer ? "secondary" : "primary"} icon="compose" onClick={openCompose} title={isMobile ? undefined : "New mail (c)"}>
      New mail
    </Button>
  );

  if (isMobile) {
    return (
      <div className="space-y-4">
        <PageHeader
          title={<MailTitle {...folders} onSync={() => void sync()} syncing={syncing} />}
          actions={newMailButton}
        />
        {/* The list is the page, and it stays mounted under the mail and the
            composer, so returning to it keeps its scroll position and its place in
            an infinite feed. A rebuilt list that jumps to the top is the thing
            that makes a phone mail client feel broken. */}
        {list}

        {/* The phone's screens. `role="dialog"` because each makes everything
            under it inert, which is also how the screen audit tells a cover from
            an accident.

            Inside each, exactly the space above the keyboard, once there is one
            to measure. The surface behind it stays full size: iOS reports a
            keyboard that closes only when it is gone, and the page would show
            through. */}
        {openMail && (
          <div role="dialog" aria-modal="true" aria-label="Mail" className="fixed-screen z-30 bg-surface !m-0">
            <div className="h-full" style={docked && composerBox ? { marginTop: composerBox.top, height: composerBox.height } : undefined}>
              {openMail}
            </div>
          </div>
        )}
        {composer && !docked && (
          <div role="dialog" aria-modal="true" aria-label="Write a mail" className="fixed-screen z-40 bg-surface !m-0">
            <div className="h-full" style={composerBox ? { marginTop: composerBox.top, height: composerBox.height } : undefined}>
              {editorPane}
            </div>
          </div>
        )}
        {showAiPanel && aiPanel && (
          <Sheet title="Write with AI" onClose={() => setShowAiPanel(false)}>
            {aiPanel}
          </Sheet>
        )}
      </div>
    );
  }

  return (
    // The columns own the height: the header is a fixed row, the strip under it is
    // `flex-1 min-h-0`, so the list and the mail scroll inside themselves rather
    // than growing the page.
    <div className="flex h-full min-h-0 flex-col gap-4">
      <PageHeader
        title="Mail"
        scope={<MailScope {...folders} />}
        actions={
          <>
            {/* An icon, because it is the exception: the mail checks by itself. With
                its word the row did not fit beside the title at 1366. */}
            <button
              type="button"
              onClick={() => void sync()}
              disabled={syncing}
              aria-label={syncing ? "Checking for new mail" : "Check for new mail"}
              title="Check for new mail now (it also checks every 5 minutes)"
              className={ICON_BUTTON}
            >
              <Icon name="refresh" className={cx("h-5 w-5", syncing && "animate-spin")} />
            </button>
            {newMailButton}
          </>
        }
      />

      <div className="flex min-h-0 flex-1">
        <div className="flex min-h-0 w-[30%] min-w-72 max-w-md flex-col border-r border-border">{list}</div>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col pl-5">
          <div className="min-h-0 flex-1 overflow-hidden">
            {openMail || (
              <div className="flex h-full flex-col items-center justify-center gap-2 text-sm text-gray-500">
                <Icon name="mail" className="h-8 w-8 text-gray-300" />
                <p>Select a mail to read it.</p>
                <Button variant="ghost" size="sm" onClick={() => setShowShortcuts(true)}>
                  Keyboard shortcuts
                </Button>
              </div>
            )}
          </div>
          {composer && (
            // min-h-0 lets the composer shrink to the column, so Send stays on
            // screen however long the quoted thread is (ReplyEditor scrolls
            // its text area instead).
            <div className="flex min-h-0 flex-col pt-3">{editorPane}</div>
          )}
        </div>

        {aiPanel && (
          <aside aria-label="Write with AI" className="ml-5 hidden w-[26%] min-w-64 max-w-sm flex-col overflow-y-auto border-l border-border pl-5 2xl:flex">
            {aiPanel}
          </aside>
        )}
      </div>

      {/* Below 2xl there is no room for a third column: at 1366 it left the reply
          295px and pushed Send out of its own frame. `fixed`, so it sits outside
          the strip. */}
      {showAiPanel && aiPanel && (
        <div className="fixed inset-0 z-50 !m-0 bg-black/60 2xl:hidden" onClick={() => setShowAiPanel(false)}>
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Write with AI"
            className="absolute bottom-0 right-0 top-0 w-96 max-w-full space-y-3 overflow-y-auto border-l border-border bg-surface p-4 shadow-overlay"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold text-gray-900">Write with AI</h2>
              <Button variant="ghost" size="sm" onClick={() => setShowAiPanel(false)}>
                Close
              </Button>
            </div>
            {aiPanel}
          </div>
        </div>
      )}

      {showShortcuts && <MailShortcuts onClose={() => setShowShortcuts(false)} />}
    </div>
  );
}
