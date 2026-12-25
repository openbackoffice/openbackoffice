import { PublicClientApplication, type AccountInfo } from "@azure/msal-browser";

// OneDrive File Picker v8, consumer (personal) OneDrive — Session 4e point 6.
//
// the operator’s requirement (2026-07-18): document links must come from a "choose a
// document" picker into the SHARED OneDrive workspace, never from a local file.
// The picker browses the OneDrive the user signs into and hands back the item's
// web URL, stored in the same document_url / external_ref fields a pasted link
// would go into.
//
// Protocol verified against the official consumer sample
// (OneDrive/samples → file-picking/javascript-basic-consumer):
//   - popup does a form-POST to https://onedrive.live.com/picker?filePicker=<json>
//     carrying the access token
//   - the picker page opens a MessageChannel ("initialize" → port → "activate")
//   - it then issues commands: "authenticate" (answer with a fresh token) and
//     "pick" (the chosen items; answer "success" and close)
//
// ── Flow discipline (why sign-in and pick are two separate calls) ────────────
//   - connectOneDrive()  → one-time sign-in via FULL-PAGE REDIRECT to Microsoft
//     and back. No popup at all: the popup variant failed three ways in a row
//     (popup_window_error from a gesture consumed by awaits; the app booting
//     inside the popup and a second MSAL stealing the auth code; and finally
//     timed_out on the opener/popup hash handshake). The redirect flow lets MSAL
//     process the response in THIS window on return — nothing to hand over.
//   - pickOneDriveFile() → assumes a cached account, opens ONLY the picker window
//     (synchronously, first line — a popup opens unblocked only while the click's
//     user gesture is live) and fetches the token silently. Never a sign-in here.

const CLIENT_ID = import.meta.env.VITE_MS_CLIENT_ID as string | undefined;
const PICKER_BASE_URL = "https://onedrive.live.com/picker";
const AUTH_SCOPES = ["OneDrive.ReadOnly"];

/** Without a client id the button hides and the fields stay paste-only. */
export function isOneDrivePickerConfigured(): boolean {
  return Boolean(CLIENT_ID);
}

/** Thrown by pickOneDriveFile when no cached account exists yet — the caller must
 *  run connectOneDrive() first (on its own click). */
export class OneDriveNotConnectedError extends Error {
  constructor() {
    super("Not connected to OneDrive");
    this.name = "OneDriveNotConnectedError";
  }
}

// Created and initialized eagerly at module load, so by the time the user clicks
// there is no initialize() await standing between the gesture and window.open.
let pca: PublicClientApplication | null = null;
let pcaReady: Promise<void> | null = null;

// The `inAuthPopup` guard that used to sit here was removed on 2026-08-02, for
// the reasons written out at length in main.tsx: sign-in is a full-page redirect
// and we open no auth popup, while `window.opener` is merely evidence that this
// tab was reached from a link. Together those made a normal app window skip MSAL
// initialisation entirely — so the auth response landed, nothing consumed it,
// and the OneDrive connection could never complete on staging.
//
// Initialising unconditionally is safe BECAUSE of the hash snapshot below: it is
// taken synchronously at module evaluation, so the response cannot be raced away
// by the router. That was the actual defect the guard was papering over.
if (CLIENT_ID) {
  // An interaction that was abandoned mid-flow leaves MSAL's "interaction.status"
  // marker behind. Because the cache is in localStorage (so a sign-in survives
  // reloads), that marker ALSO survives reloads — and then every later attempt
  // throws interaction_in_progress, even after refreshing. On a fresh page load no
  // interaction can legitimately be in progress, so purge any such marker up front.
  for (let i = localStorage.length - 1; i >= 0; i--) {
    const key = localStorage.key(i);
    if (key && key.includes("interaction.status")) localStorage.removeItem(key);
  }

  // Capture the URL hash NOW, synchronously at module evaluation — before React
  // mounts and before any router code can rewrite the URL. handleRedirectPromise
  // gets this snapshot explicitly, so a route change cannot race the auth response
  // away (that race is what broke the popup variant).
  const redirectResponseHash = window.location.hash;

  pca = new PublicClientApplication({
    auth: {
      clientId: CLIENT_ID,
      authority: "https://login.microsoftonline.com/consumers",
      redirectUri: window.location.origin,
    },
    cache: { cacheLocation: "localStorage" }, // survive reloads → sign in once
  });
  pcaReady = pca
    .initialize()
    // Sign-in uses a full-page REDIRECT, not a popup: the popup flow's opener/popup
    // handshake kept timing out with the SPA in the mix (timed_out), after two other
    // popup failure modes before it. The redirect flow has no second window at all —
    // MSAL processes the response right here when Microsoft sends the page back.
    .then(() =>
      pca!.handleRedirectPromise(redirectResponseHash ? { hash: redirectResponseHash } : undefined)
    )
    .catch((e) => {
      // E.g. the user cancelled at Microsoft. Must not poison pcaReady forever —
      // log it and carry on signed-out; the Connect button simply stays available.
      console.warn("OneDrive sign-in was not completed:", e);
      return null;
    })
    .then((result) => {
      if (result?.account) {
        pca!.setActiveAccount(result.account);
      } else {
        // Adopt any account already cached from a previous session.
        const existing = pca!.getAllAccounts();
        if (existing.length && !pca!.getActiveAccount()) {
          pca!.setActiveAccount(existing[0]);
        }
      }
    });
}

