import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { useEditor, EditorContent, Editor } from "@tiptap/react";
import type { Node as PMNode } from "@tiptap/pm/model";
import StarterKit from "@tiptap/starter-kit";
import Link from "@tiptap/extension-link";
import { api } from "@/lib/api";
import type { MailAccount, MailDetail } from "@/lib/types";
import { brandFromAccountKey, formatBytes } from "@/lib/mailFormat";
import { defaultSenderKey } from "@/lib/mailSender";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import type { MailDraft } from "@/components/mail/useMailDraft";
import { Button, Eyebrow, Input, Select } from "@/components/ui";
import AddressField from "@/components/mail/AddressField";

// Backend caps (Session 7, fixed — mirrored client-side for early feedback).
const MAX_FILE_BYTES = 20 * 1024 * 1024;
const MAX_TOTAL_BYTES = 25 * 1024 * 1024;
const MAX_FILE_COUNT = 10;

export type ComposeKind = "reply" | "reply-all" | "forward" | "new";

export interface ReplyEditorHandle {
  /** AI card pushes generated drafts in as paragraphs. */
  setBodyHtml: (html: string) => void;
  /** Plain text of the current body — refine mode sends it as current_draft. */
  getBodyText: () => string;
}

interface Props {
  kind: ComposeKind;
  parent: MailDetail | null; // null for kind "new"
  draft: MailDraft;
  onDraftChange: (patch: Partial<MailDraft>) => void;
  onSent: () => void;
  onCancel: (dirty: boolean) => void;
  /** Forward: original attachments preloaded as files by the page. */
  initialFiles?: File[];
  /** Mailboxes this user may send from (Session 18). */
  accounts?: MailAccount[];
}

function ToolbarButton({ active, onClick, label, children }: {
  active?: boolean; onClick: () => void; label: string; children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onMouseDown={(e) => e.preventDefault()} // keep editor selection
      onClick={onClick}
      title={label}
      className={`px-2 py-1 rounded text-xs ${active ? "bg-accent-100 text-accent-900" : "text-gray-500 hover:bg-gray-100"}`}
    >
      {children}
    </button>
  );
}

function Toolbar({ editor }: { editor: Editor }) {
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
    <div className="flex items-center gap-0.5 border-b border-gray-100 px-2 py-1">
      <ToolbarButton active={editor.isActive("bold")} onClick={() => editor.chain().focus().toggleBold().run()} label="Bold">
        <b>B</b>
      </ToolbarButton>
      <ToolbarButton active={editor.isActive("italic")} onClick={() => editor.chain().focus().toggleItalic().run()} label="Italic">
        <i>I</i>
      </ToolbarButton>
      <ToolbarButton active={editor.isActive("link")} onClick={setLink} label="Link">
        🔗
      </ToolbarButton>
      <ToolbarButton active={editor.isActive("bulletList")} onClick={() => editor.chain().focus().toggleBulletList().run()} label="Bullet list">
        ••
      </ToolbarButton>
      <ToolbarButton active={editor.isActive("orderedList")} onClick={() => editor.chain().focus().toggleOrderedList().run()} label="Numbered list">
        1.
      </ToolbarButton>
    </div>
  );
}

/** Live signature preview — user identity from the profile, branding from the
 *  mailbox. The SERVER appends the real signature; this only shows what it
 *  will look like (and why filling Settings → Profile is worth it). */
function SignaturePreview({ account, accountKey }: { account?: MailAccount; accountKey: string | null }) {
  const { user } = useAuth();
  if (!user) return null;
  // Prefer the real mailbox name over the key-derived guess: since Session 18
  // an account's display name is configured, not inferred from its key.
  const brand = account?.display_name ?? (accountKey ? brandFromAccountKey(accountKey) : null);
  return (
    <div className="border-t border-dashed border-gray-200 px-3 py-2 text-xs leading-relaxed text-gray-400 select-none">
      <Eyebrow className="mb-0.5">Signature (appended by the server)</Eyebrow>
      <p className="text-gray-600 font-medium">{user.name}</p>
      {user.job_title && <p>{user.job_title}</p>}
      <p>
        {brand ?? "Company"}
        {user.phone && <> · {user.phone}</>}
        {!user.job_title && !user.phone && (
          <span className="ml-1">· add job title &amp; phone in Settings → Profile</span>
        )}
      </p>
    </div>
  );
}

