import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Button, Modal, Select, Textarea, TOUCH_TARGET, cx } from "@/components/ui";
import { useAppliedTheme } from "@/lib/useAppearance";
// `Region` and the crop arithmetic live together, in the one file a test can reach.
import { cropFromDisplay, type DisplayRect, type Region } from "@/lib/screenshotCrop";

/**
 * Capture a screenshot, mark it up, post it into a channel (Session 23-X).
 *
 * the operator’s words: "eine systemübergreifende möglichkeit, einen screenshot
 * aufzunehmen, mit text zu versehen und in den # Bugs, Issues, Improvement
 * Proposals stream zu posten". Three capture paths rather than one, because no
 * single one covers where he actually works:
 *
 *   · PASTE      the OS tool does the capture (Win+Shift+S, then Ctrl+V here).
 *                Works in every browser, needs no permission, and is the only
 *                one that can capture a menu that closes when it loses focus.
 *   · CAPTURE    getDisplayMedia — a button here, the browser asks which screen
 *                or window. Desktop Chromium only, and it needs a secure
 *                context, which both localhost and the :9443 box are.
 *   · CHOOSE     a plain file. This is the phone path: neither of the two above
 *                exists on mobile Safari or Chrome, and the phone is where
 *                the operator found the last three layout bugs.
 *
 * THE MARKER COLOUR IS NOT THE TENANT ACCENT, deliberately. The accent follows
 * the active company (D54) and tenant A's is a mid blue — drawn onto a screenshot
 * of a blue-accented UI it would be invisible exactly where it is needed. A
 * fixed red with a dark halo reads on any pixel underneath, which is the only
 * requirement an annotation colour actually has.
 */

type Tool = "box" | "arrow" | "text";

interface Shape {
  tool: Tool;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  text?: string;
}

/** Where the text caret sits: `x`/`y` in IMAGE pixels for the shape, `dx`/`dy`
 *  in container pixels so the input can be drawn where the click landed. */
interface TextAnchor {
  x: number;
  y: number;
  dx: number;
  dy: number;
}

const MARKER = "#FF3B30";
const HALO = "rgba(0, 0, 0, 0.6)";

/** Channels whose name suggests this is where feedback goes. */
const FEEDBACK_HINT = /bug|issue|improvement|feedback/i;
const LAST_CHANNEL_KEY = "bf2.screenshot.channel";

/**
 * A pause the browser honours even when it is not painting.
 *
 * Every wait here used to be `requestAnimationFrame`, which is the obvious tool
 * for "let the browser paint before I do the next thing" — and it has a failure
 * mode that turns a delay into a hang: rAF does not fire at all while the page
 * is not being composited. Measured during 23-X in a hidden browser pane, the
 * pre-picker wait never resolved, so `capturing` stayed true, the dialog stayed
 * invisible, and no error was ever shown because the code after the await never
 * ran. A user reaches the same state by switching windows just after pressing
 * the button. A timer is throttled in a background tab, but it fires.
 */
const settle = (ms = 120) => new Promise<void>((r) => setTimeout(r, ms));

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("That file is not an image the browser can read"));
    img.src = src;
  });
}

/**
 * Type size for annotations, in image pixels.
 *
 * ── The argument is the SOURCE's width, not the crop's (FB6) ────────────────
 *
 * The first version scaled with the picture's own width, and the operator found the
 * flaw on his second test in 23-X: he cropped a small area and the label came
 * out "extrem klein, konnte es kaum lesen". His reasoning was right. A 240px
 * crop and a 1920px full-screen shot come off the SAME screen, so the interface
 * text inside them is the same size — scaling the annotation by the picture's
 * width shrinks it precisely when the picture is a close-up, which is the case
 * where somebody is pointing at detail.
 *
 * 23-X answered that with an absolute floor of 20px, and **that floor silently
 * depended on the crop coming from a TAB capture**, where one image pixel is
 * one CSS pixel. FB6 lets the source be a screen or a window, which arrives at
 * the display's physical resolution — so the same interface text is now 28–35
 * image pixels and a 20px label is SMALLER than the text it points at. the operator
 * reported it again the same evening, in the same words.
 *
 * Measured before the fix: crop 870x173 out of a 2560x1440 screen capture ->
 * label 20px against interface text at 28px, a ratio of 0.71.
 *
 * The fix is to stop asking the crop at all. The reference is the whole
 * captured surface, so an annotation has the same physical size it would have
 * had on the original screen, however tightly the picture is cropped — which is
 * the invariant 23-X was reaching for. The floor stays for genuinely small
 * sources (a phone screenshot pasted in).
 */
export function textSize(sourceWidth: number): number {
  return Math.max(20, Math.round(sourceWidth / 60));
}

const LINE_HEIGHT = 1.25;

/** Greedy wrap at `maxWidth`. `ctx.font` must already be set. */
function wrapLines(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const lines: string[] = [];
  // Honour typed newlines first, then wrap each of those.
  for (const paragraph of text.split("\n")) {
    let line = "";
    for (const word of paragraph.split(/\s+/).filter(Boolean)) {
      const candidate = line ? `${line} ${word}` : word;
      if (line && ctx.measureText(candidate).width > maxWidth) {
        lines.push(line);
        line = word;
      } else {
        line = candidate;
      }
    }
    lines.push(line);
  }
  return lines.length ? lines : [""];
}

/** Where a text shape sits on the image, once wrapped.
 *
 *  `sourceWidth` is the width of the CAPTURED SURFACE, not of this picture —
 *  see `textSize`. For a pasted image the two are the same thing. */
export function textBounds(
  ctx: CanvasRenderingContext2D,
  shape: Shape,
  sourceWidth: number,
): { x: number; y: number; w: number; h: number; size: number; lines: string[] } {
  const size = textSize(sourceWidth);
  ctx.font = `600 ${size}px Inter, system-ui, sans-serif`;
  const boxWidth = Math.max(size * 4, Math.abs(shape.x2 - shape.x1));
  const lines = wrapLines(ctx, shape.text ?? "", boxWidth);
  return {
    x: shape.x1,
    y: shape.y1,
    w: boxWidth,
    h: Math.max(size, lines.length * size * LINE_HEIGHT),
    size,
    lines,
  };
}

