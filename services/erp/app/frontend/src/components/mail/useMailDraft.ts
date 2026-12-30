import { useCallback, useRef, useState } from "react";

// Per-mail draft persistence (S8 spec item 7): body + context + instructions
// survive tab switches and reloads via localStorage. Keys: mail-draft-{id}
// for replies, mail-draft-fwd-{id} for forwards, mail-draft-new for compose.
// Cleared on send and on logout (AuthContext strips the whole prefix).

export interface DraftKbRef {
  path: string;
  title: string;
}

export interface DraftSnippet {
  label: string;
  text: string;
  is_style_sample: boolean;
}

export interface DraftMailRef {
  mail_id: number;
  label: string;
  is_style_sample: boolean;
}

export interface DraftContext {
  kb: DraftKbRef[];
  snippets: DraftSnippet[];
  mails: DraftMailRef[];
}

export interface MailDraft {
  /** What the user wrote. The quoted original is in `quote_html`. */
  body_html: string;
  /** The quoted original under the message. Its own field since MOB-MAIL: inside
   *  the editor it was re-serialised on every keystroke, and it was a second
   *  place for the caret to land. Drafts saved before that still carry it at the
   *  end of `body_html` and keep working, they just have none here. */
  quote_html: string;
  to: string;
  cc: string;
  subject: string;
  instructions: string;
  context: DraftContext;
  /** Which mailbox to send from (Session 18). Empty = let the backend pick.
   *  Persisted with the rest of the draft, so a compose window resumed the next
   *  morning still goes out from the mailbox it was written for. Replies ignore
   *  this — they always answer through the mailbox the mail arrived on. */
  account_key: string;
}

export const EMPTY_DRAFT: MailDraft = {
  body_html: "",
  quote_html: "",
  to: "",
  cc: "",
  subject: "",
  instructions: "",
  context: { kb: [], snippets: [], mails: [] },
  account_key: "",
};

export function contextCount(ctx: DraftContext): number {
  return ctx.kb.length + ctx.snippets.length + ctx.mails.length;
}

function load(key: string): MailDraft | null {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return { ...EMPTY_DRAFT, ...parsed, context: { ...EMPTY_DRAFT.context, ...(parsed.context ?? {}) } };
  } catch {
    return null;
  }
}

function save(key: string, draft: MailDraft) {
  try {
    localStorage.setItem(key, JSON.stringify(draft));
  } catch {
    // Quota exceeded: the in-memory draft still works for this session.
  }
}

/** Draft state bound to a localStorage key. Key null = volatile only. */
export function useMailDraft(storageKey: string | null) {
  const [draft, setDraft] = useState<MailDraft>(() =>
    storageKey ? load(storageKey) ?? EMPTY_DRAFT : EMPTY_DRAFT,
  );
  const [loadedKey, setLoadedKey] = useState(storageKey);

  // Key change (other mail opened) → load that mail's persisted draft.
  // Adjusted DURING render (React's derived-state pattern), not in an effect:
  // consumers seeding cc/subject right after a switch must never see the
  // previous mail's draft for one render.
  //
  // The key last loaded is STATE, not a ref (MOB-MAIL, 2026-12-29). React may
  // run a render and throw it away. A ref keeps the mark "loaded" from such a
  // render while the draft it loaded is gone, and then a kept mail opened empty
  // and the next letter saved over it.
  if (loadedKey !== storageKey) {
    setLoadedKey(storageKey);
    setDraft(storageKey ? load(storageKey) ?? EMPTY_DRAFT : EMPTY_DRAFT);
  }

  // What the callbacks below work on: the open draft and its key.
  const keyRef = useRef(storageKey);
  const latest = useRef(draft);
  keyRef.current = storageKey;
  latest.current = draft;

  const update = useCallback((patch: Partial<MailDraft>) => {
    latest.current = { ...latest.current, ...patch };
    if (keyRef.current) save(keyRef.current, latest.current);
    setDraft(latest.current);
  }, []);

  /** Update the draft of ONE mail, whichever is open by now. The editor saves
   *  with a delay, and its last save may arrive after the user has moved on; it
   *  must land in the draft it was typed into, never in the current one. */
  const updateFor = useCallback((key: string, patch: Partial<MailDraft>) => {
    if (keyRef.current === key) update(patch);
    else save(key, { ...(load(key) ?? EMPTY_DRAFT), ...patch });
  }, [update]);

  /** Throw away the draft of ONE mail. By key for the same reason: when a mail
   *  has gone out, the user may be writing the next one already. */
  const clearFor = useCallback((key: string) => {
    localStorage.removeItem(key);
    if (keyRef.current !== key) return;
    latest.current = EMPTY_DRAFT;
    setDraft(EMPTY_DRAFT);
  }, []);

  const clear = useCallback(() => {
    if (keyRef.current) clearFor(keyRef.current);
  }, [clearFor]);

  return { draft, update, updateFor, clear, clearFor };
}
