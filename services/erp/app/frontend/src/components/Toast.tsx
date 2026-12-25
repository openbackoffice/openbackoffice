import { createContext, useCallback, useContext, useEffect, useRef, useState, ReactNode } from "react";
import { registerToastSink } from "@/lib/api";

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
  ((message: string, kind?: ToastKind, action?: ToastAction) => void) | null
>(null);

export function useToast() {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used within ToastProvider");
  return ctx;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(1);

  const toast = useCallback(
    (message: string, kind: ToastKind = "success", action?: ToastAction) => {
      const id = nextId.current++;
      setToasts((t) => [...t, { id, kind, message, action }]);
      // An offer you cannot read in time is not an offer: a toast carrying an
      // action stays twice as long.
      setTimeout(
        () => setToasts((t) => t.filter((x) => x.id !== id)),
        action ? 9000 : 4500,
      );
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
      <div className="fixed bottom-4 right-4 z-50 space-y-2 max-w-sm">
        {toasts.map((t) => (
          <div
            key={t.id}
            // Both fills are bright on this dark theme, so the label is
            // near-black rather than white — white on either would fall under
            // the AA floor.
            className={`px-4 py-2.5 rounded-lg shadow-overlay text-sm flex items-start gap-2 ${
              t.kind === "error" ? "bg-red-600 text-red-fg" : "bg-gray-900 text-bg"
            }`}
          >
            <span className="flex-shrink-0">{t.kind === "error" ? "✕" : "✓"}</span>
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
