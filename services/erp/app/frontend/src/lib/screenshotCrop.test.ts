import { describe, expect, it } from "vitest";
import { cropFromDisplay, toDisplayPoint } from "./screenshotCrop";

/** The rectangle is drawn on the FROZEN FRAME since FB6, so every case here is
 *  "displayed size → natural size" and none of them mentions a viewport. That
 *  is the point: the old arithmetic mapped viewport pixels into frame pixels
 *  and was therefore only correct when the captured surface happened to BE the
 *  viewport — right for a tab, quietly wrong for a window or a screen. */

const shown = (width: number, height: number, left = 0, top = 0) => ({
  left,
  top,
  width,
  height,
});

describe("toDisplayPoint", () => {
  it("subtracts the image's own offset", () => {
    // `object-fit: contain` centres the frame in its box, so the image's left
    // edge is not the box's left edge — reading the pointer without this offset
    // is the classic "everything is shifted by the letterbox" bug.
    expect(toDisplayPoint(500, 300, shown(900, 500, 200, 100))).toEqual({ x: 300, y: 200 });
  });
});

describe("cropFromDisplay", () => {
  it("maps a selection straight through when shown at natural size", () => {
    expect(
      cropFromDisplay({ x: 100, y: 50, w: 300, h: 200 }, shown(1440, 900), 1440, 900),
    ).toEqual({ sx: 100, sy: 50, sw: 300, sh: 200 });
  });

  it("scales up when the image is shown SMALLER than it is", () => {
    // The everyday case, and the one the old code could not express: a
    // 2560x1440 screen capture fitted into a 1280-wide dialog.
    expect(
      cropFromDisplay({ x: 100, y: 50, w: 300, h: 200 }, shown(1280, 720), 2560, 1440),
    ).toEqual({ sx: 200, sy: 100, sw: 600, sh: 400 });
  });

  it("crops a SOURCE LARGER THAN THE VIEWPORT correctly", () => {
    // The case the FB5 gate existed to avoid rather than to solve: a whole-
    // screen capture of a 3840x2160 desktop, shown 960 wide. The old code would
    // have divided by the viewport width and landed somewhere plausible and
    // wrong; here the viewport is not part of the calculation at all.
    const box = cropFromDisplay({ x: 240, y: 135, w: 480, h: 270 }, shown(960, 540), 3840, 2160);
    expect(box).toEqual({ sx: 960, sy: 540, sw: 1920, sh: 1080 });
  });

  it("handles a non-uniform fit without smearing the crop", () => {
    // Width and height are scaled independently, so a frame shown at a slightly
    // different aspect ratio still crops the region the user outlined rather
    // than a stretched neighbourhood of it.
    expect(
      cropFromDisplay({ x: 50, y: 50, w: 100, h: 100 }, shown(500, 250), 1000, 1000),
    ).toEqual({ sx: 100, sy: 200, sw: 200, sh: 400 });
  });

  it("normalises a drag made up and to the left", () => {
    // Dragging from the bottom right corner is an ordinary way to select and
    // arrives here as a negative width and height.
    expect(
      cropFromDisplay({ x: 400, y: 300, w: -300, h: -200 }, shown(1440, 900), 1440, 900),
    ).toEqual({ sx: 100, sy: 100, sw: 300, sh: 200 });
  });

  it("clamps a selection that runs past the right edge", () => {
    const box = cropFromDisplay({ x: 1400, y: 10, w: 400, h: 100 }, shown(1440, 900), 1440, 900);
    expect(box.sx).toBe(1400);
    expect(box.sx + box.sw).toBe(1440);
  });

  it("clamps a selection that runs past the bottom edge", () => {
    const box = cropFromDisplay({ x: 0, y: 880, w: 100, h: 400 }, shown(1440, 900), 1440, 900);
    expect(box.sy + box.sh).toBe(900);
  });

  it("keeps a negative origin inside the image", () => {
    const box = cropFromDisplay({ x: -50, y: -20, w: 200, h: 100 }, shown(1440, 900), 1440, 900);
    expect(box.sx).toBe(0);
    expect(box.sy).toBe(0);
  });

  it("never returns a zero-sized source", () => {
    const box = cropFromDisplay({ x: 10, y: 10, w: 0, h: 0 }, shown(1440, 900), 1440, 900);
    expect(box.sw).toBeGreaterThan(0);
    expect(box.sh).toBeGreaterThan(0);
  });

  it("falls back to 1:1 rather than dividing by a zero-sized rect", () => {
    // A frame measured before layout: better a correct-looking crop of the top
    // left than an empty canvas or a NaN.
    const box = cropFromDisplay({ x: 10, y: 10, w: 50, h: 50 }, shown(0, 0), 1440, 900);
    expect(box).toEqual({ sx: 10, sy: 10, sw: 50, sh: 50 });
  });
});