/**
 * The grab square for a text label, kept inside the picture.
 *
 * Clamped, and that is not cosmetic: a label near the bottom wraps to a box
 * taller than the space under it, so the natural corner lands off-canvas and
 * the handle becomes unreachable — the label can then never be narrowed again.
 * Found by measuring a resize that silently did nothing.
 */
export function handleRect(
  b: { x: number; y: number; w: number; h: number; size: number },
  canvasW: number,
  canvasH: number,
) {
  const s = Math.max(12, b.size * 0.7);
  return {
    x: Math.min(b.x + b.w, canvasW) - s,
    y: Math.min(b.y + b.h, canvasH) - s,
    w: s,
    h: s,
  };
}

/** Draw one shape at image resolution.
 *
 *  `sourceWidth` is the CAPTURED SURFACE's width — the same reference
 *  `textSize` uses, and for the same reason (FB6). A 3px line is a hairline on a
 *  4K capture and a slab on a 375px phone shot, so the stroke has to scale with
 *  the resolution; scaling it with the CROP instead made every close-up draw
 *  hairlines, exactly where the detail being marked is smallest. */
function drawShape(ctx: CanvasRenderingContext2D, shape: Shape, sourceWidth: number) {
  const scale = sourceWidth / 1000;
  const lw = Math.max(2, 3 * scale);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  if (shape.tool === "box") {
    const x = Math.min(shape.x1, shape.x2);
    const y = Math.min(shape.y1, shape.y2);
    const w = Math.abs(shape.x2 - shape.x1);
    const h = Math.abs(shape.y2 - shape.y1);
    // Halo first, marker on top: two strokes rather than one, so the rectangle
    // survives being drawn over a red error banner or a white card equally.
    ctx.strokeStyle = HALO;
    ctx.lineWidth = lw + 2 * scale;
    ctx.strokeRect(x, y, w, h);
    ctx.strokeStyle = MARKER;
    ctx.lineWidth = lw;
    ctx.strokeRect(x, y, w, h);
    return;
  }

  if (shape.tool === "arrow") {
    const head = Math.max(10, 14 * scale);
    const angle = Math.atan2(shape.y2 - shape.y1, shape.x2 - shape.x1);
    const path = () => {
      ctx.beginPath();
      ctx.moveTo(shape.x1, shape.y1);
      ctx.lineTo(shape.x2, shape.y2);
      ctx.moveTo(shape.x2, shape.y2);
      ctx.lineTo(
        shape.x2 - head * Math.cos(angle - Math.PI / 6),
        shape.y2 - head * Math.sin(angle - Math.PI / 6),
      );
      ctx.moveTo(shape.x2, shape.y2);
      ctx.lineTo(
        shape.x2 - head * Math.cos(angle + Math.PI / 6),
        shape.y2 - head * Math.sin(angle + Math.PI / 6),
      );
      ctx.stroke();
    };
    ctx.strokeStyle = HALO;
    ctx.lineWidth = lw + 2 * scale;
    path();
    ctx.strokeStyle = MARKER;
    ctx.lineWidth = lw;
    path();
    return;
  }

  if (shape.tool === "text" && shape.text) {
    // Wrapped into the box the user drew, so a long note stacks into lines
    // instead of running off the edge of the picture (the operator: "bei langem text
    // verschwindet der text ausserhalb des bildes"). The box width IS the wrap
    // width, which is what makes dragging its handle a formatting control.
    const { lines, size } = textBounds(ctx, shape, sourceWidth);
    ctx.textBaseline = "top";
    ctx.lineWidth = Math.max(3, size / 5);
    lines.forEach((line, i) => {
      const y = shape.y1 + i * size * LINE_HEIGHT;
      ctx.strokeStyle = HALO;
      ctx.strokeText(line, shape.x1, y);
      ctx.fillStyle = MARKER;
      ctx.fillText(line, shape.x1, y);
    });
  }
}

