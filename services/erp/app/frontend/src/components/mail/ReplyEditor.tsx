import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import { useEditor, EditorContent, Editor } from "@tiptap/react";
import type { Node as PMNode } from "@tiptap/pm/model";
import { api } from "@/lib/api";
import type { MailAccount, MailDetail } from "@/lib/types";
import { brandFromAccountKey, formatBytes, senderLabel } from "@/lib/mailFormat";
import { defaultSenderKey } from "@/lib/mailSender";
import { wasSentAnyway } from "@/lib/mailSent";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import type { MailDraft } from "@/components/mail/useMailDraft";
import { MAIL_EXTENSIONS } from "@/components/mail/editorSetup";
import Icon, { type IconName } from "@/components/Icon";
import { Button, ICON_BUTTON, QuietSelect, cx } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";
import AddressField, { BARE_FIELD } from "@/components/mail/AddressField";

// Backend caps (Session 7, fixed — mirrored client-side for early feedback).
const MAX_FILE_BYTES = 20 * 1024 * 1024;
const MAX_TOTAL_BYTES = 25 * 1024 * 1024;
const MAX_FILE_COUNT = 10;

/** How long the editor waits for the next keystroke before it saves. */
const SAVE_DELAY_MS = 400;

export type ComposeKind = "reply" | "reply-all" | "forward" | "new";

export interface ReplyEditorHandle {
  /** AI card pushes generated drafts in as paragraphs. */
  setBodyHtml: (html: string) => void;
  /** Plain text of the current body — refine mode sends it as current_draft. */
  getBodyText: () => string;
  /** The draft is being thrown away: a save still waiting must not revive it. */
  dropPendingSave: () => void;
  /** On its way to the server. Closing the composer does not stop it. */
  isSending: () => boolean;
}

interface Props {
  kind: ComposeKind;
  parent: MailDetail | null; // null for kind "new"
  draft: MailDraft;
  onDraftChange: (patch: Partial<MailDraft>) => void;
  /** The body, saved with a delay. Bound to THIS draft by the page, because the
   *  last save can come after another draft has been opened. */
  onBodyChange: (html: string) => void;
  /** `stillOpen` is false when the user left while the mail was on its way. */
  onSent: (stillOpen: boolean) => void;
  onCancel: (dirty: boolean) => void;
  /** Held by the page, so switching Reply to Reply all keeps them. */
  files: File[];
  onFilesChange: (files: File[]) => void;
  /** Attachments of a forwarded mail that are still being fetched. */
  loadingFiles: number;
  /** Opens the AI panel, where it is not standing beside the composer anyway. */
  onOpenAi?: () => void;
  /** The AI is writing into this composer right now. */
  aiWriting?: boolean;
  /** Put the caret where the writing starts. Not when the AI writes: a keyboard
   *  over a text one only wants to read is in the way. */
  autoFocus?: boolean;
  /** Mailboxes this user may send from (Session 18). */
  accounts?: MailAccount[];
}

function ToolButton({ active, onClick, label, icon, children, className }: {
  active?: boolean; onClick: () => void; label: string; icon?: IconName; children?: React.ReactNode; className?: string;
}) {
  return (
    <button
      type="button"
      onMouseDown={(e) => e.preventDefault()} // keep the caret, and a phone's keyboard
      onClick={onClick}
      title={label}
      aria-label={label}
      aria-pressed={active}
      className={cx(ICON_BUTTON, "text-base", active && "!bg-accent-50 !text-accent-700", className)}
    >
      {icon ? <Icon name={icon} className="h-5 w-5" /> : children}
    </button>
  );
}

