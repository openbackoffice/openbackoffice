/** What a sign-in at Microsoft put behind the `#` of the address, taken before
 *  the router can rewrite it.
 *
 *  Its own file because `onedrivePicker.ts` is loaded with the page that needs it
 *  since MOB-MAIL, which is after the router has run. `main.tsx` imports this
 *  first, so the snapshot is as early as it always was. */
export const authResponseHash = typeof window === "undefined" ? "" : window.location.hash;

/** This load IS the way back from Microsoft, so somebody has to take the answer. */
export const isAuthResponse = /[#&](code|error)=/.test(authResponseHash);
