import { useCallback, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";

/** A collapsible group of settings (AI-SET-1, the operator 2026-11-30: Settings → AI
 *  had grown into one long list, "possibly collapsible section titles so one
 *  finds things faster").
 *
 *  Deliberately a heading row and not a Card: the things inside are Cards
 *  already (AssistantCard, the task cards' panel, the update card), and a card
 *  inside a card is a second frame that says nothing. The row is a real
 *  `<button>` with `aria-expanded`, so it works from the keyboard and a screen
 *  reader announces the state.
 *
 *  Which sections are open lives in the URL (`?open=mail,costs`), like every
 *  other piece of view state here: a link to "the mail settings" is a link,
 *  and reload keeps what was open.
 */
export function SettingsSection({
  id,
  title,
  description,
  summary,
  open,
  onToggle,
  children,
}: {
  id: string;
  title: string;
  description?: string;
  /** Badges after the title: counts, and what needs attention. */
  summary?: ReactNode;
  open: boolean;
  onToggle: (id: string) => void;
  children: ReactNode;
}) {
  const bodyId = `settings-section-${id}`;
  return (
    <section aria-labelledby={`${bodyId}-title`}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => onToggle(id)}
        className="w-full flex flex-wrap items-start justify-between gap-x-3 py-3 border-b border-border text-left rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500"
      >
        <span className="min-w-0 grow basis-40">
          <span id={`${bodyId}-title`} className="block text-lg font-medium text-gray-900">
            {title}
          </span>
          {description && <span className="block text-xs text-gray-500 mt-0.5">{description}</span>}
        </span>
        <span className="ml-auto flex items-center gap-2 flex-wrap justify-end pt-1">
          {summary}
          <svg
            aria-hidden="true"
            viewBox="0 0 20 20"
            className={`h-4 w-4 text-gray-500 transition-transform ${open ? "rotate-180" : ""}`}
          >
            <path d="M5 7.5l5 5 5-5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
      </button>
      {open && (
        <div id={bodyId} className="pt-4 pb-2 space-y-4">
          {children}
        </div>
      )}
    </section>
  );
}

/** Which sections are open, kept in `?open=`. Without the parameter, the
 *  `defaults` are open: on Settings → AI those are the sections that need
 *  attention, so the page opens on what is wrong. Once anything is toggled
 *  the parameter holds the exact set, an empty one included. */
export function useOpenSections(defaults: string[]): {
  isOpen: (id: string) => boolean;
  toggle: (id: string) => void;
} {
  const [params, setParams] = useSearchParams();
  const raw = params.get("open");
  const current = raw === null ? defaults : raw.split(",").filter(Boolean);

  // The defaults are joined into a key so the callback does not change on
  // every render (a fresh array each time would defeat useCallback).
  const defaultsKey = defaults.join(",");
  const toggle = useCallback(
    (id: string) => {
      // Read the set from the live URL, not from this render. Two toggles
      // before a re-render would otherwise both start from the same old set
      // and the second would undo the first; react-router's functional form
      // does not help, it hands the updater the params of the last render too
      // (measured: three quick clicks left `?open=` empty).
      const live = new URLSearchParams(window.location.search);
      const raw = live.get("open");
      const before = (raw === null ? defaultsKey : raw).split(",").filter(Boolean);
      const next = before.includes(id) ? before.filter((s) => s !== id) : [...before, id];
      live.set("open", next.join(","));
      setParams(live, { replace: true });
    },
    [defaultsKey, setParams],
  );

  return { isOpen: (id) => current.includes(id), toggle };
}
