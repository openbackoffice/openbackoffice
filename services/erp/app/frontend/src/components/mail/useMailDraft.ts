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
  body_html: string;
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

/** Draft state bound to a localStorage key. Key null = volatile only. */
export function useMailDraft(storageKey: string | null) {
  const [draft, setDraft] = useState<MailDraft>(() =>
    storageKey ? load(storageKey) ?? EMPTY_DRAFT : EMPTY_DRAFT,
  );
  const keyRef = useRef(storageKey);

  // Key change (other mail opened) → load that mail's persisted draft.
  // Adjusted DURING render (React's derived-state pattern), not in an effect:
  // consumers seeding cc/subject right after a switch must never see the
  // previous mail's draft for one render.
  if (keyRef.current !== storageKey) {
    keyRef.current = storageKey;
    setDraft(storageKey ? load(storageKey) ?? EMPTY_DRAFT : EMPTY_DRAFT);
  }

  const update = useCallback((patch: Partial<MailDraft>) => {
    setDraft((prev) => {
      const next = { ...prev, ...patch };
      if (keyRef.current) {
        try {
          localStorage.setItem(keyRef.current, JSON.stringify(next));
        } catch {
          // Quota exceeded — the in-memory draft still works for this session.
        }
      }
      return next;
    });
  }, []);

  const clear = useCallback(() => {
    if (keyRef.current) localStorage.removeItem(keyRef.current);
    setDraft(EMPTY_DRAFT);
  }, []);

  /** True if the user typed anything worth warning about on cancel. */
  const isDirty =
    draft.body_html.replace(/<[^>]+>/g, "").trim().length > 0 ||
    contextCount(draft.context) > 0;

  return { draft, update, clear, isDirty };
}
