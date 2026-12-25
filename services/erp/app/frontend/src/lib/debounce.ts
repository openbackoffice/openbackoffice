/** A trailing debounce: `call(v)` runs `fn` once, `waitMs` after the LAST call.
 *
 *  BLOG-STREAMLINE. The content search wrote every keystroke into the URL,
 *  every URL change started a new query, and a new query without data put the
 *  list (and the search field inside it) back into its loading state, so the
 *  field unmounted after one letter. Two fixes, both needed: the lists keep
 *  their previous data while the next arrives (`placeholderData`), and the
 *  field only reports a pause, not a keystroke. This is the second half,
 *  kept free of React so it can be tested with a fake clock.
 */
export interface Debounced<T> {
  call: (value: T) => void;
  /** Run a pending call now (e.g. on Enter), or do nothing. */
  flush: () => void;
  cancel: () => void;
}

export function debounce<T>(fn: (value: T) => void, waitMs: number): Debounced<T> {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pending: { value: T } | null = null;
  const run = () => {
    timer = null;
    if (pending) {
      const { value } = pending;
      pending = null;
      fn(value);
    }
  };
  return {
    call(value: T) {
      pending = { value };
      if (timer) clearTimeout(timer);
      timer = setTimeout(run, waitMs);
    },
    flush() {
      if (timer) clearTimeout(timer);
      run();
    },
    cancel() {
      if (timer) clearTimeout(timer);
      timer = null;
      pending = null;
    },
  };
}
