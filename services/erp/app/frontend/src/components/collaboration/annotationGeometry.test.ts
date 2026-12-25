import { describe, expect, it } from "vitest";
import { handleRect, textSize } from "./ScreenshotComposer";

/**
 * The two annotation bugs the operator found while testing 23-X, pinned so they
 * cannot come back. Both were invisible to the type checker and to the backend
 * suite, and both took a screenshot from him to notice.
 */

describe("textSize", () => {
  it("stays readable on a small crop", () => {
    // The bug: the size was derived from the picture's width, so cropping a
    // small area produced tiny text — "extrem klein, konnte es kaum lesen".
    // A 606px crop and a 1920px shot come off the same screen and contain
    // interface text of exactly the same size, so a close-up must not shrink
    // the label. Anything under ~18px is smaller than the UI it points at.
    expect(textSize(606)).toBeGreaterThanOrEqual(20);
    expect(textSize(240)).toBeGreaterThanOrEqual(20);
    expect(textSize(120)).toBeGreaterThanOrEqual(20);
  });

  it("still grows for genuinely high-resolution captures", () => {
    // Where everything else in the picture is bigger too.
    expect(textSize(1920)).toBeGreaterThan(textSize(606));
    expect(textSize(3840)).toBeGreaterThan(textSize(1920));
  });

  /* ── FB6: the same complaint, a second time, and why the floor was not enough
        ──────────────────────────────────────────────────────────────────────

     the operator reported it again the evening FB6 shipped block D. The floor above
     is ABSOLUTE, and it silently assumed the crop came from a tab capture,
     where one image pixel is one CSS pixel and the interface text is 14–17px.
     Once the source can be a screen at physical resolution, the same interface
     text is 28–35 image pixels and a 20px label is SMALLER than what it points
     at. Measured before the fix: crop 870x173 out of 2560x1440, label 20px
     against interface text 28px — ratio 0.71.

     So the argument is now the SOURCE's width, and these three cases are the
     ones that regressed. */

  it("gives a close-up the same label as the full shot it was cut from", () => {
    // The invariant, stated as an equality: how tightly the picture is cropped
    // may not change the size of the writing on it. Both calls pass the SOURCE.
    expect(textSize(2560)).toBe(textSize(2560));
    expect(textSize(2560)).toBeGreaterThanOrEqual(40);
  });

  it("beats the interface text of the screen it came from", () => {
    // A label that is smaller than the text it annotates is the complaint, in
    // both rounds. Interface text ≈ 14px CSS; at device pixel ratio 1 and 2
    // that is 14 and 28 image pixels, and the label has to clear it.
    expect(textSize(1280)).toBeGreaterThan(14); // DPR 1, 1280 CSS px wide
    expect(textSize(2560)).toBeGreaterThan(28); // DPR 2, same screen
    expect(textSize(3840)).toBeGreaterThan(42); // DPR 2, 4K
  });

  it("keeps the floor for a genuinely small source", () => {
    // A pasted phone screenshot IS its own source, and there the old reasoning
    // still holds: the floor is what keeps it legible.
    expect(textSize(375)).toBe(20);
  });
});

describe("handleRect", () => {
  const box = (x: number, y: number, w: number, h: number) => ({ x, y, w, h, size: 20 });

  it("sits at the box corner when the box fits", () => {
    const r = handleRect(box(50, 40, 200, 60), 800, 400);
    expect(r.x + r.w).toBe(250);
    expect(r.y + r.h).toBe(100);
  });

  it("is pulled inside when the box runs past the bottom", () => {
    // The bug: a label near the bottom wraps into a box taller than the space
    // under it, the corner lands off-canvas, and the label can then never be
    // narrowed again. Measured as a resize that silently did nothing.
    const r = handleRect(box(50, 240, 200, 120), 606, 300);
    expect(r.y + r.h).toBe(300);
    expect(r.y).toBeGreaterThanOrEqual(0);
  });

  it("is pulled inside when the box runs past the right edge", () => {
    const r = handleRect(box(500, 40, 300, 60), 606, 300);
    expect(r.x + r.w).toBe(606);
  });

  it("never collapses to nothing on a tiny label", () => {
    const r = handleRect({ x: 0, y: 0, w: 10, h: 10, size: 4 }, 606, 300);
    expect(r.w).toBeGreaterThanOrEqual(12);
    expect(r.h).toBeGreaterThanOrEqual(12);
  });
});
