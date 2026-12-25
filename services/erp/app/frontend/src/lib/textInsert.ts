/** Inserting into the article text at the cursor (BLOG-STREAMLINE).
 *
 *  Kept free of React so the rules can be tested: a block marker always sits
 *  on a line of its own (the server's section splitter needs that), a link is
 *  inline, and an address without a scheme gets `https://` because the
 *  converter only recognises http(s) links. */

export interface Inserted {
  text: string;
  /** Where the cursor goes afterwards. */
  cursor: number;
}

/** Put `block` on its own line at `pos`, with a blank line around it. */
export function insertBlock(text: string, pos: number, block: string): Inserted {
  const at = Math.max(0, Math.min(pos, text.length));
  const before = text.slice(0, at).replace(/[ \t]+$/, "");
  const after = text.slice(at).replace(/^[ \t]+/, "");
  const lead = before === "" ? "" : before.endsWith("\n\n") ? "" : before.endsWith("\n") ? "\n" : "\n\n";
  const trail = after === "" ? "\n" : after.startsWith("\n\n") ? "" : after.startsWith("\n") ? "\n" : "\n\n";
  const head = before + lead + block + trail;
  return { text: head + after, cursor: head.length };
}

/** Put `inline` at the selection, replacing it. */
export function insertInline(text: string, start: number, end: number, inline: string): Inserted {
  const a = Math.max(0, Math.min(start, text.length));
  const b = Math.max(a, Math.min(end, text.length));
  const head = text.slice(0, a) + inline;
  return { text: head + text.slice(b), cursor: head.length };
}

/** `[label](https://…)`, or null when the address cannot be a web link. */
export function markdownLink(label: string, address: string): string | null {
  let url = address.trim();
  if (!url || /\s/.test(url)) return null;
  if (!/^https?:\/\//i.test(url)) {
    if (/^[a-z][a-z0-9+.-]*:/i.test(url)) return null; // mailto:, javascript: …
    url = `https://${url}`;
  }
  const text = label.trim().replace(/[[\]]/g, "") || url.replace(/^https?:\/\//i, "");
  return `[${text}](${url.replace(/\)/g, "%29")})`;
}

/** The 11-character video ID from anything YouTube hands out: watch?v=,
 *  youtu.be/, /shorts/, /embed/, /live/, or the bare ID. Null otherwise.
 *  (BLOG-STREAMLINE run-through: "was mir fehlt, ist ein video-embed".) */
export function youtubeId(input: string): string | null {
  const s = input.trim();
  if (/^[A-Za-z0-9_-]{11}$/.test(s)) return s;
  let url: URL;
  try {
    url = new URL(/^https?:\/\//i.test(s) ? s : `https://${s}`);
  } catch {
    return null;
  }
  const host = url.hostname.replace(/^(www\.|m\.|music\.)/, "");
  let id: string | null = null;
  if (host === "youtu.be") id = url.pathname.slice(1).split("/")[0];
  else if (host === "youtube.com" || host === "youtube-nocookie.com") {
    id = url.searchParams.get("v");
    const m = url.pathname.match(/^\/(?:shorts|embed|live|v)\/([^/?#]+)/);
    if (!id && m) id = m[1];
  }
  return id && /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null;
}

export function youtubeMarker(id: string): string {
  return `[youtube:${id}]`;
}

export function imageMarker(id: number): string {
  return `[image:${id}]`;
}

export function imagesMarker(ids: number[]): string {
  return `[images:${ids.join(",")}]`;
}

const PLACED = /\[image:\s*(\d+)\s*\]|\[images:\s*(\d+(?:\s*,\s*\d+)*)\s*\]/g;

/** Every picture id the text places itself, single or in a grid. */
export function placedPictureIds(text: string): Set<number> {
  const out = new Set<number>();
  for (const m of (text ?? "").matchAll(PLACED)) {
    if (m[1]) out.add(Number(m[1]));
    else if (m[2]) for (const part of m[2].split(",")) out.add(Number(part.trim()));
  }
  return out;
}
