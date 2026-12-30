import { createContext, useCallback, useContext, useEffect, useRef, useState, ReactNode } from "react";
import Icon from "@/components/Icon";
import { registerToastSink } from "@/lib/api";
import { useIsMobile } from "@/lib/useIsMobile";
import { useVisualViewport } from "@/lib/useVisualViewport";

// App-wide toast notifications (MVP-spec requirement, introduced Session 4c).
// Usage: const toast = useToast(); toast("Saved."); toast("Failed.", "error");

type ToastKind = "success" | "error";

/** An optional way back out of what the toast just announced (FB10 Teil 2b).
 *
 * Added for the company switcher in POS and Staff, which changes the active
 * company EVERYWHERE — Finance, CRM defaults, the dashboard, the theme. the operator
 * chose to keep that coupling rather than grow a second company state, on the
 * condition that it stops being a surprise. A message says what happened; this
 * is what makes it reversible in one click. */
interface ToastAction {
  label: string;
  onClick: () => void;
}

interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
  action?: ToastAction;
}

const ToastContext = createContext<
  ((message: string, kind?: ToastKind, action?: ToastAction) => () => void) | null
>(null);

export function useToast() {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used within ToastProvider");
  return ctx;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(1);
  const isMobile = useIsMobile();
  const box = useVisualViewport(isMobile && toasts.length > 0);
  const typing = box !== null && box.height < window.innerHeight - 150;

  const toast = useCallback(
    (message: string, kind: ToastKind = "success", action?: ToastAction) => {
      const id = nextId.current++;
      const dismiss = () => setToasts((t) => t.filter((x) => x.id !== id));
      // The same sentence once. Five requests that time out together put five
      // identical boxes over a whole phone screen.
      setToasts((t) =>
        !action && t.some((x) => x.message === message && x.kind === kind && !x.action)
          ? t
          : [...t, { id, kind, message, action }],
      );
      // An offer you cannot read in time is not an offer: a toast carrying an
      // action stays twice as long.
      setTimeout(dismiss, action ? 9000 : 4500);
      // For an offer that has stopped making sense before its time is up.
      return dismiss;
    },
    [],
  );

  // Hand the emitter to the api layer (Session HRT, block B). An axios
  // interceptor is not a component and cannot call `useToast`, but a request
  // that timed out has to be able to say so even when the caller swallowed the
  // error. `toast` is stable (empty dep array), so this runs once.
  useEffect(() => {
    registerToastSink(toast);
    return () => registerToastSink(null);
  }, [toast]);

  return (
    <ToastContext.Provider value={toast}>
      {children}
      <div
        className="fixed z-50 space-y-2 md:bottom-4 md:right-4 md:max-w-sm max-md:inset-x-2"
        // On a phone just above the thumb, because the one thing in here that is
        // ever pressed is "Undo". Not while the keyboard is open: the line above
        // it is where somebody is writing.
        style={
          !isMobile
            ? undefined
            : typing
              ? { top: (box?.top ?? 0) + 56 }
              : { bottom: "calc(var(--bar-h, 0px) + var(--float-h, 0px) + 0.75rem)" }
        }
      >
        {toasts.map((t) => (
          <div
            key={t.id}
            role={t.kind === "error" ? "alert" : "status"}
            // It covers a line of the page while it stands; a tap clears it.
            onClick={isMobile ? () => setToasts((list) => list.filter((x) => x.id !== t.id)) : undefined}
            // Both fills are bright on this dark theme, so the label is
            // near-black rather than white — white on either would fall under
            // the AA floor.
            className={`px-4 py-2.5 rounded-lg shadow-overlay text-sm flex items-start gap-2 ${
              t.kind === "error" ? "bg-red-600 text-red-fg" : "bg-gray-900 text-bg"
            }`}
          >
            <Icon name={t.kind === "error" ? "warning" : "check"} className="mt-0.5 h-4 w-4 flex-shrink-0" />
            <span>{t.message}</span>
            {t.action && (
              <button
                onClick={() => {
                  setToasts((list) => list.filter((x) => x.id !== t.id));
                  t.action?.onClick();
                }}
                className="ml-auto flex-shrink-0 underline font-medium hover:no-underline"
              >
                {t.action.label}
              </button>
            )}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}
