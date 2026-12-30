import { useEffect, useState } from "react";
import {
  connectOneDrive,
  grantOneDriveFileAccess,
  isOneDriveConnected,
  isOneDrivePickerConfigured,
  OneDriveConsentRequiredError,
  OneDriveNotConnectedError,
  pickOneDriveFile,
  type PickedFile,
  type PickMode,
} from "@/lib/onedrivePicker";
import { openOneDriveDocument, OneDriveFetchError } from "@/lib/onedriveGraph";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";

// THE shared control for every document-link field in the app (contract signed
// copy, review, POWC, leave request, incoming invoices, CRM notes …). the operator’s
// decision 2026-07-18: links are chosen from the shared OneDrive workspace via a
// picker, not typed. One component, not per-field re-implementations — the same
// reasoning as the rate formula living in one place.
//
// Two buttons by design, not one: a popup only opens while a click's user gesture
// is live, and sign-in + the picker are two popups. So the FIRST time you show a
// "Connect OneDrive" button (its own click → the Microsoft sign-in popup); once
// connected it becomes "Pick from OneDrive" (opens only the picker window). Trying
// to do both in one click is exactly what threw popup_window_error.
//
// Manual paste stays available underneath: a link forwarded via WhatsApp/mail must
// still be storable when offline or when popups are blocked. Without
// VITE_MS_CLIENT_ID the buttons hide and the field is paste-only (dev without the
// Azure app).

/** THE button that opens a stored OneDrive link as a document (23-C).
 *
 *  What it replaces everywhere it is used: a plain `<a href>` to the OneDrive
 *  WEBSITE, which builds a whole shell around a file you already chose. That
 *  slow path is what Session 4e put a viewer on the list for.
 *
 *  Without the picker configured (dev without the Azure app) it falls back to
 *  exactly that plain link, rather than rendering a button that cannot work. */
