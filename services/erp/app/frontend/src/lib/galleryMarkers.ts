/** Where each set of pictures currently sits in the article text (BLOG-3).
 *
 *  WHY THE CLIENT RESOLVES THIS AT ALL
 *  -----------------------------------
 *  the operator’s requirement from the run-through of 2026-08-28 is that he can SEE
 *  the mapping before it goes anywhere: *"Ich muss sehen, dass das funktioniert
 *  und dass je Thema die entsprechenden Bilder auch auftauchen."* Seeing it
 *  means seeing it while typing, and a request per keystroke is not that. So
 *  the server hands over the stable half — which pictures belong to which piece
 *  of material — and this module answers the half that changes: where the
 *  markers are right now.
 *
 *  ⚠️ **This is a preview and never a permission.** `POST
 *  /content/items/{id}/wordpress` re-derives all of it server-side and refuses
 *  on its own terms; the rules below are kept deliberately identical so the
 *  screen never offers a push the server will reject. If the two ever disagree,
 *  the server is right and this file is the bug.
 */
import type { ContentGallery } from "@/lib/types";

/** Mirrors `GALLERY_MARKER_RE` in `services/content_sections.py`, including its
 *  tolerance for `[gallery: 93]` with a space — a model produces that sooner or
 *  later, and treating it as a missing gallery would be a cosmetic difference
 *  reported as a data loss. */
const MARKER_SOURCE = String.raw`\[gallery:\s*(\d+)\s*\]`;

/** ⚠️ **A fresh regex per call, deliberately.** A module-level `/g` literal
 *  carries `lastIndex` between callers, and two functions sharing one is the
 *  classic way a search silently starts in the middle of the string. The cost
 *  of constructing it is nothing next to a gallery that intermittently reads as
 *  missing. */
const marker = () => new RegExp(MARKER_SOURCE, "g");

/** Every marker in the text, in order, INCLUDING repeats. */
export function markersIn(body: string): number[] {
  const found: number[] = [];
  for (const match of (body ?? "").matchAll(marker())) {
    found.push(Number(match[1]));
  }
  return found;
}

/** The text as a reader would see it, with the machinery taken out.
 *
 *  ⚠️ **The catalogue falls back to the first line of the body when an entry
 *  has no title**, and a pulled article whose oldest piece of material carried
 *  pictures but no caption starts with a marker. Without this the timeline
 *  would head that card `[gallery:93]`. Mirrors `strip_markers` in
 *  `services/content_sections.py`.
 */
export function stripMarkers(body: string): string {
  return (body ?? "").replace(marker(), "").replace(/\n{3,}/g, "\n\n").trim();
}

export interface GalleryPlacement {
  gallery: ContentGallery;
  /** Whether its marker is somewhere in the text. */
  placed: boolean;
  /** Whether its marker appears more than once — one set of pictures cannot be
   *  in two places, and the push refuses it. */
  repeated: boolean;
}

export interface MarkerState {
  placements: GalleryPlacement[];
  /** Galleries whose marker is nowhere in the text. Their pictures would reach
   *  WordPress attached to nothing, which is why the push refuses rather than
   *  guessing a position. */
  unplaced: ContentGallery[];
  /** Markers pointing at material that is not part of this article — a typo, or
   *  a marker that survived a copy-paste from another draft. */
  unknown: number[];
  repeated: number[];
  /** Whether a push would be accepted. Exactly the server's three conditions. */
  ready: boolean;
}

export function resolveMarkers(body: string, galleries: ContentGallery[]): MarkerState {
  const found = markersIn(body);
  const counts = new Map<number, number>();
  for (const id of found) counts.set(id, (counts.get(id) ?? 0) + 1);

  const known = new Set(galleries.map((g) => g.item_id));
  const placements = galleries.map((gallery) => ({
    gallery,
    placed: counts.has(gallery.item_id),
    repeated: (counts.get(gallery.item_id) ?? 0) > 1,
  }));

  const unknown = [...new Set(found.filter((id) => !known.has(id)))].sort((a, b) => a - b);
  const repeated = [...counts.entries()]
    .filter(([, n]) => n > 1)
    .map(([id]) => id)
    .sort((a, b) => a - b);
  const unplaced = placements.filter((p) => !p.placed).map((p) => p.gallery);

  return {
    placements,
    unplaced,
    unknown,
    repeated,
    ready: unplaced.length === 0 && unknown.length === 0 && repeated.length === 0,
  };
}

/** What the screen says about the state of the mapping.
 *
 *  ⚠️ **One sentence, and it has to be the true one** — the reason
 *  `lib/articleDrafts.ts` exists at all is that four composer sentences in
 *  three sessions described a system the composer no longer had, every one of
 *  them prose inside a component where no test could reach it.
 *
 *  Ordered by what blocks the push first, because a person fixes one thing at a
 *  time and the first sentence is the one they act on.
 */
export function markerSummary(state: MarkerState): string {
  if (state.unknown.length > 0) {
    return `The text points at material this article does not contain: ${state.unknown
      .map((id) => `[gallery:${id}]`)
      .join(", ")}.`;
  }
  if (state.repeated.length > 0) {
    return `The same gallery is in the text more than once: ${state.repeated
      .map((id) => `[gallery:${id}]`)
      .join(", ")}. Each set of pictures belongs in one place.`;
  }
  if (state.unplaced.length > 0) {
    const count = state.unplaced.length;
    return `${count} ${count === 1 ? "gallery has" : "galleries have"} no place in the text yet, so ${
      count === 1 ? "its pictures" : "their pictures"
    } close the article as a gallery.`;
  }
  if (state.placements.length === 0) {
    return "No material was pulled into this article, so it goes across as one section.";
  }
  const total = state.placements.reduce((sum, p) => sum + p.gallery.assets.length, 0);
  return `${state.placements.length} ${
    state.placements.length === 1 ? "gallery" : "galleries"
  }, ${total} ${total === 1 ? "picture" : "pictures"}, each with its own part of the text.`;
}

/** Put a missing marker back, at the end.
 *
 *  ⚠️ **At the end and nowhere cleverer, on purpose.** The obvious improvement
 *  is to guess where the pictures belong from the text, and a guess that is
 *  wrong puts the wrong photos under a paragraph on a public site — the exact
 *  outcome this whole feature exists to prevent. The end is visibly a parking
 *  spot: it is obvious that it has to be moved, which is the honest signal.
 */
export function appendMarker(body: string, marker: string): string {
  const trimmed = (body ?? "").replace(/\s+$/, "");
  return trimmed ? `${trimmed}\n\n${marker}` : marker;
}
