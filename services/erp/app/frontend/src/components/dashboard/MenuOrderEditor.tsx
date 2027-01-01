import { useEffect, useState } from "react";
import Icon from "@/components/Icon";
import { Button, Card, Eyebrow, TOUCH_HIT, cx, FLAT_ON_PHONE } from "@/components/ui";
import { MODULE_ICONS } from "@/components/NavIcons";
import { useToast } from "@/components/Toast";
import { canHide, useNav } from "@/lib/nav";

/** Sidebar order and visibility, edited from the dashboard (23-A, FB6).
 *
 *  It used to be a "Reorder menu" button inside the sidebar itself. the operator
 *  moved it here (2026-08-01: "reorder menu soll auch nach 'edit dashboard'
 *  wandern, nicht mehr im menu"), which is the better home for the same reason
 *  D62 moved the widget customiser onto the board: everything that arranges
 *  YOUR view of the app is now behind one control, and the sidebar goes back to
 *  being only navigation.
 *
 *  FB6 added hiding, and with it the one thing this component must get right:
 *  **it works on the UNFILTERED list.** Fed the sidebar's own entries it could
 *  only ever hide, never restore — the moment an entry disappeared from the
 *  sidebar it would disappear from its own editor. Hidden entries render
 *  dimmed, in place, with the toggle that brings them back.
 *
 *  What this is NOT: a permission. The route and the API keep checking (
 *  `RequireModule`, `require_module`), and a hidden entry stays reachable by
 *  URL — a test in the suite holds that down, because "the menu no longer
 *  offers it" is exactly the reasoning that produced SEC-B-18.
 *
 *  Saving is immediate rather than batched with the widget layout. The two are
 *  different records on different endpoints, and a Cancel that reverted the
 *  tiles but not the menu — or worse, appeared to revert both — would be a lie.
 *  Each drop is one small, visible change. */
