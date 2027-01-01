import { ReactNode, useState } from "react";
import { Select, cx, TOUCH_HIT } from "@/components/ui";
import type { WidgetDef } from "@/components/dashboard/registry";
import type { WidgetPref } from "@/lib/types";

// Edit-mode chrome around a live widget (D62, the operator 2026-07-26: "customize
// sollte direkt im dashboard auch möglich sein, mit drag and drop … so wie ein
// bearbeitungs-modus").
//
// The widget keeps rendering underneath so the board still looks like the board
// being rearranged, but a scrim takes its pointer events: without that, a drag
// started on the calendar would land inside the calendar's own scroll area
// instead of moving the tile.
//
// `draggable` is switched off while the pointer sits on the controls. A select
// inside a draggable element otherwise starts a drag instead of opening, which
// is a long-standing HTML5 drag-and-drop trap.
export default function EditableTile({
  def,
  pref,
  span,
  isDragging,
  isDropTarget,
  onDragStart,
  onDragEnter,
  onDragEnd,
  onDrop,
  onSetSpan,
  onHide,
  onSettings,
  children,
}: {
  def: WidgetDef;
  pref: WidgetPref;
  span: 1 | 2;
  isDragging: boolean;
  isDropTarget: boolean;
  onDragStart: () => void;
  onDragEnter: () => void;
  onDragEnd: () => void;
  onDrop: () => void;
  onSetSpan: (span: 1 | 2) => void;
  onHide: () => void;
  onSettings: (settings: Record<string, unknown>) => void;
  children: ReactNode;
}) {
  const [dragEnabled, setDragEnabled] = useState(true);

  return (
    <div
      draggable={dragEnabled}
      onDragStart={(e) => {
        e.dataTransfer.effectAllowed = "move";
        // Firefox refuses to start a drag without data on the transfer.
        e.dataTransfer.setData("text/plain", pref.key);
        onDragStart();
      }}
      onDragEnter={onDragEnter}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        onDrop();
      }}
      onDragEnd={onDragEnd}
      className={cx(
        // Room for its own controls: the counters are lower than those are on a phone.
        "relative h-full min-w-0 rounded-xl transition-opacity max-md:min-h-32",
        isDragging && "opacity-40",
        dragEnabled && "cursor-grab active:cursor-grabbing",
      )}
    >
      <div className="pointer-events-none select-none h-full">{children}</div>

      <div
        className={cx(
          "absolute inset-0 rounded-xl border-2 border-dashed bg-bg/60 flex flex-col",
          isDropTarget ? "border-accent-500" : "border-border-strong",
        )}
      >
        <div
          className="flex items-center gap-2 flex-wrap px-3 py-2 max-md:pb-3 bg-card rounded-t-lg border-b border-border"
          onMouseEnter={() => setDragEnabled(false)}
          onMouseLeave={() => setDragEnabled(true)}
        >
          <span aria-hidden className="text-gray-400 text-sm leading-none">⠿</span>
          <span className="min-w-0 grow basis-32 truncate text-sm text-gray-900">{def.title}</span>

          {def.SettingsEditor && (
            <def.SettingsEditor settings={pref.settings ?? {}} onChange={onSettings} />
          )}

          <label className="flex items-center gap-1.5 text-xs text-gray-500">
            Width
            <Select
              dense
              value={String(span)}
              onChange={(e) => onSetSpan(Number(e.target.value) === 2 ? 2 : 1)}
              aria-label={`Width of ${def.title}`}
            >
              <option value="1">Half</option>
              <option value="2">Full</option>
            </Select>
          </label>

          <button
            type="button"
            onClick={onHide}
            title={`Hide ${def.title}`}
            aria-label={`Hide ${def.title}`}
            className={cx("text-xs text-gray-400 hover:text-red-500 rounded px-1.5 py-0.5 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500", TOUCH_HIT)}
          >
            Hide
          </button>
        </div>
      </div>
    </div>
  );
}