function FormatButtons({ editor }: { editor: Editor }) {
  function setLink() {
    const prev = editor.getAttributes("link").href as string | undefined;
    const url = window.prompt("Link URL", prev ?? "https://");
    if (url === null) return;
    if (url === "") {
      editor.chain().focus().unsetLink().run();
      return;
    }
    editor.chain().focus().setLink({ href: url }).run();
  }
  return (
    <>
      <ToolButton active={editor.isActive("bold")} onClick={() => editor.chain().focus().toggleBold().run()} label="Bold">
        <b>B</b>
      </ToolButton>
      <ToolButton active={editor.isActive("italic")} onClick={() => editor.chain().focus().toggleItalic().run()} label="Italic">
        <i>I</i>
      </ToolButton>
      <ToolButton active={editor.isActive("link")} onClick={setLink} label="Link" icon="link" />
      <ToolButton active={editor.isActive("bulletList")} onClick={() => editor.chain().focus().toggleBulletList().run()} label="Bullet list" icon="bullets" />
      <ToolButton active={editor.isActive("orderedList")} onClick={() => editor.chain().focus().toggleOrderedList().run()} label="Numbered list" icon="numbers" />
    </>
  );
}

/** One line of the letterhead: a word for what it is, and the value, with a
 *  hairline under it. Boxes around To, Cc and Subject weighed more than the text
 *  they stand above. */
function Line({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 border-b border-border px-4 focus-within:border-accent-500 md:px-3">
      <span className="w-14 flex-shrink-0 text-sm text-gray-500 md:text-xs">{label}</span>
      {children}
    </div>
  );
}

/** What the server will put under the text, in one line — user identity from the
 *  profile, branding from the mailbox. */
function SignatureLine({ account, accountKey }: { account?: MailAccount; accountKey: string | null }) {
  const { user } = useAuth();
  if (!user) return null;
  // Prefer the real mailbox name over the key-derived guess: since Session 18
  // an account's display name is configured, not inferred from its key.
  const brand = account?.display_name ?? (accountKey ? brandFromAccountKey(accountKey) : null);
  const parts = [user.name, user.job_title, brand, user.phone].filter(Boolean);
  return (
    <p className="truncate px-3 pb-2 text-xs text-gray-500" title="The server adds it to every mail you send">
      Signature: {parts.join(", ")}
      {!user.job_title && !user.phone && ". Add job title and phone in Settings, Profile."}
    </p>
  );
}

/** The quoted original INSIDE the editor, if there is one, and where it starts.
 *  A new draft keeps its quote outside (`draft.quote_html`); it is in here after
 *  "Edit quote", and in drafts saved before MOB-MAIL.
 *
 *  "Last" skips empty paragraphs: StarterKit 3 brings `TrailingNode`, which
 *  always puts one after a closing blockquote so the cursor can get below it.
 *  The first version of this looked at `doc.lastChild` alone and never found
 *  the quote (measured in the browser, 2026-12-07: an AI draft wiped it). */
function trailingQuote(editor: Editor, kind: ComposeKind): { node: PMNode; pos: number } | null {
  if (kind === "new") return null;
  const blocks: { node: PMNode; pos: number }[] = [];
  editor.state.doc.forEach((node, pos) => blocks.push({ node, pos }));
  while (blocks.length > 0) {
    const last = blocks[blocks.length - 1];
    if (last.node.type.name === "paragraph" && last.node.content.size === 0) blocks.pop();
    else return last.node.type.name === "blockquote" ? last : null;
  }
  return null;
}

/** What the user wrote, without the quoted original under it. This is what
 *  "is the message empty?", "discard this draft?" and the AI refine mode are
 *  about: a reply that is nothing but the quote is empty, not dirty. */
function ownText(editor: Editor, kind: ComposeKind): string {
  const quote = trailingQuote(editor, kind);
  if (!quote) return editor.getText().trim();
  return editor.state.doc.textBetween(0, quote.pos, "\n\n").trim();
}