export default function MenuOrderEditor() {
  const { all, hidden, usingDefault, saveOrder, saveHidden, resetHidden } = useNav();
  const toast = useToast();

  // Local copy so a drag reads instantly instead of waiting for the round trip.
  const [order, setOrder] = useState(() => all.map((i) => i.to));
  const [dragPath, setDragPath] = useState<string | null>(null);

  // Re-sync when the server order changes underneath (another tab, a failed
  // save rolling back). Comparing the joined strings avoids a render loop on
  // a fresh array with identical contents.
  useEffect(() => {
    const fromServer = all.map((i) => i.to);
    setOrder((current) =>
      current.join("|") === fromServer.join("|") ? current : fromServer,
    );
  }, [all]);

  const byPath = new Map(all.map((i) => [i.to, i]));

  async function persist(next: string[]) {
    const previous = order;
    setOrder(next);
    try {
      await saveOrder(next);
    } catch {
      setOrder(previous);
      toast("The menu order could not be saved.", "error");
    }
  }

  function move(path: string, direction: -1 | 1) {
    const from = order.indexOf(path);
    const to = from + direction;
    if (from < 0 || to < 0 || to >= order.length) return;
    const next = order.slice();
    [next[from], next[to]] = [next[to], next[from]];
    void persist(next);
  }

  function dropOn(targetPath: string) {
    if (dragPath === null || dragPath === targetPath) return;
    const next = order.slice();
    const from = next.indexOf(dragPath);
    const to = next.indexOf(targetPath);
    setDragPath(null);
    if (from < 0 || to < 0) return;
    next.splice(to, 0, next.splice(from, 1)[0]);
    void persist(next);
  }

  async function toggleHidden(path: string) {
    // Sent as a full list rather than a delta: the stored value is the whole
    // decision, and the first save is also what turns "following my role's
    // default" into "I decided" — a delta could not express that step.
    const next = new Set(hidden);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    try {
      await saveHidden([...next]);
    } catch {
      toast("The menu could not be saved.", "error");
    }
  }

  return (
    <Card className={cx("p-4 space-y-3", FLAT_ON_PHONE)}>
      <div>
        <Eyebrow>Menu</Eyebrow>
        <p className="text-sm text-gray-400 mt-1">
          Drag an entry, or use the arrows, to reorder. Use the eye to hide one —
          hidden entries still open by their address, this only shortens the menu.
          Saved to your account, so it follows you to another computer.
        </p>
      </div>
      <ul className="flex flex-wrap gap-2">
        {order.map((path, index) => {
          const item = byPath.get(path);
          if (!item) return null;
          const ModuleIcon = MODULE_ICONS[item.icon];
          const isHidden = hidden.has(path);
          const hideable = canHide(item);
          return (
            <li
              key={path}
              draggable
              onDragStart={(e) => {
                e.dataTransfer.effectAllowed = "move";
                e.dataTransfer.setData("text/plain", path);
                setDragPath(path);
              }}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                dropOn(path);
              }}
              onDragEnd={() => setDragPath(null)}
              // One under the other on a phone: with room for a thumb, three
              // buttons and a name are wider than half of one.
              className={`flex max-md:w-full items-center gap-1.5 rounded-full border border-dashed bg-card-raised pl-3 pr-1 h-9 cursor-grab active:cursor-grabbing ${
                dragPath === path ? "opacity-40 border-accent-500" : "border-border-strong"
              }`}
            >
              {/* A finger cannot drag it; the arrows are for that. */}
              <span aria-hidden className="text-gray-400 leading-none max-md:hidden">
                ⠿
              </span>
              <ModuleIcon className="w-4 h-4 flex-shrink-0" />
              {/* Dimmed via a TOKEN, not `opacity` (design-system §1): opacity is
                  not part of `color`, so it defeats both the ramp and the
                  contrast audit. `gray-400` is the faint text step and still
                  clears the floor. A line through it says "hidden" without
                  relying on colour alone. */}
              <span
                className={`text-sm max-md:min-w-0 max-md:flex-1 max-md:truncate ${
                  isHidden ? "text-gray-400 line-through" : "text-gray-700"
                }`}
              >
                {item.label}
              </span>
              {hideable && (
                <button
                  type="button"
                  onClick={() => void toggleHidden(path)}
                  aria-pressed={isHidden}
                  aria-label={
                    isHidden ? `Show ${item.label} in the menu` : `Hide ${item.label} from the menu`
                  }
                  title={isHidden ? "Show in the menu" : "Hide from the menu"}
                  className={cx("px-1.5 py-1 text-xs text-gray-400 hover:text-gray-900 rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500", TOUCH_HIT)}
                >
                  <span aria-hidden>{isHidden ? <Icon name="block" inline /> : <Icon name="eye" inline />}</span>
                </button>
              )}
              {/* The keyboard path. Native drag and drop has none, so a reorder
                  that only drags is a reorder some people cannot do. */}
              <span className="flex items-center">
                <button
                  type="button"
                  onClick={() => move(path, -1)}
                  disabled={index === 0}
                  aria-label={`Move ${item.label} earlier`}
                  className={cx("px-1.5 py-1 text-xs text-gray-400 hover:text-gray-900 disabled:opacity-30 rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500", TOUCH_HIT)}
                >
                  <Icon name="back" inline />
                </button>
                <button
                  type="button"
                  onClick={() => move(path, 1)}
                  disabled={index === order.length - 1}
                  aria-label={`Move ${item.label} later`}
                  className={cx("px-1.5 py-1 text-xs text-gray-400 hover:text-gray-900 disabled:opacity-30 rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500", TOUCH_HIT)}
                >
                  <Icon name="next" inline />
                </button>
              </span>
            </li>
          );
        })}
      </ul>
      <p className="text-xs text-gray-400">
        {usingDefault
          ? "Following the suggested menu for your role. Hide or show anything and it becomes your own."
          : "This is your own menu."}
        {!usingDefault && (
          <Button
            size="sm"
            variant="ghost"
            className="ml-2"
            onClick={async () => {
              try {
                await resetHidden();
              } catch {
                toast("Could not restore the default.", "error");
              }
            }}
          >
            Use my role's suggestion
          </Button>
        )}
      </p>
    </Card>
  );
}
