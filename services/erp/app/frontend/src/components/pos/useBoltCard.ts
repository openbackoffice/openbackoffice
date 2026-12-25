import { useCallback, useEffect, useRef, useState } from "react";

// Reading a Bolt Card in the browser (POS-BTC-2).
//
// Web NFC exists only in Chromium on Android. On the Bitcoinize, Cromite has
// it (measured 2026-10-01: `scan()` started, a bank card without NDEF data
// reported a reading error, which is what a non-Bolt card should do). Every
// other browser simply never shows the card hint.
//
// the operator’s brief: QR and NFC live at the same time, the guest taps and nobody
// at the counter touches anything. The one exception is the browser's own
// permission prompt, which needs a tap the FIRST time on a device; after that
// `scan()` starts by itself whenever the payment screen opens.
//
// This hook only reads. What the card's link is worth is decided by the
// backend, which calls the issuer (services/boltcard.py), never the browser.

/** The slice of the Web NFC API used here. TypeScript's DOM types do not
 *  carry it, and `any` is not allowed in this codebase. */
interface NdefRecordLike {
  recordType: string;
  data?: DataView;
  encoding?: string;
}
interface NdefReadingEvent extends Event {
  message: { records: NdefRecordLike[] };
}
interface NdefReaderLike extends EventTarget {
  scan(options?: { signal?: AbortSignal }): Promise<void>;
}
type NdefReaderCtor = new () => NdefReaderLike;

function readerCtor(): NdefReaderCtor | undefined {
  return (window as unknown as { NDEFReader?: NdefReaderCtor }).NDEFReader;
}

/** The card's payment link out of an NDEF message, or null. A Bolt Card
 *  writes it as a URL record (`lnurlw://…`); some issuers use a text record
 *  or plain https. */
export function linkFromRecords(records: NdefRecordLike[]): string | null {
  for (const record of records) {
    if (!record.data) continue;
    if (!["url", "absolute-url", "text"].includes(record.recordType)) continue;
    let text: string;
    try {
      text = new TextDecoder(record.encoding || "utf-8").decode(record.data).trim();
    } catch {
      continue;
    }
    if (/^lnurlw:\/\//i.test(text) || /^https:\/\//i.test(text)) return text;
  }
  return null;
}

export type CardReaderState =
  /** No Web NFC here (a laptop, Firefox, …): show nothing. */
  | "unsupported"
  /** Supported, but the browser wants one tap to allow NFC. */
  | "needs_permission"
  | "listening"
  /** The browser or the device refused (NFC switched off, permission denied). */
  | "blocked";

export function useBoltCard(enabled: boolean, onLink: (link: string) => void, onUnreadable: () => void) {
  const supported = typeof window !== "undefined" && readerCtor() !== undefined;
  const [state, setState] = useState<CardReaderState>(supported ? "needs_permission" : "unsupported");
  const abort = useRef<AbortController | null>(null);
  // Fresh callbacks without restarting the scan on every render.
  const handlers = useRef({ onLink, onUnreadable });
  handlers.current = { onLink, onUnreadable };

  const stop = useCallback(() => {
    abort.current?.abort();
    abort.current = null;
  }, []);

  const start = useCallback(async () => {
    const Ctor = readerCtor();
    if (!Ctor || abort.current) return;
    const controller = new AbortController();
    abort.current = controller;
    try {
      const reader = new Ctor();
      reader.addEventListener("reading", (event) => {
        const link = linkFromRecords((event as NdefReadingEvent).message.records);
        if (link) handlers.current.onLink(link);
        else handlers.current.onUnreadable();
      });
      // A card without NDEF data (a bank card, a hotel key) lands here.
      reader.addEventListener("readingerror", () => handlers.current.onUnreadable());
      await reader.scan({ signal: controller.signal });
      setState("listening");
    } catch (err) {
      abort.current = null;
      // NotAllowedError: the prompt was dismissed or NFC is blocked for the
      // site. NotReadableError: NFC is switched off on the device.
      setState(err instanceof DOMException && err.name === "AbortError" ? "needs_permission" : "blocked");
    }
  }, []);

  useEffect(() => {
    if (!enabled || !supported) {
      stop();
      return;
    }
    let cancelled = false;
    // Start by itself only where the permission is already granted: a scan
    // that would raise the prompt needs a user gesture, and without one it
    // just fails.
    const permissions = navigator.permissions as Permissions | undefined;
    permissions
      ?.query({ name: "nfc" as PermissionName })
      .then((status) => {
        if (!cancelled && status.state === "granted") void start();
      })
      .catch(() => {
        // Browsers that do not know the "nfc" permission name: wait for the tap.
      });
    return () => {
      cancelled = true;
      stop();
    };
  }, [enabled, supported, start, stop]);

  return { state, start };
}
