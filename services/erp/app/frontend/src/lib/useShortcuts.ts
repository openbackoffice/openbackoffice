import { useEffect, useRef } from "react";

/** Single keys that do something on the page that is open.
 *
 *  They stay out of the way of everything a key already means: not while a field
 *  or the editor has the focus, not together with Ctrl, Alt or Cmd, not while a
 *  dialog is open, and not on auto-repeat for anything but moving (`j`, `k`). */
export type Shortcuts = Record<string, (() => void) | undefined>;

const REPEATS = new Set(["j", "k", "ArrowDown", "ArrowUp"]);

/** The part of the decision that needs no DOM. */
export function takesShortcut(
  e: Pick<KeyboardEvent, "ctrlKey" | "metaKey" | "altKey" | "repeat" | "defaultPrevented" | "key">,
  typing: boolean,
  dialogOpen: boolean,
): boolean {
  if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return false;
  if (typing || dialogOpen) return false;
  return !e.repeat || REPEATS.has(e.key);
}

function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return Boolean(el?.closest?.("input, textarea, select, [contenteditable='true']"));
}

export function useShortcuts(shortcuts: Shortcuts, active = true) {
  const latest = useRef(shortcuts);
  latest.current = shortcuts;
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      const run = latest.current[e.key];
      if (!run) return;
      const dialogOpen = document.querySelector('[role="dialog"][aria-modal="true"]') !== null;
      if (!takesShortcut(e, isTyping(e.target), dialogOpen)) return;
      e.preventDefault();
      run();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active]);
}