/** True once a Microsoft account is cached — the "Pick" button can be shown
 *  instead of "Connect". Resolves after MSAL initialize completes. */
export async function isOneDriveConnected(): Promise<boolean> {
  if (!pca) return false;
  await pcaReady;
  return pca.getActiveAccount() !== null;
}

/** One-time sign-in via FULL-PAGE REDIRECT: the browser leaves for Microsoft's login
 *  and comes straight back; module init above picks the response up and caches the
 *  account. redirectStartPage brings the user back to the page they clicked on. No
 *  popup is involved — after three popup-handshake failure modes (popup_window_error,
 *  code stolen by a second MSAL, timed_out) the redirect flow is the robust choice. */
export async function connectOneDrive(): Promise<void> {
  if (!pca) throw new Error("OneDrive picker is not configured (VITE_MS_CLIENT_ID missing)");
  await pcaReady;
  try {
    await pca.loginRedirect({
      scopes: AUTH_SCOPES,
      redirectStartPage: window.location.href,
    });
  } catch (e) {
    const code = (e as { errorCode?: string })?.errorCode;
    // A stale interaction lock (should be purged at load, but belt and braces).
    if (code === "interaction_in_progress") {
      throw new Error("A OneDrive sign-in is still finishing — reload the page and try again.");
    }
    throw e;
  }
}

async function getSilentToken(account: AccountInfo): Promise<string> {
  const resp = await pca!.acquireTokenSilent({ scopes: AUTH_SCOPES, account });
  return resp.accessToken;
}

/** Graph needs its OWN access token: AUTH_SCOPES above addresses the picker's
 *  resource, and one token cannot span two resources.
 *
 *  Reading a file therefore needs a consent the PICKER never asked for. Listing
 *  Files.Read.All under the app registration's API permissions only says the app
 *  MAY request it — with a personal Microsoft account the user still consents
 *  per scope, at sign-in. Someone who connected OneDrive before this existed has
 *  an account that covers the picker and nothing else, so the silent call fails
 *  and the fix is one extra approval, not a bug report. (Session 15 shipped
 *  without this and the first real scan failed exactly here.) */
export const GRAPH_SCOPES = ["https://graph.microsoft.com/Files.Read.All"];

/** Thrown when a token for reading file contents cannot be had quietly — no
 *  consent yet, an expired session, or a silent request the browser would not
 *  let through. The caller offers grantOneDriveFileAccess() instead of showing
 *  an error, because that one button fixes all of those. */
export class OneDriveConsentRequiredError extends Error {
  /** MSAL's own code, kept so the box can say what actually happened. */
  readonly errorCode?: string;
  constructor(errorCode?: string) {
    super("OneDrive has not been allowed to read file contents yet");
    this.name = "OneDriveConsentRequiredError";
    this.errorCode = errorCode;
  }
}

export async function acquireGraphToken(): Promise<string> {
  if (!pca) throw new Error("OneDrive is not configured (VITE_MS_CLIENT_ID missing)");
  await pcaReady;
  const account = pca.getActiveAccount();
  if (!account) throw new OneDriveNotConnectedError();
  try {
    const resp = await pca.acquireTokenSilent({ scopes: GRAPH_SCOPES, account });
    return resp.accessToken;
  } catch (e) {
    // ANY silent failure becomes "ask the user once", deliberately without a
    // list of error codes to match against.
    //
    // The first attempt did keep such a list, and the very first real scan hit
    // a code that was not on it: `timed_out`. Asking for a token for a SECOND
    // resource makes MSAL try a hidden iframe against the authority, and that
    // iframe stalls whenever third-party cookies are blocked — which is the
    // default in current browsers and has nothing to do with consent. The list
    // could be extended, but the next unlisted code would fail the same way,
    // and there is only ever one remedy available to the user anyway: the
    // interactive redirect. So offer it for every silent failure. The code is
    // carried along so the box can still name what happened.
    throw new OneDriveConsentRequiredError((e as { errorCode?: string })?.errorCode);
  }
}

/** Approval for reading file CONTENTS, via the same full-page redirect as
 *  sign-in. Comes back to the page it was called from.
 *
 *  A popup would leave the page standing and was the obvious answer to the operator’s
 *  complaint that the redirect throws away the file he just picked. It is not
 *  taken, for two reasons that outweigh it: popup sign-in lost four times in 4e
 *  in this exact app (see the header), and avoiding the failure mode where the
 *  SPA boots inside the popup needs `redirectUri` to point at a blank page —
 *  which Azure then requires registered, per origin, by hand, forever.
 *
 *  The complaint is answered where it actually hurts instead: the caller asks
 *  for this token when the scan card MOUNTS, so the approval happens on an
 *  empty form, and it remembers the picked document across the trip. */
