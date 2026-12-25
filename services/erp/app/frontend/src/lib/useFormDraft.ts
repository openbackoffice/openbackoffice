import { useCallback, useEffect, useRef, useState } from "react";

const PREFIX = "form-draft-";

/** Older than this and it is not a recovery, it is clutter. */
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;

interface StoredDraft<T> {
  savedAt: number;
  values: T;
}

export interface FormDraft<T> {
  /** A draft found on mount, or null. Null once restored or discarded. */
  recovered: { values: T; savedAt: Date } | null;
  /** Take the recovered values (the caller writes them into its own state). */
  restore: () => T | null;
  /** Throw the recovered draft away. */
  discard: () => void;
  /** Wipe the stored draft — call after a successful submit. */
  clear: () => void;
}

/**
 * Keep an unsaved form in localStorage so an interruption cannot eat it (FB1).
 *
 * This is the safety net, not the fix: `useSessionKeepAlive` and the
 * single-flight refresh are what stop the interruption happening. But a form can
 * also be lost to a stray reload, a closed tab or a flat battery, and none of
 * those are auth problems. So the draft is worth having on its own terms.
 *
 * RESTORING IS NEVER AUTOMATIC. Silently repopulating a form is how someone ends
 * up filing a half-written note from last Tuesday without noticing. The hook
 * reports what it found; the screen offers it; the person decides.
 *
 * `key` must identify the FORM AND ITS SUBJECT — "person-edit-42", not
 * "person-edit" — or contact 42's draft turns up in contact 43's form.
 */
export function useFormDraft<T>(
  key: string,
  values: T,
  options: { enabled?: boolean; dirty?: boolean } = {},
): FormDraft<T> {
  const { enabled = true, dirty = true } = options;
  const storageKey = PREFIX + key;
  const [recovered, setRecovered] = useState<{ values: T; savedAt: Date } | null>(null);
  // Read once, on mount, BEFORE the first write can overwrite what we came for.
  const checked = useRef(false);

  useEffect(() => {
    if (!enabled || checked.current) return;
    checked.current = true;
    try {
      const raw = localStorage.getItem(storageKey);
      if (!raw) return;
      const stored = JSON.parse(raw) as StoredDraft<T>;
      if (Date.now() - stored.savedAt > MAX_AGE_MS) {
        localStorage.removeItem(storageKey);
        return;
      }
      setRecovered({ values: stored.values, savedAt: new Date(stored.savedAt) });
    } catch {
      localStorage.removeItem(storageKey);
    }
  }, [storageKey, enabled]);

  useEffect(() => {
    // `dirty` is the caller's answer to "has anyone typed anything yet". Without
    // it, merely opening a form would store a draft of its empty state and then
    // offer to restore nothing at all, on every screen, forever.
    if (!enabled || !dirty || !checked.current) return;
    const t = window.setTimeout(() => {
      try {
        const payload: StoredDraft<T> = { savedAt: Date.now(), values };
        localStorage.setItem(storageKey, JSON.stringify(payload));
      } catch {
        // Quota, private mode, a value that will not serialise: a missing draft
        // is not worth breaking the form the user is currently typing into.
      }
    }, 500);
    return () => window.clearTimeout(t);
  }, [storageKey, enabled, dirty, values]);

  const clear = useCallback(() => {
    localStorage.removeItem(storageKey);
  }, [storageKey]);

  const restore = useCallback(() => {
    const found = recovered?.values ?? null;
    setRecovered(null);
    return found;
  }, [recovered]);

  const discard = useCallback(() => {
    setRecovered(null);
    localStorage.removeItem(storageKey);
  }, [storageKey]);

  return { recovered, restore, discard, clear };
}

/**
 * Drop every stored draft. Called on logout: a shared machine must not offer
 * one person's half-written note to the next, the same rule the mail drafts
 * have followed since Session 8.
 */
export function clearAllFormDrafts() {
  for (const k of Object.keys(localStorage)) {
    if (k.startsWith(PREFIX)) localStorage.removeItem(k);
  }
}
