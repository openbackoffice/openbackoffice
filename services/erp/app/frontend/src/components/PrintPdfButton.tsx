import { useState } from "react";
import { Button, cx } from "@/components/ui";
import { useToast } from "@/components/Toast";
import { printBlob } from "@/lib/staffFormat";

/**
 * One printer button for every generated PDF in the app (DRUCK-1, 2026-09-11).
 *
 * the operator asked for a print icon wherever the ERP can generate a PDF, and for
 * the click to reach the print dialog directly. Both halves live here rather
 * than at each call site, because there are ten such places and the previous
 * round found two of them had already drifted into hand-rolled copies of the
 * same four lines (`SellPage`, `JournalPage`).
 *
 * The glyph is drawn in the NavIcons house style — 24-unit box, 1.5 stroke,
 * `currentColor` — so it sits next to the existing "… PDF ↗" links without
 * pulling in an icon package for one shape.
 *
 * It never claims more than it did: when the browser refuses to print a
 * `blob:` PDF (Firefox, some mobile engines), `printBlob` opens the tab
 * instead and the toast says so, so nobody stands at the printer waiting.
 */
export function PrintPdfButton({
  url,
  label = "Print",
  title,
  size = "sm",
  className,
  onPrinted,
}: {
  url: string;
  /** Visible text. Pass `""` for icon-only, where the row already says what it is. */
  label?: string;
  /** Accessible name — required when `label` is empty, ignored otherwise. */
  title?: string;
  /** Match the row it sits in: `sm` next to text links, `md` next to md buttons. */
  size?: "sm" | "md";
  className?: string;
  /** The PDF went to the print dialog, or to a tab to print from. */
  onPrinted?: () => void;
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function run() {
    setBusy(true);
    try {
      const how = await printBlob(url);
      if (how === "opened") {
        toast("Your browser would not print directly — the PDF opened in a tab.");
      }
      onPrinted?.();
    } catch {
      toast("Could not render the PDF.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Button
      variant="ghost"
      size={size}
      onClick={run}
      disabled={busy}
      aria-label={label ? undefined : (title ?? "Print")}
      title={title ?? (label ? undefined : "Print")}
      // Icon-only sits in rows of text links, where the default `px-3` pill
      // reads as a second button rather than an affordance on the row.
      className={cx(label ? undefined : "px-2", className)}
    >
      <PrinterIcon />
      {label}
    </Button>
  );
}

function PrinterIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      className="w-4 h-4 flex-shrink-0"
      aria-hidden="true"
    >
      <path d="M6 9V3h12v6" />
      <path d="M6 18H4a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-2" />
      <rect x="6" y="14" width="12" height="7" rx="1" />
    </svg>
  );
}