export function OneDriveDocumentOpener({
  url,
  label = <>Open <Icon name="external" inline /></>,
  className = "text-xs text-accent-500 hover:underline whitespace-nowrap disabled:opacity-40",
}: {
  url: string;
  label?: import("react").ReactNode;
  className?: string;
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  if (!isOneDrivePickerConfigured()) {
    return (
      <a href={url} target="_blank" rel="noopener noreferrer" className={className}>
        {label}
      </a>
    );
  }

  async function open() {
    // Synchronous, before the await — see `openOneDriveDocument`.
    const tab = window.open("", "_blank");
    setBusy(true);
    try {
      const { objectUrl, name, downloaded } = await openOneDriveDocument({ url: url.trim() }, tab);
      if (downloaded) toast(`Downloaded "${name}" — allow popups to open documents in a tab.`);
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 120_000);
    } catch (e) {
      tab?.close();
      if (e instanceof OneDriveNotConnectedError) {
        toast("Connect OneDrive in any document field first, then open this.", "error");
      } else if (e instanceof OneDriveConsentRequiredError) {
        toast("Microsoft needs one more approval to read files. Taking you there…");
        await grantOneDriveFileAccess();
      } else if (e instanceof OneDriveFetchError) {
        toast(e.message, "error");
      } else {
        toast("Could not open this document.", "error");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <button type="button" onClick={open} disabled={busy} className={className}
      title="Open the document itself, without loading the OneDrive website">
      {busy ? "Opening…" : label}
    </button>
  );
}

/** A saved link shown in VIEW mode: the address, plus the opener beside it.
 *
 *  Both ways out rather than one — "Open" streams the bytes here, and the
 *  address itself stays a normal link, because sometimes what you want IS the
 *  OneDrive page (rename, move, see who else has it).
 *
 *  It renders raw text when the value is not a URL at all: an intake folder
 *  path lands in the same field since Session 15-B, and dressing that up as a
 *  link would hand out a dead one. */
export function OneDriveDocumentLink({ value, className = "" }: { value: string; className?: string }) {
  const trimmed = value.trim();
  if (!/^https?:\/\//i.test(trimmed)) {
    return <span className={`text-gray-700 break-all ${className}`}>{value}</span>;
  }
  return (
    <span className={`flex flex-wrap items-baseline gap-x-2 min-w-0 ${className}`}>
      <a
        href={trimmed}
        target="_blank"
        rel="noopener noreferrer"
        className="text-accent-500 hover:underline break-all min-w-0"
      >
        {value}
      </a>
      <OneDriveDocumentOpener url={trimmed} />
    </span>
  );
}

export default function OneDriveLinkField({
  value,
  onChange,
  onPick,
  placeholder = "OneDrive link",
  className = "",
  pickMode = "files",
}: {
  value: string;
  onChange: (url: string) => void;
  /** Extra signal when the URL came from the PICKER (not typed): the picked file's
   *  name, e.g. to prefill a display-name field, plus its drive/item ids for a
   *  caller that wants to read the file itself (the incoming-invoice scanner). */
  onPick?: (file: PickedFile) => void;
  placeholder?: string;
  className?: string;
  /** "all" also offers folders — rentals link whole OneDrive folders. */
  pickMode?: PickMode;
}) {
  const toast = useToast();
  const pickerAvailable = isOneDrivePickerConfigured();
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (pickerAvailable) isOneDriveConnected().then(setConnected);
  }, [pickerAvailable]);

  async function connect() {
    setBusy(true);
    try {
      await connectOneDrive();
      setConnected(true);
      toast("Connected to OneDrive — now pick a file.");
    } catch (e) {
      // User closed the sign-in popup — not worth a red toast.
      if (e instanceof OneDriveNotConnectedError) return;
      toast(e instanceof Error ? e.message : "Could not connect to OneDrive.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function pick() {
    setBusy(true);
    try {
      const picked = await pickOneDriveFile({ mode: pickMode });
      if (picked) {
        onChange(picked.url);
        onPick?.(picked);
        toast(`Linked "${picked.name}".`);
      } // null = user cancelled — not an error, say nothing
    } catch (e) {
      // Session dropped between mount and click — fall back to the connect button.
      if (e instanceof OneDriveNotConnectedError) {
        setConnected(false);
        toast("OneDrive session ended — connect again.", "error");
      } else {
        toast(e instanceof Error ? e.message : "Could not pick from OneDrive.", "error");
      }
    } finally {
      setBusy(false);
    }
  }

  /** Open the linked document, on the list since 4e.
   *
   *  The point is to skip OneDrive's web UI, which takes several seconds to
   *  load a shell around a file you already chose. The bytes come through the
   *  same Graph call the invoice scanner has used since Session 15 — this adds
   *  a button, not an integration — and the browser renders them: PDFs and
   *  images inline, anything else as a download. That is why it is a tab and
   *  not a modal with an `iframe` (the operator’s choice at the scope sync): a modal
   *  would work for two file types and quietly fail for every other.
   *
   *  Consent is the one rough edge and it is Microsoft's, not ours: picking a
   *  file and READING it are separate approvals, and the second cannot always
   *  be granted silently. That path is a full-page REDIRECT, never a popup —
   *  Session 4e spent four failed attempts learning that popups lose the race
   *  against MSAL's own window handling. */
  async function openDocument() {
    const url = value.trim();
    if (!url) return;

    // Opened BEFORE the first await, while the click's user gesture is still
    // live — see `openOneDriveDocument`.
    const tab = window.open("", "_blank");
    setBusy(true);
    try {
      const { objectUrl, name, downloaded } = await openOneDriveDocument({ url }, tab);
      if (downloaded) toast(`Downloaded "${name}" — allow popups to open documents in a tab.`);
      // Long enough for the tab to have loaded, short enough not to hold the
      // blob for the whole session.
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 120_000);
    } catch (e) {
      tab?.close();
      if (e instanceof OneDriveNotConnectedError) {
        setConnected(false);
        toast("Connect OneDrive first, then open the document.", "error");
      } else if (e instanceof OneDriveConsentRequiredError) {
        toast("Microsoft needs one more approval to read files. Taking you there…");
        await grantOneDriveFileAccess();
      } else if (e instanceof OneDriveFetchError) {
        toast(e.message, "error");
      } else {
        toast("Could not open this document.", "error");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    // `flex-wrap` and a shrinkable input: the row is a text field plus a
    // "Connect OneDrive" button, 360px of min-content that gets 231 on a phone.
    // Nothing here can be dropped, so the button drops under the field instead.
    <div className={`flex gap-2 items-center flex-wrap min-w-0 ${className}`}>
      <input
        type="text"
        // `min-w-0` on top of `flex-1`: a flex child defaults to
        // `min-width: auto`, so the field refused to go below the width of the
        // placeholder and pushed the button off instead of wrapping.
        className="flex-1 min-w-0 border border-gray-300 rounded-lg px-2 py-1 text-xs"
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      {pickerAvailable && (
        <button
          type="button"
          onClick={connected ? pick : connect}
          disabled={busy}
          title={connected
            ? "Choose a file from the shared OneDrive workspace"
            : "Sign in to OneDrive once, then pick files"}
          className="text-xs text-accent-500 hover:underline whitespace-nowrap disabled:opacity-40"
        >
          {busy ? "Opening…" : connected ? "Pick from OneDrive" : "Connect OneDrive"}
        </button>
      )}
      {/* Only with something to open, and only for folders' opposite — a folder
          link has no contents to render. Available whether the link was just
          picked or was saved months ago: /shares resolves a stored URL (D76). */}
      {pickerAvailable && connected && value.trim() !== "" && pickMode !== "folders" && (
        <button
          type="button"
          onClick={openDocument}
          disabled={busy}
          title="Open this document straight from OneDrive, without the OneDrive website"
          className="text-xs text-accent-500 hover:underline whitespace-nowrap disabled:opacity-40"
        >
          Open <Icon name="external" inline />
        </button>
      )}
    </div>
  );
}