export async function grantOneDriveFileAccess(): Promise<void> {
  if (!pca) throw new Error("OneDrive is not configured (VITE_MS_CLIENT_ID missing)");
  await pcaReady;
  await pca.acquireTokenRedirect({
    scopes: GRAPH_SCOPES,
    redirectStartPage: window.location.href,
  });
}

export interface PickedFile {
  url: string;
  name: string;
  /** Drive + item id of the picked file, when the picker reported them. Only the
   *  URL is ever STORED (external_ref stays a plain link); these are kept in page
   *  state so an immediately following Graph download addresses the item exactly
   *  instead of going the long way round via the /shares lookup. */
  driveId?: string;
  itemId?: string;
}

/** What the picker window offers for selection. "files" is the original
 *  document-link behaviour; "all" adds folders (rentals link whole OneDrive
 *  folders per property — finetuning round 2026-07-21). */
export type PickMode = "files" | "folders" | "all";

/** Open the picker and resolve with the chosen item's link, or null if the user
 *  cancelled. Throws OneDriveNotConnectedError if not signed in yet. */
export async function pickOneDriveFile(
  opts: { mode?: PickMode } = {},
): Promise<PickedFile | null> {
  if (!pca) {
    throw new Error("OneDrive picker is not configured (VITE_MS_CLIENT_ID missing)");
  }
  // pcaReady has almost certainly resolved by now (eager init at load). Guard it
  // without opening the window yet, so a not-connected state fails cleanly.
  await pcaReady;
  const account = pca.getActiveAccount();
  if (!account) throw new OneDriveNotConnectedError();

  // Open the picker window synchronously — this is the popup that must ride the
  // click gesture. The token is fetched silently afterwards (no popup), then
  // POSTed into the already-open window.
  const opened = window.open("", "OneDrivePicker", "width=900,height=650");
  if (!opened) {
    throw new Error("Popup blocked — allow popups for this site to pick from OneDrive");
  }
  const win: Window = opened;

  try {
    const token = await getSilentToken(account);

    const params = {
      sdk: "8.0",
      entry: { oneDrive: { files: {} } },
      authentication: {},
      messaging: { origin: window.location.origin, channelId: "bf2-onedrive-picker" },
      typesAndSources: { mode: opts.mode ?? "files", pivots: { oneDrive: true, recent: true } },
    };
    const url = `${PICKER_BASE_URL}?${new URLSearchParams({ filePicker: JSON.stringify(params) })}`;

    // Token travels as a form field, not in the URL (the sample's contract — keeps
    // it out of history/logs).
    const form = win.document.createElement("form");
    form.setAttribute("action", url);
    form.setAttribute("method", "POST");
    const input = win.document.createElement("input");
    input.setAttribute("type", "hidden");
    input.setAttribute("name", "access_token");
    input.setAttribute("value", token);
    form.appendChild(input);
    win.document.body.append(form);
    form.submit();

    return await new Promise<PickedFile | null>((resolve, reject) => {
      let port: MessagePort | null = null;

      // No reliable "user hit the X" signal from the picker — poll so a closed
      // window resolves as cancel instead of hanging forever.
      const closePoll = window.setInterval(() => {
        if (win.closed) {
          cleanup();
          resolve(null);
        }
      }, 500);

      function cleanup() {
        window.clearInterval(closePoll);
        window.removeEventListener("message", onWindowMessage);
        port?.close();
        if (!win.closed) win.close();
      }

      function onWindowMessage(event: MessageEvent) {
        if (event.source !== win) return;
        const message = event.data;
        if (message?.type === "initialize" && message.channelId === params.messaging.channelId) {
          port = event.ports[0];
          port.addEventListener("message", onPortMessage);
          port.start();
          port.postMessage({ type: "activate" });
        }
      }

      async function onPortMessage(message: MessageEvent) {
        const payload = message.data;
        if (payload.type !== "command") return;
        port!.postMessage({ type: "acknowledge", id: payload.id });
        const command = payload.data;

        switch (command.command) {
          case "authenticate": {
            try {
              const fresh = await getSilentToken(account!);
              port!.postMessage({
                type: "result",
                id: payload.id,
                data: { result: "token", token: fresh },
              });
            } catch (e) {
              cleanup();
              reject(e instanceof Error ? e : new Error("OneDrive authentication failed"));
            }
            break;
          }
          case "pick": {
            const item = command.items?.[0];
            port!.postMessage({ type: "result", id: payload.id, data: { result: "success" } });
            cleanup();
            if (item?.webUrl) {
              resolve({
                url: item.webUrl,
                name: item.name ?? "",
                driveId: item.parentReference?.driveId,
                itemId: item.id,
              });
            } else {
              reject(new Error("The picked item did not include a link"));
            }
            break;
          }
          case "close": {
            cleanup();
            resolve(null);
            break;
          }
          default:
            port!.postMessage({
              type: "result",
              id: payload.id,
              data: {
                result: "error",
                error: { code: "unsupportedCommand", message: command.command },
                isExpected: true,
              },
            });
        }
      }

      window.addEventListener("message", onWindowMessage);
    });
  } catch (e) {
    if (!win.closed) win.close();
    throw e;
  }
}