/** The quoted original a reply or forward ends with, if the body still ends
 *  with one, and where it starts. The quote is seeded as the last block
 *  (`lib/mailQuote.ts`); a user who deletes it simply has none.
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
  { kind, parent, draft, onDraftChange, onSent, onCancel, initialFiles, accounts = [] },
  ref,
) {
  const toast = useToast();
  const [files, setFiles] = useState<File[]>(initialFiles ?? []);
  const [sending, setSending] = useState(false);
  const fileInput = useRef<HTMLInputElement | null>(null);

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

  // The body the editor and the draft last agreed on. Set by every path that
  // writes the body (typing, setBodyHtml, the sync below), so the sync can tell
  // a value from OUTSIDE (a seed, a restored draft) from the editor's own echo.
  const lastSynced = useRef<string | null>(null);

  const editor = useEditor({
    extensions: [StarterKit, Link.configure({ openOnClick: false })],
    content: draft.body_html || "<p></p>",
    onUpdate: ({ editor: e }) => {
      const html = e.getHTML();
      lastSynced.current = html;
      onDraftChange({ body_html: html });
    },
    editorProps: {
      // `rich-text`, not the `prose-sm` that stood here until MK-5 — that class
      // has never existed in this project. See `index.css`.
      attributes: { class: "rich-text focus:outline-none min-h-28 px-3 py-2 text-sm text-gray-800" },
    },
  });

  // A body that arrives from outside after mount → into the editor.
  //
  // Bug from production (the operator, 2026-11-30: "forwarding does not send the
  // content"). This effect used to run on `[editor]` only, i.e. once. TipTap 3
  // creates the editor during the first render, so that one run saw an EMPTY
  // draft: the forward's quote is seeded by MailPage's effect, which runs
  // after this child's. The quote reached the draft (and localStorage) but
  // never the editor, and Send reads the editor. A fresh forward therefore
  // always went out without the original; only re-opening a kept draft showed
  // it, because then the body was there at mount. Now it follows the draft,
  // and `lastSynced` keeps the editor's own echo from being pushed back in
  // (which would reset the cursor on every keystroke).
  useEffect(() => {
    if (!editor) return;
    const html = draft.body_html;
    if (!html || html === lastSynced.current) return;
    if (editor.getHTML() !== html) {
      editor.commands.setContent(html, { emitUpdate: false });
    }
    lastSynced.current = html;
  }, [editor, draft.body_html]);

  useImperativeHandle(ref, () => ({
    setBodyHtml: (html: string) => {
      if (!editor) return;
      // An AI draft replaces what the user wrote, never the quoted original
      // under it: the quote node (as the user may have trimmed it) is put back
      // after the new text.
      const quote = trailingQuote(editor, kind);
      editor
        .chain()
        .setContent(html, { emitUpdate: false })
        .command(({ tr }) => {
          if (quote) tr.insert(tr.doc.content.size, quote.node);
          return true;
        })
        .run();
      const next = editor.getHTML();
      lastSynced.current = next;
      onDraftChange({ body_html: next });
    },
    getBodyText: () => (editor ? ownText(editor, kind) : ""),
  }), [editor, kind, onDraftChange]);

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
    setFiles(next);
  }

  async function send() {
    const bodyHtml = editor?.getHTML() ?? "";
    const isReply = (kind === "reply" || kind === "reply-all") && parent;
    // A reply needs words of its own; the quote alone is not a reply. A
    // forward may go without a note, the forwarded mail is its content.
    const content = editor ? (isReply ? ownText(editor, kind) : editor.getText().trim()) : "";
    if (!editor || content === "") {
      toast("The message is empty.", "error");
      return;
    }
    if (!isReply && !draft.to.trim()) {
      toast("Add at least one recipient.", "error");
      return;
    }
    if (!isReply && !draft.subject.trim()) {
      toast("Add a subject.", "error");
      return;
    }

    const form = new FormData();
    form.append("body_html", bodyHtml);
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

    setSending(true);
    try {
      const url = isReply ? `/mail/${parent!.id}/reply` : "/mail/send";
      await api.post(url, form, { headers: { "Content-Type": "multipart/form-data" } });
      toast("Mail sent.");
      onSent();
    } catch (err) {
      // Error semantics (S7 handoff #3): 400 validation, 502 retry ok,
      // 500 "WAS delivered" → do NOT retry (a second click would double-send).
      const resp = (err as { response?: { status?: number; data?: { detail?: string } } })?.response;
      const detail = resp?.data?.detail;
      if (resp?.status === 500 && detail?.includes("WAS delivered")) {
        toast("The mail WAS delivered but saving it locally failed; do NOT send again. Check the Sent folder after the next sync.", "error");
        onSent(); // treat as sent: clear the draft so a retry isn't tempting
      } else if (resp?.status === 502) {
        toast(`Delivery failed; the mail was NOT sent. You can try again. ${detail ?? ""}`, "error");
      } else {
        toast(detail ?? "Sending failed.", "error");
      }
    } finally {
      setSending(false);
    }
  }

  const title =
    kind === "reply" ? `Reply to ${parent?.from_addr}`
    : kind === "reply-all" ? `Reply all, to ${parent?.from_addr}`
    : kind === "forward" ? "Forward"
    : "New mail";

  return (
    // A column, so that when the page gives the composer less height than its
    // content (a long quote chain), the text area is what gives way: it is the
    // only child that can scroll, every other row keeps its height.
    <div className="flex flex-col min-h-0 max-h-full border border-accent-200 rounded-lg bg-card">
      <div className="flex items-center px-3 py-2 border-b border-gray-100">
        <span className="text-xs font-medium text-gray-700">{title}</span>
        <button
          onClick={() => onCancel(editor ? ownText(editor, kind).length > 0 : false)}
          className="ml-auto text-xs text-gray-400 hover:text-gray-700"
        >
          ✕ Close
        </button>
      </div>

      {/* Sender picker (Session 18). Hidden with a single mailbox — a "From"
          row that can only say one thing is a row that teaches nothing.
          Replies show it too: they start on the mailbox that received the mail
          and can be switched. */}
      {sendable.length > 1 && (
        <div className="px-3 pt-2">
          <Select
            dense
            fluid
            aria-label="Send from"
            value={outgoingKey ?? ""}
            onChange={(e) => onDraftChange({ account_key: e.target.value })}
          >
            {sendable.map((a) => (
              <option key={a.account_key} value={a.account_key}>
                From: {a.display_name ? `${a.display_name} <${a.address}>` : a.address}
                {a.scope === "personal" ? " (personal)" : ""}
              </option>
            ))}
          </Select>
          {isReplyKind && outgoingKey !== defaultKey && (
            <p className="text-xs text-gray-400 mt-1">
              Answering from a different mailbox than the one that received this mail.
            </p>
          )}
        </div>
      )}

      {/* Address fields — replies resolve To server-side; reply-all exposes cc */}
      {kind !== "reply" && (
        <div className="px-3 pt-2 space-y-1.5">
          {/* Both fields suggest CRM contacts while you type (extra round,
              2026-07-29). Cc as well as To — the address you want on copy is a
              contact just as often as the one you are writing to. */}
          {(kind === "new" || kind === "forward") && (
            <AddressField
              value={draft.to}
              onChange={(to) => onDraftChange({ to })}
              placeholder="To (comma-separated)"
            />
          )}
          <AddressField
            value={draft.cc}
            onChange={(cc) => onDraftChange({ cc })}
            placeholder="Cc (comma-separated, optional)"
          />
          {(kind === "new" || kind === "forward") && (
            <Input
              type="text"
              dense
              fluid
              value={draft.subject}
              onChange={(e) => onDraftChange({ subject: e.target.value })}
              placeholder="Subject"
              className="w-full"
            />
          )}
        </div>
      )}

      {editor && <Toolbar editor={editor} />}
      {/* The text scrolls inside itself (the operator, 2026-12-07). A reply carries
          the whole quote chain since the reply-quote fix, and the composer sat
          under the reading pane growing with it, so a long thread pushed the
          toolbar's neighbours, the attachments and Send below the screen.
          Capped at half the viewport, and below that it takes whatever the
          column leaves (the page header and the instance banner eat their
          share first, measured at 532px of a 768px window). */}
      <div className="min-h-[7rem] max-h-[50vh] overflow-y-auto">
        <EditorContent editor={editor} />
      </div>

      {/* Attachments */}
      {files.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-3 pb-2">
          {files.map((f, i) => (
            <span key={`${f.name}-${i}`} className="flex items-center gap-1 text-xs bg-gray-50 border border-gray-200 rounded px-2 py-1">
              📎 {f.name} <span className="text-gray-400">{formatBytes(f.size)}</span>
              <button onClick={() => setFiles(files.filter((_, j) => j !== i))} className="text-gray-400 hover:text-red-600 ml-0.5">✕</button>
            </span>
          ))}
        </div>
      )}

      <SignaturePreview account={outgoingAccount} accountKey={outgoingKey} />

      <div className="flex items-center gap-2 px-3 py-2 border-t border-gray-100">
        <Button variant="primary" size="sm" onClick={send} disabled={sending}>
          {sending ? "Sending…" : "Send"}
        </Button>
        <input ref={fileInput} type="file" multiple hidden onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
        <Button size="sm" onClick={() => fileInput.current?.click()}>
          📎 Attach
        </Button>
        <span className="text-xs text-gray-400 ml-auto">max 10 files · 20 MB each · 25 MB total</span>
      </div>
    </div>
  );
});

export default ReplyEditor;
