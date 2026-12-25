/**
 * Turning a rectangle the user drew into a rectangle of image pixels
 * (Session 23-X, region capture — rewritten in FB6).
 *
 * Pulled out of `ScreenshotComposer` because it is the one part of that feature
 * a test can reach: `getDisplayMedia` needs a real user gesture and a real
 * picker, so the surrounding flow is only ever verified by hand. The arithmetic
 * is where a silent, plausible-looking error would live — a crop that is
 * consistently offset or half-size still produces a picture, just not the one
 * that was asked for.
 *
 * ── What FB6 changed, and why the old version could not be repaired ─────────
 *
 * The first version mapped a rectangle drawn on the VIEWPORT into frame pixels
 * by the width ratio alone. That is correct for a tab capture and quietly wrong
 * for a window or a screen: the frame then also contains browser chrome and
 * sits at some offset on the desktop, so the same arithmetic returns a
 * plausible picture of the wrong place. FB5 responded by hiding the button
 * wherever tab capture could not be guaranteed — which is how the operator lost the
 * feature entirely ("jetzt fehlt der capture area plötzlich").
 *
 * The repair is not a better ratio, it is removing the assumption: the
 * rectangle is drawn on the FROZEN FRAME itself, so there is no viewport in the
 * calculation at all. What the user sees while dragging is the very image being
 * cropped, and the only conversion left is "displayed size → natural size",
 * which is the same conversion the annotation canvas has always done.
 */

export interface Region {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface CropBox {
  sx: number;
  sy: number;
  sw: number;
  sh: number;
}

/** The size and position of the image AS DISPLAYED. */
export interface DisplayRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * Where a point on the screen falls in the displayed image's own coordinates.
 *
 * The frozen frame is rendered with `object-fit: contain`, so it is centred in
 * its box with bars on two sides; `DisplayRect` is the rect of the IMAGE, not
 * of the box, and the caller computes it once. Returned unclamped: a drag that
 * starts inside and wanders off the edge is normal, and `cropFromDisplay`
 * clamps the finished rectangle rather than the path taken to it.
 */
export function toDisplayPoint(
  clientX: number,
  clientY: number,
  rect: DisplayRect,
): { x: number; y: number } {
  return { x: clientX - rect.left, y: clientY - rect.top };
}

/**
 * The rectangle in IMAGE pixels, clamped to the image.
 *
 * `rect` is how large the image is on screen; `imageWidth`/`imageHeight` are its
 * natural size. Those two are the whole conversion — no viewport, no
 * `devicePixelRatio`, no assumption about what the captured surface was. A
 * screen capture at 2560x1440 shown 900px wide crops exactly as correctly as a
 * tab capture shown at its own size.
 *
 * Deriving the scale from the rendered rect rather than from
 * `devicePixelRatio` also survives page zoom, which is not incidental here:
 * the operator browses at 115%, and `devicePixelRatio` folds page zoom in on some
 * platforms and not others.
 */
export function cropFromDisplay(
  region: Region,
  rect: DisplayRect,
  imageWidth: number,
  imageHeight: number,
): CropBox {
  // Fall back to 1:1 rather than 0 or NaN: a zero scale collapses every crop to
  // an empty canvas, which fails as a blank image instead of as an error.
  const scaleX = rect.width > 0 ? imageWidth / rect.width : 1;
  const scaleY = rect.height > 0 ? imageHeight / rect.height : 1;

  // Normalise first: a drag up and to the left is a perfectly ordinary way to
  // select, and it arrives here as a negative width.
  const left = Math.min(region.x, region.x + region.w);
  const top = Math.min(region.y, region.y + region.h);
  const width = Math.abs(region.w);
  const height = Math.abs(region.h);

  const sx = clamp(Math.round(left * scaleX), 0, imageWidth);
  const sy = clamp(Math.round(top * scaleY), 0, imageHeight);
  return {
    sx,
    sy,
    // At least 1: a zero-width source is an InvalidStateError in some engines
    // and a blank canvas in others, and neither says what went wrong.
    sw: Math.max(1, Math.min(imageWidth - sx, Math.round(width * scaleX))),
    sh: Math.max(1, Math.min(imageHeight - sy, Math.round(height * scaleY))),
  };
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}