export default function ScreenshotComposer({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const location = useLocation();
  const theme = useAppliedTheme();
  const queryClient = useQueryClient();

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [image, setImage] = useState<HTMLImageElement | null>(null);
  const [shapes, setShapes] = useState<Shape[]>([]);

  const [tool, setTool] = useState<Tool>("box");
  const [drag, setDrag] = useState<Shape | null>(null);
  const dragRef = useRef<Shape | null>(null);
  const [textAt, setTextAt] = useState<TextAnchor | null>(null);
  const [textDraft, setTextDraft] = useState("");
  const textInputRef = useRef<HTMLInputElement | null>(null);

  // Region capture: the live stream, and the rectangle being dragged over the page.
  // Three states since FB6, and the middle one is the fix: "aim" is the live
  // stream with the page fully usable (23-X's reason for existing), "crop" is
  // the FROZEN frame the rectangle is drawn on. Cropping a still is what
  // removes every assumption about what the captured surface was.
  const [mode, setMode] = useState<"idle" | "aim" | "crop">("idle");
  //: The frozen frame, as an object URL, plus its natural size. Held in state
  //: rather than drawn to a canvas so the browser scales it for us with
  //: `object-fit: contain` — and `cropFromDisplay` reads that rendered rect,
  //: so the fit never has to be recomputed by hand.
  const [still, setStill] = useState<{ url: string; width: number; height: number } | null>(null);
  const stillRef = useRef<HTMLImageElement | null>(null);
  //: Width of the CAPTURED SURFACE the current picture was cut from — the
  //: reference every annotation measure scales against (see `textSize`). NULL
  //: for a pasted or chosen image, where the picture IS the source.
  const [sourceWidth, setSourceWidth] = useState<number | null>(null);

  /** The width every annotation measure scales against.
   *
   *  The captured surface when there was one, the picture itself otherwise. One
   *  derivation, read by the draw pass, the hit test and the text box, so those
   *  three can never disagree about how big a label is — which they would the
   *  moment one of them kept using `canvas.width` (FB6). */
  const annotationWidth = sourceWidth ?? image?.naturalWidth ?? 1000;

  const [sel, setSel] = useState<Region | null>(null);
  const selRef = useRef<Region | null>(null);
  const selStart = useRef<{ x: number; y: number } | null>(null);
  const [grabbing, setGrabbing] = useState(false);
  const streamRef = useRef<MediaStream | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  /** Moving or resizing an existing text label. A ref, for the same reason the
   *  drag is one: the pointermove that follows must not read a stale render. */
  const manip = useRef<{ index: number; kind: "move" | "resize"; dx: number; dy: number } | null>(null);
  /** True only while the canvas is being read out for upload, so the editing
   *  guides can be left out of the exported picture. */
  const [exporting, setExporting] = useState(false);
  const [caption, setCaption] = useState("");
  const [channelId, setChannelId] = useState<number | null>(null);
  const [capturing, setCapturing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const captionRef = useRef<HTMLTextAreaElement | null>(null);

  /** Why the Post button cannot act, in words, or null when it can.
   *
   *  A disabled button is a way of saying nothing — and "nothing" is precisely
   *  the report this feature got (FB6). Both conditions that disable it are
   *  states a person can leave, so both say how. */
  const postBlocker = !image
    ? "Capture, paste or choose a picture first."
    : channelId === null
      ? "There is no channel to post to yet. Create one under Streams."
      : null;

  // The route the reporter was standing on when they pressed the button. Read
  // once at mount: they cannot navigate while a modal is open, but taking it at
  // POST time would quietly become wrong the day that stops being true.
  const [origin] = useState(() => `${location.pathname}${location.search}`);

  const { data: channels = [] } = useQuery<Channel[]>({
    queryKey: ["channels"],
    queryFn: () => api.get("/channels").then((r) => r.data),
  });

  const writable = useMemo(
    () => channels.filter((c) => c.archived_at === null),
    [channels],
  );

  // Preselect, in this order: the channel used last (per browser), then one
  // whose NAME says it is for feedback, then whatever is first. Never a
  // hardcoded id — the channel is a row the operator created, not a fixture.
  useEffect(() => {
    if (channelId !== null || writable.length === 0) return;
    const remembered = Number(localStorage.getItem(LAST_CHANNEL_KEY));
    if (remembered && writable.some((c) => c.id === remembered)) {
      setChannelId(remembered);
      return;
    }
    setChannelId((writable.find((c) => FEEDBACK_HINT.test(c.name)) ?? writable[0]).id);
  }, [writable, channelId]);

  /* ------------------------------------------------------------- capture -- */

  /** Hand a picture to the editor.
   *
   *  `from` is the width of the surface it was captured from, and it is what
   *  every annotation measure scales against (see `textSize`). Omitted for a
   *  paste or a chosen file: there the picture IS the source, so the image's
   *  own width is the right reference and `null` says exactly that. */
  const accept = useCallback(async (blobOrFile: Blob, from?: number) => {
    setError(null);
    try {
      const url = URL.createObjectURL(blobOrFile);
      const img = await loadImage(url);
      URL.revokeObjectURL(url);
      setSourceWidth(from ?? null);
      setImage(img);
      setShapes([]);
    } catch (err: any) {
      setError(err?.message ?? "That image could not be read");
    }
  }, []);

  // Ctrl+V anywhere in the dialog. Bound to the window rather than to an input,
  // because there is nothing sensible to focus first and asking someone to
  // click a box before pasting is one instruction too many.
  useEffect(() => {
    function onPaste(e: ClipboardEvent) {
      const item = Array.from(e.clipboardData?.items ?? []).find((i) =>
        i.type.startsWith("image/"),
      );
      if (!item) return;
      const file = item.getAsFile();
      if (file) {
        e.preventDefault();
        void accept(file);
      }
    }
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [accept]);

  // Escape leaves BOTH region phases — aiming and cropping. Bound to the window
  // because the overlay is the only thing on screen and it is not a focusable
  // element. `cancelRegion` stops the stream and releases the still, so an
  // escape from either phase leaves nothing running.
  useEffect(() => {
    if (mode === "idle") return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") cancelRegion();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mode]);

  const supportsCapture =
    typeof navigator !== "undefined" && !!navigator.mediaDevices?.getDisplayMedia;

  /**
   * ── Why there is no `supportsRegion` any more (FB6) ────────────────────────
   *
   * There was, and it is what the operator hit: "jetzt fehlt der capture area
   * plötzlich. screen or window erlaubt ja nicht den tab abzucapturen, den man
   * gerade offen hat." FB5 gated the area button on `selfBrowserSurface`,
   * i.e. on the engine being able to promise a TAB capture, because the crop
   * arithmetic mapped viewport pixels into frame pixels and was therefore only
   * correct when the frame WAS the viewport. On any other surface it produced a
   * plausible picture of the wrong place — the worst way to fail — so hiding
   * the button was the honest response to the arithmetic that existed.
   *
   * FB6 removes the arithmetic instead of the button. The rectangle is now
   * drawn on the frozen frame itself (`cropStill`), so screen, window and tab
   * all crop exactly right and the button belongs wherever `getDisplayMedia`
   * does. the operator gets his area capture back on whatever the browser hands over,
   * and a colleague’s FB5 bug does not come back with it.
   */

  /** One whole frame of the live stream, as a PNG. */
  function grabFrame(video: HTMLVideoElement): Promise<Blob | null> {
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d")?.drawImage(video, 0, 0);
    return new Promise((r) => canvas.toBlob(r, "image/png"));
  }

  /** Cut a rectangle out of the FROZEN frame.
   *
   *  `rect` is the still's rendered rect — how large the browser is currently
   *  drawing it — and the only conversion is that against its natural size.
   *  The arithmetic lives in `lib/screenshotCrop` and is unit-tested there:
   *  `getDisplayMedia` needs a real gesture and a real picker, so this path is
   *  only ever exercised by hand, and a crop that is quietly offset or half
   *  size still produces a picture. */
  function cropStill(
    img: HTMLImageElement,
    region: Region,
    rect: DisplayRect,
  ): Promise<Blob | null> {
    const box = cropFromDisplay(region, rect, img.naturalWidth, img.naturalHeight);
    const canvas = document.createElement("canvas");
    canvas.width = box.sw;
    canvas.height = box.sh;
    canvas
      .getContext("2d")
      ?.drawImage(img, box.sx, box.sy, box.sw, box.sh, 0, 0, box.sw, box.sh);
    return new Promise((r) => canvas.toBlob(r, "image/png"));
  }

  async function openStream(currentTab: boolean): Promise<HTMLVideoElement> {
    // `selfBrowserSurface: "include"` is the whole reason this tab is offerable
    // at all. Chrome EXCLUDES the calling tab from the Tab list by default,
    // which is why "chrome-tab beinhaltet nur die ANDEREN tabs" (23-X) — the one
    // tab the operator wants to photograph was the one tab on offer nowhere.
    // `preferCurrentTab` then makes it the pre-selected choice.
    //
    // ⚠️ **FB5's feature detection could never be true, on any browser.** It
    // asked `getSupportedConstraints()` for `selfBrowserSurface` — but that
    // method lists MediaTrack constraints (width, deviceId, displaySurface, …),
    // and these two are members of getDisplayMedia's OPTIONS dictionary. They
    // are not in that list anywhere, so the check returned false always.
    //
    // Measured on 2026-08-06 in a Chromium build:
    //   isChromium true · 'displaySurface' in constraints  true
    //   'selfBrowserSurface' in constraints  FALSE · 'preferCurrentTab'  FALSE
    //
    // Two consequences, and the operator hit both within a day: the area button
    // disappeared for everyone including Chrome (FB6 block D removed that
    // gate), and the options stopped being sent — so Chrome went back to
    // hiding his own tab in the picker, which is exactly the 23-X complaint
    // coming back. "A check that is green or red for a reason other than the
    // one it claims" is the recurring finding of this whole session.
    //
    // `userAgentData.brands` is the detector that answers the actual question:
    // it exists only in the Chromium family, it is a standard API rather than a
    // UA string parse, and it is what the options depend on. And it is only
    // half the safety net — anything unexpected falls back to a plain call
    // below, because the options are a CONVENIENCE (pre-select this tab), never
    // a requirement: since FB6 the crop is correct on whatever surface the
    // browser hands over.
    const isChromium = !!(navigator as any).userAgentData?.brands?.length;
    const wantsSelfSurface = currentTab && isChromium;

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        ...(wantsSelfSurface ? { preferCurrentTab: true, selfBrowserSurface: "include" } : {}),
      } as MediaStreamConstraints);
    } catch (err: any) {
      // Retry plainly on ANY failure of the enriched call — widened from the
      // TypeError-only rule of 23-X. An engine that dislikes the pair for any
      // reason should cost the user a pre-selection, not the feature; and a
      // genuinely refused capture (dismissed picker, no device) fails the same
      // way the second time and is rethrown from there, so the two are still
      // told apart. Without the options there is nothing left to blame.
      if (!wantsSelfSurface) throw err;
      stream = await navigator.mediaDevices.getDisplayMedia({ video: true });
    }
    streamRef.current = stream;
    const video = document.createElement("video");
    video.srcObject = stream;
    video.muted = true;
    await video.play();
    await settle(80);   // one frame of video decoded before the first grab
    videoRef.current = video;
    return video;
  }

  function closeStream() {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    videoRef.current?.pause();
    videoRef.current = null;
  }

  useEffect(() => closeStream, []);

  /** Release the frozen frame's object URL — on replacement AND on unmount.
   *
   *  One place rather than at every call site: the still is dropped by
   *  cancelling, by finishing, by pressing Escape and by closing the dialog
   *  outright, and the last of those does not run `cancelRegion` at all. A
   *  cleanup keyed on the value covers every one of them, including the case
   *  where a second capture replaces the first. */
  useEffect(() => {
    if (!still) return;
    return () => URL.revokeObjectURL(still.url);
  }, [still]);

  function captureFailed(err: any) {
    // A cancelled picker is not an error worth shouting about.
    if (err?.name !== "NotAllowedError" && err?.name !== "AbortError") {
      setError("The screen could not be captured. Paste a screenshot instead.");
    }
  }

  /** Whole screen or window: one frame, no selection. */
  async function captureScreen() {
    setError(null);
    setCapturing(true);
    // Let the hidden dialog actually leave the screen before the picker opens.
    // Without this, choosing "this tab" captures the dialog that is asking for
    // the capture.
    await settle();
    try {
      const video = await openStream(false);
      const blob = await grabFrame(video);
      // The whole frame IS the source, so the two widths agree — passed
      // explicitly anyway, so the one place that decides the reference is
      // `accept` and not a default somewhere downstream.
      if (blob) await accept(blob, video.videoWidth);
    } catch (err) {
      captureFailed(err);
    } finally {
      closeStream();
      setCapturing(false);
    }
  }

  /**
   * Region mode (the operator, 2026-08-02, testing 23-X).
   *
   * "wenn ich einen bereich abfotografieren möchte, der etwas runterscrollen
   * erfordert, dann ist das screenshot-icon aus dem bereich verschwunden."
   * The header scrolls away — which he asked for himself in 23-C — so by the
   * time he has found the bug, the button that captures it is gone.
   *
   * The fix is to reverse the order. The stream is opened FIRST and stays live;
   * the dialog hides, he scrolls to the problem with the page fully usable, and
   * drags a rectangle around it. Because the stream is live video of the tab,
   * the frame taken at release shows where he ended up, not where he started.
   * So the button only has to be reachable at the moment he decides to report,
   * not at the moment the thing worth reporting is on screen.
   *
   * It also removes the crop step: what he draws is what gets posted.
   */
  async function startRegion() {
    setError(null);
    setCapturing(true);
    await settle();     // let the hidden dialog actually leave the screen
    try {
      await openStream(true);
      setMode("aim");
    } catch (err) {
      captureFailed(err);
      closeStream();
    } finally {
      setCapturing(false);
    }
  }

  /**
   * Freeze the live stream into a still, and switch to cropping it (FB6).
   *
   * The two phases exist for two different reasons and neither can be dropped:
   *
   * - AIMING has to happen on the LIVE stream, because that is 23-X's whole
   *   finding — the header scrolls away, so by the time the operator has found the
   *   bug the button that captures it is gone. Keeping the stream open lets him
   *   scroll with the page fully usable.
   * - CROPPING has to happen on a STILL, because a rectangle drawn on the
   *   viewport only maps onto the frame when the frame is the viewport. On the
   *   still there is nothing to map: what he sees is the image being cut.
   *
   * The dialog is invisible while the frame is taken, or the overlay and its
   * instructions end up inside the screenshot. 260ms rather than one paint on
   * purpose: the stream is a live encode and lags the compositor.
   */
  async function freeze() {
    const video = videoRef.current;
    if (!video) return cancelRegion();
    setGrabbing(true);
    await settle(260);
    try {
      const blob = await grabFrame(video);
      if (!blob) return cancelRegion();
      // The stream has done its job — stop it before the crop, so the screen
      // sharing indicator goes away while the user is still choosing.
      closeStream();
      setStill({
        url: URL.createObjectURL(blob),
        width: video.videoWidth,
        height: video.videoHeight,
      });
      setMode("crop");
    } catch (err) {
      captureFailed(err);
      cancelRegion();
    } finally {
      setGrabbing(false);
    }
  }

  function cancelRegion() {
    closeStream();
    setSel(null);
    selRef.current = null;
    selStart.current = null;
    // Releasing the object URL is the effect's job, not this function's — see
    // below. Doing it here as well would have left the one path this function
    // does NOT cover (closing the whole dialog mid-crop) still leaking.
    setStill(null);
    setMode("idle");
  }

  /** Cut the drawn rectangle out of the still and hand it to the editor. */
  async function finishRegion(region: Region) {
    const img = stillRef.current;
    if (!img) return cancelRegion();
    const rect = img.getBoundingClientRect();
    const display: DisplayRect = {
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height,
    };
    try {
      const blob = await cropStill(img, region, display);
      // The still's natural width, NOT the crop's: that is what keeps a label
      // the same size whether the operator boxes a whole widget or four words of it.
      if (blob) await accept(blob, img.naturalWidth);
    } catch (err) {
      captureFailed(err);
    } finally {
      cancelRegion();
    }
  }

  /* ------------------------------------------------------------ annotate -- */

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !image) return;
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(image, 0, 0);
    // `annotationWidth`, not `canvas.width` — the reference for every
    // annotation measure is the surface the picture was cut from (FB6). The
    // canvas's own width still decides where the image ENDS (clamping below).
    for (const shape of shapes) drawShape(ctx, shape, annotationWidth);
    if (drag) drawShape(ctx, drag, annotationWidth);

    // With the text tool active, show each label's box and its corner handle,
    // so "you can move and resize this" is visible rather than something to be
    // guessed at. Drawn only while editing, and never in the exported image:
    // `post()` re-renders through this same effect with the tool switched off?
    // No — it exports the canvas as it stands, so these guides MUST be gone by
    // then. They are, because the guide pass is keyed on the tool and the Post
    // button switches nothing; see the deliberate redraw in `post()`.
    if (tool === "text" && !exporting) {
      const s = textSize(annotationWidth);
      for (const shape of shapes) {
        if (shape.tool !== "text") continue;
        const b = textBounds(ctx, shape, annotationWidth);
        ctx.setLineDash([s / 3, s / 3]);
        ctx.lineWidth = Math.max(1, s / 12);
        ctx.strokeStyle = "rgba(255,255,255,0.65)";
        ctx.strokeRect(b.x, b.y, b.w, b.h);
        ctx.setLineDash([]);
        const h = handleRect(b, canvas.width, canvas.height);
        ctx.fillStyle = MARKER;
        ctx.fillRect(h.x, h.y, h.w, h.h);
        ctx.strokeStyle = "rgba(255,255,255,0.9)";
        ctx.lineWidth = Math.max(1, s / 14);
        ctx.strokeRect(h.x, h.y, h.w, h.h);
      }
    }
  }, [image, shapes, drag, tool, exporting, annotationWidth]);

  /** Display pixels to image pixels. The canvas is shown at whatever width the
   *  dialog allows, so these two spaces are never the same. */
  function toImageSpace(e: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = e.currentTarget;
    const rect = canvas.getBoundingClientRect();
    return {
      x: ((e.clientX - rect.left) / rect.width) * canvas.width,
      y: ((e.clientY - rect.top) / rect.height) * canvas.height,
    };
  }

  /* The in-progress shape lives in a REF as well as in state, and the ref is
     what `move` and `up` read.

     State alone is a stale closure: `onPointerDown` calls `setDrag`, and any
     `pointermove` that runs before React has re-rendered still sees the `drag`
     from the render it was created in, which is `null`. The move is then
     ignored and the release commits nothing. A real mouse never provokes it —
     the browser delivers each pointer event in its own task, with a render in
     between — but "correct because of how the event loop happens to be
     scheduled" is not a property worth relying on, and it made the interaction
     impossible to drive in a test. The ref is always current; the state is only
     there to trigger the redraw that shows the shape while it is being drawn. */
  function setDragBoth(next: Shape | null) {
    dragRef.current = next;
    setDrag(next);
  }

  /** Which text label is under this point, and whether the resize handle was
   *  hit. Topmost first, so a label drawn over another picks up the one you can
   *  actually see. */
  function hitText(x: number, y: number): { index: number; handle: boolean } | null {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return null;
    for (let i = shapes.length - 1; i >= 0; i--) {
      const shape = shapes[i];
      if (shape.tool !== "text") continue;
      // Same reference as the draw pass, or the hit region and the box a person
      // sees would be different rectangles.
      const b = textBounds(ctx, shape, annotationWidth);
      const h = handleRect(b, canvas.width, canvas.height);
      // The handle is tested FIRST and with a margin, because it is the smaller
      // target and it sits on the box's own edge — a strict test would give the
      // move most of the taps meant for it. A finger is not a pixel.
      const pad = h.w * 0.6;
      if (x >= h.x - pad && x <= h.x + h.w + pad && y >= h.y - pad && y <= h.y + h.h + pad) {
        return { index: i, handle: true };
      }
      if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) {
        return { index: i, handle: false };
      }
    }
    return null;
  }

  function onPointerDown(e: React.PointerEvent<HTMLCanvasElement>) {
    const { x, y } = toImageSpace(e);

    // Grab an existing label before considering a new one (the operator: "text muss
    // umplatzierbar sein, also wieder klick drauf und woanders hinziehen").
    if (tool === "text") {
      const hit = hitText(x, y);
      if (hit) {
        e.preventDefault();
        try {
          e.currentTarget.setPointerCapture(e.pointerId);
        } catch { /* the drag still tracks while the pointer stays over us */ }
        const shape = shapes[hit.index];
        manip.current = {
          index: hit.index,
          kind: hit.handle ? "resize" : "move",
          dx: x - shape.x1,
          dy: y - shape.y1,
        };
        return;
      }
    }

    if (tool === "text") {
      /* `preventDefault` is the whole fix for "text funzt nicht" (the operator,
         2026-08-02). The input is created here and carries `autoFocus`, so it
         mounts focused — and then the click completed, its default action moved
         focus to the body, `onBlur` fired, and `commitText` closed the empty
         input again. It appeared and vanished within one frame, which reads
         exactly like a dead tool. Box and arrow were unaffected because neither
         depends on focus, which is why only this one looked broken.
         Preventing the default on pointerdown suppresses the compatibility
         mouse event that moves focus, so the caret stays where it was put. */
      e.preventDefault();
      const rect = e.currentTarget.getBoundingClientRect();
      setTextAt({
        x, y,
        // Container-relative, so the input can be drawn AT the click instead of
        // pinned to the top edge. The first version put it in a corner, which
        // meant that even when it did survive, nothing appeared where the eye
        // was looking.
        dx: e.clientX - rect.left,
        dy: e.clientY - rect.top,
      });
      setTextDraft("");
      return;
    }
    // Capture so a drag that leaves the canvas still ends on this element.
    // It can throw when the pointer is already gone, which is not a reason to
    // lose the shape.
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      /* no capture, the drag still works while the pointer stays over us */
    }
    setDragBoth({ tool, x1: x, y1: y, x2: x, y2: y });
  }

  function onPointerMove(e: React.PointerEvent<HTMLCanvasElement>) {
    const grip = manip.current;
    if (grip) {
      const { x, y } = toImageSpace(e);
      setShapes((list) =>
        list.map((shape, i) => {
          if (i !== grip.index) return shape;
          if (grip.kind === "move") {
            const width = shape.x2 - shape.x1;
            return { ...shape, x1: x - grip.dx, y1: y - grip.dy, x2: x - grip.dx + width };
          }
          // Resize changes the WRAP WIDTH, which is the whole point of the
          // handle: narrower box, more lines.
          return { ...shape, x2: Math.max(shape.x1 + 40, x) };
        }),
      );
      return;
    }
    const current = dragRef.current;
    if (!current) return;
    const { x, y } = toImageSpace(e);
    setDragBoth({ ...current, x2: x, y2: y });
  }

  function onPointerUp() {
    if (manip.current) {
      manip.current = null;
      return;
    }
    const current = dragRef.current;
    if (!current) return;
    // A click that never moved is not a shape; it is a misfire, and committing
    // a zero-size rectangle leaves an invisible thing in the undo stack.
    const moved = Math.hypot(current.x2 - current.x1, current.y2 - current.y1) > 4;
    if (moved) setShapes((s) => [...s, current]);
    setDragBoth(null);
  }

  function commitText() {
    if (textAt && textDraft.trim()) {
      // TWO widths, and mixing them up is what this whole fix is about: the
      // type measure comes from the SOURCE, the edge to stay inside comes from
      // this PICTURE. A box wide enough to be worth wrapping in, but never
      // running off the right edge — a label placed near the margin should
      // stack, not vanish.
      const imageWidth = canvasRef.current?.width ?? 1000;
      const boxWidth = Math.max(
        textSize(annotationWidth) * 6,
        Math.min(imageWidth * 0.45, imageWidth - textAt.x - 8),
      );
      setShapes((s) => [
        ...s,
        {
          tool: "text",
          x1: textAt.x,
          y1: textAt.y,
          x2: textAt.x + boxWidth,
          y2: textAt.y,
          text: textDraft.trim(),
        },
      ]);
    }
    setTextAt(null);
    setTextDraft("");
  }

  /* ---------------------------------------------------------------- post -- */

  async function post() {
    const canvas = canvasRef.current;
    if (!canvas || channelId === null) return;
    if (!caption.trim()) {
      setError("Say what is wrong. A screenshot on its own is a puzzle.");
      // Three signals rather than one, because the single one was missable
      // (the operator: "button post passiert nichts"). The message is in the footer
      // now, a toast says it where nothing can scroll it away, and the cursor
      // lands in the field that is missing — the last one is the only signal
      // that also tells you what to DO.
      toast("Add a short description before posting.", "error");
      captionRef.current?.focus();
      captionRef.current?.scrollIntoView({ block: "nearest" });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      // Redraw without the editing guides before reading the canvas out. The
      // dashed boxes and resize handles are an authoring aid; posting them
      // would put scaffolding into the report.
      setExporting(true);
      await settle(60);
      const blob = await new Promise<Blob | null>((r) => canvas.toBlob(r, "image/png"));
      setExporting(false);
      if (!blob) throw new Error("The image could not be prepared");

      const scale = Math.round(
        Number(getComputedStyle(document.documentElement).getPropertyValue("--ui-scale") || 1) * 100,
      );
      const form = new FormData();
      form.append("file", new File([blob], "screenshot.png", { type: "image/png" }));
      form.append("body_md", caption.trim());
      form.append(
        "context",
        `${origin} · ${theme} · ${scale}% · ${window.innerWidth}×${window.innerHeight}`,
      );
      form.append("label", caption.trim().slice(0, 80));

      await api.post(`/channels/${channelId}/screenshot`, form);
      localStorage.setItem(LAST_CHANNEL_KEY, String(channelId));
      queryClient.invalidateQueries({ queryKey: ["channel-resources", channelId] });
      queryClient.invalidateQueries({ queryKey: ["channels"] });
      queryClient.invalidateQueries({ queryKey: ["channel-activity"] });
      toast(`Posted to ${writable.find((c) => c.id === channelId)?.name ?? "the channel"}.`);
      onClose();
    } catch (err: any) {
      setError(err?.response?.data?.detail ?? "The screenshot could not be posted.");
    } finally {
      setBusy(false);
    }
  }

  /* ---------------------------------------------------------------- view -- */

  const toolButton = (value: Tool, label: string, hint: string) => (
    <button
      key={value}
      type="button"
      onClick={() => setTool(value)}
      title={hint}
      aria-pressed={tool === value}
      className={cx(
        TOUCH_TARGET,
        "px-3 py-1.5 rounded-lg text-sm border transition-colors",
        tool === value
          ? "bg-accent-fill text-accent-fg border-transparent"
          : "border-border text-gray-600 hover:bg-gray-100",
      )}
    >
      {label}
    </button>
  );

  if (mode === "aim") {
    /* Phase one: the page stays fully visible and fully scrollable behind this
       (23-X's reason for the whole mode). Nothing is captured yet — the point
       is to LOOK at the page and find the thing worth reporting. */
    return (
      <div
        className={cx("fixed inset-0 z-50 !m-0", grabbing && "invisible")}
        role="dialog"
        aria-modal="true"
        aria-label="Find what you want to capture"
        // The overlay swallows pointer events so a click cannot reach the app
        // underneath, which means it also swallows the wheel. Forwarded by hand
        // to whichever container actually scrolls — in this app that is <main>,
        // not the window.
        onWheel={(e) => {
          const scroller = document.querySelector("main");
          if (scroller) scroller.scrollTop += e.deltaY;
          else window.scrollBy(0, e.deltaY);
        }}
      >
        <div className="absolute inset-x-0 top-4 flex justify-center px-4">
          <div className="bg-card border border-border rounded-lg px-3 py-2 shadow-overlay text-center space-y-2">
            <p className="text-sm text-gray-800">
              Scroll to what you want to show, then take the picture — you draw the box
              on it afterwards.
              <span className="text-gray-400"> Esc to cancel.</span>
            </p>
            <Button variant="primary" onClick={freeze} className={TOUCH_TARGET}>
              Take the picture
            </Button>
          </div>
        </div>
      </div>
    );
  }

  if (mode === "crop" && still) {
    /* Phase two: the frozen frame, and the rectangle is drawn ON IT.
       That is the FB6 fix in one line — there is no viewport in this
       calculation, so screen, window and tab all crop correctly. */
    return (
      <div
        className="fixed inset-0 z-50 bg-black !m-0 flex items-center justify-center cursor-crosshair select-none"
        role="dialog"
        aria-modal="true"
        aria-label="Drag a box around the area to keep"
        onPointerDown={(e) => {
          // Same guard as the annotation canvas, and for the same reason: this
          // throws when the pointer is not one the element owns, and an
          // exception here aborts the handler BEFORE the drag is recorded — so
          // the whole selection is lost to a call that is only an optimisation.
          try {
            e.currentTarget.setPointerCapture(e.pointerId);
          } catch {
            /* the drag still tracks while the pointer stays over the overlay */
          }
          selStart.current = { x: e.clientX, y: e.clientY };
          const next = { x: e.clientX, y: e.clientY, w: 0, h: 0 };
          selRef.current = next;
          setSel(next);
        }}
        onPointerMove={(e) => {
          const start = selStart.current;
          if (!start) return;
          const next = {
            x: Math.min(start.x, e.clientX),
            y: Math.min(start.y, e.clientY),
            w: Math.abs(e.clientX - start.x),
            h: Math.abs(e.clientY - start.y),
          };
          selRef.current = next;
          setSel(next);
        }}
        onPointerUp={() => {
          const region = selRef.current;
          selStart.current = null;
          // Too small to be a deliberate selection: treat it as a stray click
          // rather than posting an 8-pixel screenshot.
          if (!region || region.w < 16 || region.h < 16) {
            selRef.current = null;
            setSel(null);
            return;
          }
          // Screen coordinates go in; `finishRegion` converts them against the
          // still's own rendered rect, which is the only conversion there is.
          void finishRegion(region);
        }}
      >
        {/* `object-contain` so the whole frame is visible whatever its size —
            a 4K screen capture in a 1280 window included. The rendered rect is
            what `cropFromDisplay` scales against, so the fit never has to be
            recomputed here. `draggable={false}`: the browser's own image drag
            would otherwise start instead of a selection. */}
        <img
          ref={stillRef}
          src={still.url}
          alt=""
          draggable={false}
          className="max-w-full max-h-full object-contain pointer-events-none"
        />

        {/* Dimming only outside the selection, and only once there is one. Four
            panels rather than one box-shadow: a shadow that big is a repaint of
            the whole viewport on every pointermove. */}
        {sel && (
          <>
            <div className="absolute inset-x-0 top-0 bg-black/60" style={{ height: sel.y }} />
            <div className="absolute inset-x-0 bottom-0 bg-black/60" style={{ top: sel.y + sel.h }} />
            <div className="absolute bg-black/60" style={{ top: sel.y, height: sel.h, left: 0, width: sel.x }} />
            <div className="absolute bg-black/60" style={{ top: sel.y, height: sel.h, left: sel.x + sel.w, right: 0 }} />
            <div
              className="absolute border-2 border-accent-fill"
              style={{ left: sel.x, top: sel.y, width: sel.w, height: sel.h }}
            />
          </>
        )}

        {!sel && (
          <div className="absolute inset-x-0 top-4 flex justify-center pointer-events-none px-4">
            <p className="bg-card border border-border rounded-lg px-3 py-2 text-sm text-gray-800 shadow-overlay text-center">
              Drag a box around the part you want to keep.
              <span className="text-gray-400"> Esc to cancel.</span>
            </p>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className={capturing ? "invisible" : undefined}>
      <Modal
        title="Report something"
        onClose={onClose}
        wide
        footer={
          <>
            {/* The message lives HERE, beside the button that produced it.
                the operator: "button post passiert nichts". It did something — it set
                an error, and the error rendered at the BOTTOM of a scrollable
                body, below the picture, the description, the channel picker and
                a paragraph of context. On his screen that was under the fold,
                so a refused post looked like a dead button.

                The footer is the one strip that is always on screen no matter
                how far the body is scrolled, which makes it the only honest
                place for the answer to "why did nothing happen". */}
            <p
              role="alert"
              className={cx(
                "flex-1 text-sm min-w-0",
                error ? "text-red-600" : "text-gray-400",
              )}
            >
              {error ?? postBlocker ?? ""}
            </p>
            <Button onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            {/* Deliberately NOT disabled on a missing caption: a disabled button
                is another way of saying nothing. It refuses out loud instead,
                and puts the cursor where the missing thing goes. */}
            <Button
              variant="primary"
              onClick={post}
              disabled={busy || !image || channelId === null}
            >
              {busy ? "Posting…" : "Post"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          {!image ? (
            <div className="space-y-3">
              <p className="text-sm text-gray-500">
                Grab the screen, paste a screenshot you already took, or pick an image file.
              </p>
              <div className="flex flex-wrap gap-2">
                {/* Offered wherever capture works at all since FB6 — the crop
                    no longer assumes the frame is this tab's viewport, so
                    there is nothing left for an engine check to protect. */}
                {supportsCapture && (
                  <Button variant="primary" onClick={startRegion} className={TOUCH_TARGET}>
                    Capture an area…
                  </Button>
                )}
                {supportsCapture && (
                  <Button onClick={captureScreen} className={TOUCH_TARGET}>
                    Screen or window…
                  </Button>
                )}
                <label
                  className={cx(
                    TOUCH_TARGET,
                    "inline-flex items-center px-3 py-1.5 rounded-lg text-sm border border-border",
                    "text-gray-700 hover:bg-gray-100 cursor-pointer transition-colors",
                  )}
                >
                  Choose image…
                  {/* Hidden native input with our own label, the FilePicker
                      pattern from 14-C: the browser's own button carries the
                      operating system's language, which on this machine is
                      German in an English UI. */}
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="sr-only"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void accept(f);
                    }}
                  />
                </label>
              </div>
              <p className="text-xs text-gray-400">
                {supportsCapture && (
                  <>
                    <b className="font-medium text-gray-500">Capture an area</b> keeps this
                    page live: share it once, scroll to the problem, take the picture, then
                    drag a box on it.{" "}
                  </>
                )}
                Or press Ctrl+V to paste one from the clipboard.
                {!supportsCapture && " Direct capture needs a desktop browser."}
              </p>
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                {toolButton("box", "Box", "Drag a rectangle around the problem")}
                {toolButton("arrow", "Arrow", "Drag from anywhere to the problem")}
                {toolButton("text", "Text", "Click to write; drag a label to move it, drag its corner to change the line width")}
                <span className="flex-1" />
                <Button
                  size="sm"
                  onClick={() => setShapes((s) => s.slice(0, -1))}
                  disabled={shapes.length === 0}
                >
                  Undo
                </Button>
                <Button size="sm" onClick={() => { setImage(null); setShapes([]); }}>
                  Replace
                </Button>
              </div>

              <div className="relative bg-card-raised border border-border rounded-lg overflow-hidden">
                <canvas
                  ref={canvasRef}
                  onPointerDown={onPointerDown}
                  onPointerMove={onPointerMove}
                  onPointerUp={onPointerUp}
                  onPointerCancel={onPointerUp}
                  className="block w-full h-auto max-h-[45vh] object-contain touch-none cursor-crosshair"
                />
                {/* ⚠️ The hint below is `text-xs`, not an 11px one-off. The type
                    band starts at 12px (`docs/design-system.md`), and this was
                    the last hand-written pixel size in `frontend/src` — so
                    removing it turns the grep for arbitrary sizes into a gate
                    that means something, instead of one with a permanent
                    exception nobody remembers the reason for.

                    ⚠️ **And it is `text-white` on a near-opaque scrim, not a
                    `gray-*` token.** It read `text-gray-300 bg-black/55` and
                    measured 2.28:1 against a floor of 4.5 — the design system's
                    own warning, in the wild: 300 is a BORDER step, so
                    `text-gray-300` is nearly invisible as text. A theme-following
                    grey is the wrong tool here anyway, because this strip is
                    black in BOTH themes; the text has to be light either way.

                    ⚠️ **The opacity is load-bearing and the audit cannot see
                    why.** It composites against ancestor background COLOURS and
                    never samples the canvas, so it cannot know a bright
                    screenshot is sitting behind this strip — and a screenshot
                    of this app in light theme is an entirely ordinary thing to
                    paste here. At `black/55` that leaves 45% of white showing
                    through: the strip lands near rgb(115,115,115) and white on
                    it is ~3.6:1, a fail the audit would have reported as clean.
                    At `/75` it is ~rgb(64,64,64) and ~10.4:1. */}
                {tool === "text" && shapes.some((s) => s.tool === "text") && (
                  <p className="absolute bottom-1 left-2 right-2 text-xs text-white bg-black/75 rounded px-1.5 py-0.5 pointer-events-none">
                    Drag a label to move it, drag its corner square to make it narrower and wrap.
                  </p>
                )}
                {textAt && (
                  <input
                    ref={textInputRef}
                    autoFocus
                    value={textDraft}
                    onChange={(e) => setTextDraft(e.target.value)}
                    onBlur={commitText}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") commitText();
                      if (e.key === "Escape") { setTextAt(null); setTextDraft(""); }
                    }}
                    placeholder="Label, then Enter"
                    aria-label="Annotation text"
                    // Drawn at the click, clamped so a label placed near the
                    // right or bottom edge does not hang off the picture.
                    style={{
                      left: `min(${Math.round(textAt.dx)}px, calc(100% - 12rem))`,
                      top: `min(${Math.round(textAt.dy)}px, calc(100% - 2.5rem))`,
                    }}
                    className="absolute w-44 bg-card border border-accent-500 rounded px-2 py-1 text-sm text-gray-900 shadow-overlay"
                  />
                )}
              </div>

              <Textarea
                ref={captionRef}
                value={caption}
                onChange={(e) => {
                  setCaption(e.target.value);
                  // Clear the refusal as soon as its cause is being fixed —
                  // a complaint that outlives the problem trains people to
                  // ignore the next one.
                  if (error) setError(null);
                }}
                placeholder="What is wrong, or what would be better?"
                aria-label="Description"
                rows={3}
              />

              <label className="block">
                <span className="block text-sm font-medium text-gray-700 mb-1">Post to</span>
                <Select
                  value={channelId ?? ""}
                  onChange={(e) => setChannelId(Number(e.target.value))}
                >
                  {writable.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </Select>
              </label>

              <p className="text-xs text-gray-400">
                The screen you came from, the theme and the window size are added
                automatically: {origin} · {theme} · {window.innerWidth}×{window.innerHeight}
              </p>
            </>
          )}

        </div>
      </Modal>
    </div>
  );
}
