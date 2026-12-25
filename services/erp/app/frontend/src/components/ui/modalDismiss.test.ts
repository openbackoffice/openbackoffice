import { describe, it, expect } from "vitest";
import { shouldDismissOnBackdrop } from "./modalDismiss";

/* The bug this guards, in one sentence: a `click` event fires on the nearest
 * common ancestor of the mousedown and mouseup targets, so dragging a text
 * selection from inside a dialog and releasing past its edge delivered a click
 * to the BACKDROP — and every dialog in this app closed, discarding whatever
 * had been typed.
 *
 * Reported by the operator on 2026-08-17 while writing a newsletter ("ich ziehe den
 * Cursor über alles, es schliesst das Fenster"), and he noted it had happened
 * on other forms too. It was in the Modal primitive from 14-A onwards, which is
 * why the fix is a pure function with a test rather than a patched call site.
 *
 * `stopPropagation` on the dialog could never have helped: the event does not
 * travel through the dialog at all, it is dispatched on their common ancestor. */

describe("shouldDismissOnBackdrop", () => {
  it("closes on a real backdrop click", () => {
    expect(
      shouldDismissOnBackdrop({
        enabled: true,
        pressedBackdrop: true,
        releasedOnBackdrop: true,
      }),
    ).toBe(true);
  });

  it("does NOT close when the drag started inside the dialog", () => {
    // Selecting text and releasing outside. The regression itself.
    expect(
      shouldDismissOnBackdrop({
        enabled: true,
        pressedBackdrop: false,
        releasedOnBackdrop: true,
      }),
    ).toBe(false);
  });

  it("does NOT close when the drag ended inside the dialog", () => {
    // The mirror gesture: press on the backdrop, release over the dialog.
    expect(
      shouldDismissOnBackdrop({
        enabled: true,
        pressedBackdrop: true,
        releasedOnBackdrop: false,
      }),
    ).toBe(false);
  });

  it("never closes when the dialog opted out", () => {
    // The newsletter composer passes `dismissOnBackdrop={false}`: losing a
    // written body to a slightly-off click is not an acceptable outcome.
    expect(
      shouldDismissOnBackdrop({
        enabled: false,
        pressedBackdrop: true,
        releasedOnBackdrop: true,
      }),
    ).toBe(false);
  });
});