const ReplyEditor = forwardRef<ReplyEditorHandle, Props>(function ReplyEditor(
  {
    kind, parent, draft, onDraftChange, onBodyChange, onSent, onCancel,
    files, onFilesChange, loadingFiles, onOpenAi, aiWriting = false, autoFocus = false, accounts = [],
  },
  ref,
) {
  const toast = useToast();
  const isMobile = useIsMobile();
  // The original stands right above a reply. Under a forward it is what goes out.
  const [showQuote, setShowQuote] = useState(kind === "forward" && !isMobile);
  /** A phone's reply starts as a panel under the mail and can take the screen. */
  const [full, setFull] = useState(false);
  const [showLetterhead, setShowLetterhead] = useState(false);
  const [showCc, setShowCc] = useState(false);
  const [formatting, setFormatting] = useState(false);
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  sendingRef.current = sending;
  const fileInput = useRef<HTMLInputElement | null>(null);
  const scrollArea = useRef<HTMLDivElement | null>(null);

  const stillOpen = useRef(true);
  useEffect(() => {
    stillOpen.current = true;
    return () => { stillOpen.current = false; };
  }, []);

  /** Why the mail did not go out. On a phone it stands in the composer until the
   *  next change: a toast there covers the recipient field it is talking about,
   *  and is gone before anyone who looked away has read it. */
  const [problem, setProblem] = useState<string | null>(null);
  function fail(message: string) {
    if (isMobile && stillOpen.current) setProblem(message);
    else toast(stillOpen.current ? message : `Mail to ${recipient}: ${message}`, "error");
  }

  // Which mailbox this goes out from. Replies DEFAULT to the mailbox the mail
  // arrived on and may be overridden (the operator’s hands-on, 2026-07-29: mail lands
  // on info@ but he wants to answer as the operator@, or the other way round). The
  // conversation is unaffected — the threading headers come from the parent.
  const isReplyKind = kind === "reply" || kind === "reply-all";
  const sendable = accounts.filter((a) => a.can_send);
  const defaultKey = defaultSenderKey(
    kind,
    parent?.account_key ?? null,
    sendable.map((a) => a.account_key),
  );
  const outgoingKey = draft.account_key || defaultKey;
  const outgoingAccount = accounts.find((a) => a.account_key === outgoingKey);
  const recipient = isReplyKind ? parent?.from_addr ?? "" : draft.to.split(",")[0].trim();

  /* THE EDITOR OWNS THE BODY WHILE IT IS OPEN. Nothing writes the draft back
   * into it (MOB-MAIL, 2026-12-29).
   *
   * There used to be an effect that pushed `draft.body_html` into the editor
   * whenever the two differed, to deliver a quote that was seeded after mount.
   * But the draft is always one render BEHIND the editor. On a phone, where a
   * long quote makes a keystroke slower than the next one, the effect saw the
   * older body, took it for a change from outside and called `setContent` with
   * it: the newest letters gone and the caret at the very end, under the quoted
   * mail. the operator: "in der mitte der antwort hat es plötzlich angefangen ganz am
   * ende des streams zu schreiben". Reproduced with the CPU slowed 6x: all of
   * the text lost, the two bodies replacing each other for 27 seconds.
   *
   * Now the page mounts this component only once the draft is complete, so
   * `content` is right from the start and there is nothing left to push. The one
   * writer from outside is `setBodyHtml` below, and that is a person pressing a
   * button. */
  const onBodyChangeRef = useRef(onBodyChange);
  onBodyChangeRef.current = onBodyChange;
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const editorRef = useRef<Editor | null>(null);

  const dropPendingSave = useCallback(() => {
    if (saveTimer.current !== null) clearTimeout(saveTimer.current);
    saveTimer.current = null;
  }, []);

  /** Save now what is still waiting. Safe to call at any time. */
  const flush = useCallback(() => {
    if (saveTimer.current === null) return;
    clearTimeout(saveTimer.current);
    saveTimer.current = null;
    const e = editorRef.current;
    if (e) onBodyChangeRef.current(e.isEmpty ? "" : e.getHTML());
  }, []);

  // Stable options: `useEditor` compares them on every render and re-applies
  // the view's props when one changed.
  const editorOptions = useMemo(() => ({
    extensions: MAIL_EXTENSIONS,
    onUpdate: () => {
      setProblem(null);
      // Serialising the document and writing localStorage per keystroke is what
      // made typing slow. Only a pause in typing pays for it.
      if (saveTimer.current !== null) clearTimeout(saveTimer.current);
      saveTimer.current = setTimeout(flush, SAVE_DELAY_MS);
    },
    editorProps: {
      attributes: {
        // `rich-text`, not the `prose-sm` that stood here until MK-5 — that class
        // has never existed in this project. See `index.css`.
        class: "rich-text focus:outline-none min-h-20 px-4 py-2 md:px-3 text-sm max-md:text-base text-gray-800",
        "aria-label": "Message",
      },
    },
  }), [flush]);
  // The body at mount. Later drafts are echoes of this editor.
  const [initialBody] = useState(draft.body_html || "<p></p>");
  const editor = useEditor({
    ...editorOptions,
    content: initialBody,
    // After what is written already. A draft from before the quote moved out of
    // the editor ends with it, and there the end is the wrong end: that was the
    // bug this composer was rebuilt for.
    autofocus: autoFocus && (initialBody.includes("<blockquote") ? "start" : "end"),
  });
  editorRef.current = editor;

  // The delayed save must survive everything that can end the editor's life: a
  // closed composer, another draft, and a phone putting the tab to sleep.
  useEffect(() => {
    window.addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      document.removeEventListener("visibilitychange", flush);
      flush();
    };
  }, [flush]);

  useImperativeHandle(ref, () => ({
    setBodyHtml: (html: string) => {
      if (!editor) return;
      // An AI draft replaces what the user wrote, never the quoted original. A
      // quote inside the editor is put back after the new text, as the user may
      // have trimmed it.
      const quote = trailingQuote(editor, kind);
      editor
        .chain()
        .setContent(html, { emitUpdate: false })
        .command(({ tr }) => {
          if (quote) tr.insert(tr.doc.content.size, quote.node);
          return true;
        })
        .run();
      onBodyChangeRef.current(editor.getHTML());
    },
    getBodyText: () => (editor ? ownText(editor, kind) : ""),
    dropPendingSave,
    isSending: () => sendingRef.current,
  }), [editor, kind, dropPendingSave]);

  /** A change to the recipients, the subject or the sender. */
  function edit(patch: Partial<MailDraft>) {
    setProblem(null);
    onDraftChange(patch);
  }

  /** Move the quote into the editor, for the rare mail that answers inside it. */
  function editQuote() {
    if (!editor) return;
    const next = (editor.isEmpty ? "" : editor.getHTML()) + draft.quote_html;
    editor.commands.setContent(next, { emitUpdate: false });
    editor.commands.focus("start");
    onDraftChange({ body_html: next, quote_html: "" });
  }

  function addFiles(list: FileList | null) {
    if (!list) return;
    const next = [...files];
    for (const file of Array.from(list)) {
      if (file.size > MAX_FILE_BYTES) {
        toast(`"${file.name}" exceeds 20 MB.`, "error");
        continue;
      }
      next.push(file);
    }
    if (next.length > MAX_FILE_COUNT) {
      toast(`Max ${MAX_FILE_COUNT} attachments.`, "error");
      next.length = MAX_FILE_COUNT;
    }
    const total = next.reduce((n, f) => n + f.size, 0);
    if (total > MAX_TOTAL_BYTES) {
      toast("Attachments exceed 25 MB in total.", "error");
      return;
    }
    onFilesChange(next);
  }

  function sent() {
    dropPendingSave();
    onSent(stillOpen.current);
  }

  function cancel() {
    flush();
    onCancel(editor ? ownText(editor, kind).length > 0 : false);
  }

  async function send() {
    const isReply = (kind === "reply" || kind === "reply-all") && parent;
    // A reply needs words of its own; the quote alone is not a reply. A
    // forward may go without a note, the forwarded mail is its content.
    const own = editor ? ownText(editor, kind) : "";
    const forwards = kind === "forward" && (draft.quote_html !== "" || editor?.getText().trim() !== "");
    if (!editor || (own === "" && !forwards)) return fail("The message is empty.");
    if (!isReply && (!draft.to.trim() || !draft.subject.trim())) {
      // Both fields are at the top, and after a longer text that is off screen.
      scrollArea.current?.scrollTo({ top: 0 });
      return fail(draft.to.trim() ? "Add a subject." : "Add at least one recipient.");
    }

    const form = new FormData();
    form.append("body_html", editor.getHTML() + draft.quote_html);
    if (isReply) {
      if (kind === "reply-all" && draft.cc.trim()) form.append("cc", draft.cc);
      // Only when it differs from the parent's mailbox: the backend's default
      // is already "answer through the mailbox it arrived on".
      if (outgoingKey && outgoingKey !== defaultKey) form.append("account_key", outgoingKey);
    } else {
      form.append("to", draft.to);
      form.append("subject", draft.subject);
      if (draft.cc.trim()) form.append("cc", draft.cc);
      // Always explicit when we know it, so a second mailbox appearing later
      // cannot quietly change where an open draft goes out from.
      if (outgoingKey) form.append("account_key", outgoingKey);
    }
    files.forEach((f) => form.append("files", f));

    flush();
    setProblem(null);
    setSending(true);
    const since = Date.now();
    try {
      const url = isReply ? `/mail/${parent!.id}/reply` : "/mail/send";
      await api.post(url, form, { headers: { "Content-Type": "multipart/form-data" }, quietTimeout: true });
      toast("Mail sent.");
      sent();
    } catch (err) {
      // Error semantics (S7 handoff #3): 400 validation, 502 retry ok,
      // 500 "WAS delivered" → do NOT retry (a second click would double-send).
      const resp = (err as { response?: { status?: number; data?: { detail?: string } } })?.response;
      const detail = resp?.data?.detail;
      if (!resp) {
        const found = await wasSentAnyway({
          to: recipient, subject: draft.subject, text: own, since, account_key: outgoingKey ?? undefined,
        });
        if (found) {
          toast("Mail sent.");
          sent();
        } else {
          fail(
            found === null
              ? "The connection broke while sending. The mail may have gone out, so look in Sent before you send it again."
              : "The connection broke while sending, and the mail is not in Sent. Look there once more before you send it again.",
          );
        }
      } else if (resp.status === 500 && detail?.includes("WAS delivered")) {
        toast("The mail WAS delivered but saving it locally failed; do NOT send again. Check the Sent folder after the next sync.", "error");
        sent(); // treat as sent: clear the draft so a retry isn't tempting
      } else if (resp.status === 502) {
        fail(`Delivery failed; the mail was NOT sent. You can try again. ${detail ?? ""}`);
      } else {
        fail(detail ?? "Sending failed.");
      }
    } finally {
      setSending(false);
    }
  }

  const toWhom = parent ? senderLabel(parent) : "";
  const title =
    kind === "reply" ? `Reply to ${toWhom}`
    : kind === "reply-all" ? `Reply to ${toWhom} and ${draft.cc.split(",").filter((a) => a.trim()).length || "all"} more`
    : kind === "forward" ? "Forward"
    : "New mail";

  const attachInput = (
    <input
      ref={fileInput}
      type="file"
      multiple
      hidden
      onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }}
    />
  );

  const letterhead = (
    <>
      {/* Sender picker (Session 18). Hidden with a single mailbox — a "From"
          row that can only say one thing is a row that teaches nothing.
          Replies show it too: they start on the mailbox that received the mail
          and can be switched. */}
      {sendable.length > 1 && (
        <Line label="From">
          <QuietSelect
            ariaLabel="Send from"
            value={outgoingKey ?? ""}
            onChange={(account_key) => edit({ account_key })}
            className="!h-11 flex-1 !text-gray-800 md:!h-8 md:text-xs"
            options={sendable.map((a) => ({
              value: a.account_key,
              label: `${a.address}${a.scope === "personal" ? " (personal)" : ""}`,
            }))}
          />
        </Line>
      )}
      {isReplyKind && outgoingKey !== defaultKey && (
        <p className="px-4 pt-1 text-xs text-gray-500 md:px-3">
          This mail came to a different mailbox than the one you are answering from.
        </p>
      )}

      {/* Both fields suggest CRM contacts while you type (extra round,
          2026-07-29). Cc as well as To — the address you want on copy is a
          contact just as often as the one you are writing to. Replies resolve To
          server-side. */}
      {!isReplyKind && (
        <Line label="To">
          <AddressField
            bare
            autoFocus={autoFocus}
            value={draft.to}
            onChange={(to) => edit({ to })}
            label="To"
          />
          {!showCc && !draft.cc && (
            <button type="button" onClick={() => setShowCc(true)} className="px-1 py-2 max-md:min-h-[44px] max-md:min-w-[44px] text-sm text-gray-500 hover:text-gray-900 md:text-xs">
              Cc
            </button>
          )}
        </Line>
      )}
      {(kind === "reply-all" || (!isReplyKind && (showCc || draft.cc))) && (
        <Line label="Cc">
          <AddressField bare autoFocus={showCc} value={draft.cc} onChange={(cc) => edit({ cc })} label="Cc" />
        </Line>
      )}
      {!isReplyKind && (
        <Line label="Subject">
          <input
            value={draft.subject}
            onChange={(e) => edit({ subject: e.target.value })}
            aria-label="Subject"
            className={BARE_FIELD}
          />
        </Line>
      )}
    </>
  );

  // The original, under the text and outside the editor. It goes out with the
  // mail exactly as shown.
  const quote = draft.quote_html !== "" && (
    <div className="px-4 pb-2 md:px-3">
      <div className="flex items-center gap-1 text-xs text-gray-500">
        <button
          type="button"
          onClick={() => setShowQuote((v) => !v)}
          aria-expanded={showQuote}
          className="inline-flex items-center gap-1 py-1 pr-2 hover:text-gray-900 max-md:min-h-[44px]"
        >
          <Icon name={showQuote ? "down" : "next"} className="h-3.5 w-3.5" />
          {kind === "forward" ? "Forwarded mail" : "With the original mail"}
        </button>
        {showQuote && (
          <>
            <button
              type="button"
              onClick={editQuote}
              title="Move the quoted mail into the text, to shorten it or answer inside it"
              className="px-2 py-1 hover:text-gray-900 max-md:min-h-[44px] max-md:min-w-[44px]"
            >
              Edit
            </button>
            <button
              type="button"
              onClick={() => onDraftChange({ quote_html: "" })}
              title="Send without the quoted mail"
              className="px-2 py-1 hover:text-gray-900 max-md:min-h-[44px] max-md:min-w-[44px]"
            >
              Remove
            </button>
          </>
        )}
      </div>
      {showQuote && (
        // Sanitized by `replyQuoteHtml`, then reduced to the editor's schema by
        // `toEditorHtml`: no styles, no images, no attributes but link targets.
        <div
          className="rich-text border-l-2 border-border pl-3 text-sm text-gray-500 [overflow-wrap:anywhere]"
          dangerouslySetInnerHTML={{ __html: draft.quote_html }}
        />
      )}
    </div>
  );

  const attachments = (files.length > 0 || loadingFiles > 0) && (
    <div className="flex flex-shrink-0 gap-2 overflow-x-auto px-4 py-1 no-scrollbar md:flex-wrap md:px-3">
      {loadingFiles > 0 && (
        <span role="status" className="flex-shrink-0 py-2 text-xs text-gray-500">
          Loading {loadingFiles === 1 ? "1 attachment" : `${loadingFiles} attachments`}…
        </span>
      )}
      {files.map((f, i) => (
        <span
          key={`${f.name}-${i}`}
          className="flex h-9 flex-shrink-0 items-center gap-2 rounded-lg border border-border bg-card pl-2.5 text-xs"
        >
          <Icon name={f.type.startsWith("image/") ? "image" : "file"} className="h-4 w-4 text-gray-500" />
          <span className="max-w-44 truncate text-gray-800">{f.name}</span>
          <span className="text-gray-500">{formatBytes(f.size)}</span>
          <button
            type="button"
            aria-label={`Remove ${f.name}`}
            onClick={() => onFilesChange(files.filter((_, j) => j !== i))}
            className="flex h-9 w-9 items-center justify-center text-gray-400 hover:text-red-600"
          >
            <Icon name="close" className="h-4 w-4" />
          </button>
        </span>
      ))}
    </div>
  );

  // One row under the text, on every screen: what can be done with it on the
  // left, and on the right, by itself, the one thing that finishes it. Two rows
  // where one is too narrow: "Send" lay outside the frame there, out of reach.
  const tools = (
    <div data-chrome="toolbar" className="flex flex-shrink-0 items-center flex-wrap gap-y-2 px-1 py-1.5 md:gap-0.5 md:py-1">
      {attachInput}
      {!(isMobile && formatting) && (
        <ToolButton
          label={`Attach files (up to ${MAX_FILE_COUNT}, 25 MB together)`}
          icon="paperclip"
          onClick={() => fileInput.current?.click()}
        />
      )}
      {editor && (!isMobile || formatting) && <FormatButtons editor={editor} />}
      {isMobile && (
        <ToolButton
          label={formatting ? "Close formatting" : "Formatting"}
          icon={formatting ? "close" : undefined}
          onClick={() => setFormatting((v) => !v)}
        >
          Aa
        </ToolButton>
      )}
      {onOpenAi && !(isMobile && formatting) && (
        // On a wide screen what it opens is already there, as a third column.
        <ToolButton label="Write with AI" icon="sparkles" onClick={onOpenAi} className="2xl:hidden" />
      )}
      <Button
        variant="primary"
        icon="send"
        className="ml-auto mr-2"
        title="Send (Ctrl+Enter)"
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => void send()}
        disabled={sending || aiWriting || loadingFiles > 0}
      >
        {sending ? "Sending…" : loadingFiles > 0 ? "Loading…" : "Send"}
      </Button>
    </div>
  );

  const writing = aiWriting && (
    <p role="status" className="flex items-center gap-2 px-4 pt-2 text-sm text-gray-500 md:px-3">
      <Icon name="sparkles" className="h-4 w-4 animate-pulse text-accent-700" />
      Writing a draft, 10 to 20 seconds…
    </p>
  );

  /** Ctrl+Enter sends, Escape closes. In the capture phase: inside the editor
   *  Ctrl+Enter is a line break, and the editor would have made it already. */
  function onKeyDownCapture(e: React.KeyboardEvent) {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      e.stopPropagation();
      if (!sending && !aiWriting && loadingFiles === 0) void send();
    }
  }
  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key !== "Escape") return;
    // The list of suggestions under an address uses it up. The editor claims
    // every Escape as well, but does nothing with it.
    if (e.defaultPrevented && !(e.target as Element).closest(".ProseMirror")) return;
    e.preventDefault();
    cancel();
  }

  /* THE PHONE. A reply is a panel under the mail it answers (2026-12-30), so that
     one can read while writing, which was the first thing the operator complained
     about: "inhalt ist fast nicht lesbar". It grows with the text up to a good
     half of what the keyboard leaves, and takes the whole screen on request. A
     new mail and a forward have nothing to stand under and start there. */
  if (isMobile) {
    const docked = isReplyKind && !full;
    return (
      <div
        role="group"
        aria-label={title}
        onKeyDownCapture={onKeyDownCapture}
        className={cx(
          "flex min-h-0 flex-col bg-surface pb-[var(--safe-b)]",
          docked && "max-h-[62%] flex-shrink-0 border-t border-border-strong",
          isReplyKind && full && "absolute inset-0 z-10",
          !isReplyKind && "h-full",
        )}
      >
        <div data-chrome="toolbar" className={cx("flex h-11 flex-shrink-0 items-center", !docked && "border-b border-border")}>
          {docked ? (
            // Who gets it, and from which mailbox: one tap away. It is right
            // nearly every time.
            <button
              type="button"
              aria-expanded={showLetterhead}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => setShowLetterhead((v) => !v)}
              className="flex h-full min-w-0 flex-1 items-center gap-1.5 pl-4 text-left text-sm text-gray-500"
            >
              <span className="truncate">{title}</span>
              {(sendable.length > 1 || kind === "reply-all") && (
                <Icon name={showLetterhead ? "up" : "down"} className="h-3.5 w-3.5" />
              )}
            </button>
          ) : (
            <h2 className="min-w-0 flex-1 truncate pl-4 text-base font-semibold text-gray-900">{title}</h2>
          )}
          {isReplyKind && (
            <ToolButton
              label={full ? "Make smaller" : "Whole screen"}
              icon={full ? "collapse" : "expand"}
              onClick={() => setFull((v) => !v)}
            />
          )}
          <ToolButton label="Close" icon="close" onClick={cancel} />
        </div>
        {problem && (
          <p
            role="alert"
            className="max-h-24 flex-shrink-0 overflow-y-auto border-b border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700"
          >
            {problem}
          </p>
        )}
        {/* A tap on the empty part of the screen means "write here". */}
        <div
          ref={scrollArea}
          className="min-h-[3.5rem] flex-1 overflow-y-auto"
          onClick={(e) => { if (e.target === e.currentTarget) editor?.commands.focus("end"); }}
        >
          {(!docked || showLetterhead) && letterhead}
          {writing}
          <EditorContent editor={editor} />
          {!docked && quote}
        </div>
        {attachments}
        {tools}
      </div>
    );
  }

  return (
    // A column, so that when the page gives the composer less height than its
    // content (a long quote chain), the text area is what gives way: it is the
    // only child that can scroll, every other row keeps its height.
    <div
      role="group"
      aria-label={title}
      onKeyDownCapture={onKeyDownCapture}
      onKeyDown={onKeyDown}
      className="flex max-h-full min-h-0 flex-col rounded-lg border border-border-strong bg-card"
    >
      <div className="flex h-9 flex-shrink-0 items-center border-b border-border pl-3">
        <h3 className="min-w-0 flex-1 truncate text-sm font-medium text-gray-900">{title}</h3>
        <ToolButton label="Close (Esc)" icon="close" onClick={cancel} />
      </div>

      <div className="flex-shrink-0">{letterhead}</div>

      {/* The text scrolls inside itself (the operator, 2026-12-07). A reply carries
          the whole quote chain since the reply-quote fix, and the composer sat
          under the reading pane growing with it, so a long thread pushed the
          toolbar's neighbours, the attachments and Send below the screen.
          Capped at half the viewport, and below that it takes whatever the
          column leaves (the page header and the instance banner eat their
          share first, measured at 532px of a 768px window). */}
      <div ref={scrollArea} className="max-h-[50vh] min-h-[7rem] overflow-y-auto">
        {writing}
        <EditorContent editor={editor} />
        {quote}
      </div>

      {attachments}
      <SignatureLine account={outgoingAccount} accountKey={outgoingKey} />
      <div className="flex-shrink-0 border-t border-border">{tools}</div>
    </div>
  );
});

export default ReplyEditor;
