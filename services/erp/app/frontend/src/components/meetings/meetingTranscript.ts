/** The stored transcript, read back for the screen (MEET-2).
 *
 *  The backend writes one line per whisper segment, `[00:01:02] text`, and
 *  since MEET-2 `[00:01:02] Speaker 2: text` when the voices were told apart.
 *  The NUMBER is stored, never a name; names are applied here, so renaming
 *  is never lossy. A transcript made without separation is read without
 *  looking for labels: there, "Speaker 2:" would be words someone said.
 */

export type TranscriptItem =
  | { kind: "line"; start: number; speaker: number | null; text: string }
  | { kind: "resumed" };

const LINE = /^\[(\d{2}):(\d{2}):(\d{2})\]\s?(?:Speaker (\d+): )?(.*)$/;

export function parseTranscript(text: string, labelled: boolean): TranscriptItem[] {
  const items: TranscriptItem[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("[— recording resumed —]")) {
      items.push({ kind: "resumed" });
      continue;
    }
    const m = LINE.exec(line);
    if (!m) continue;
    const start = Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
    if (m[4] && labelled) {
      items.push({ kind: "line", start, speaker: Number(m[4]), text: m[5] });
    } else {
      items.push({ kind: "line", start, speaker: null, text: m[4] ? `Speaker ${m[4]}: ${m[5]}` : m[5] });
    }
  }
  return items;
}

export function speakerLabel(n: number, names: Record<string, string>): string {
  return names[String(n)] || `Speaker ${n}`;
}

/** First line each speaker said, to recognise them by while naming. */
export function firstWords(items: TranscriptItem[]): Map<number, { start: number; text: string }> {
  const out = new Map<number, { start: number; text: string }>();
  for (const it of items) {
    if (it.kind === "line" && it.speaker !== null && !out.has(it.speaker)) {
      out.set(it.speaker, { start: it.start, text: it.text });
    }
  }
  return out;
}

/** The categorical data set, in its fixed order (design system). A dot, never text. */
export const SPEAKER_COLOURS = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"];

export function speakerColour(n: number): string {
  return SPEAKER_COLOURS[(n - 1) % SPEAKER_COLOURS.length];
}

/** Which recorded part holds meeting time `t`, and where in it.
 *
 *  Transcript times run across all parts (the worker offsets each part by
 *  the length of those before it), the players hold one part each. A part
 *  whose length is unknown (no seekable copy yet: Infinity or NaN) ends the
 *  walk: everything from there on is sought in that part.
 */
export function partFor(t: number, durations: number[]): { part: number; offset: number } {
  let start = 0;
  for (let i = 0; i < durations.length; i++) {
    const d = durations[i];
    const known = Number.isFinite(d) && d > 0;
    if (!known || t < start + d || i === durations.length - 1) {
      return { part: i, offset: Math.max(0, t - start) };
    }
    start += d;
  }
  return { part: 0, offset: Math.max(0, t) };
}

// ── INTERVIEW-1: off the record ─────────────────────────────────────────────

export interface OffRecordSpan {
  start_seconds: number;
  end_seconds: number;
}

/** Where a line ends: where the next one starts, as the backend reads it
 *  (`meeting_pipeline.segments_from_transcript`). The last line gets a second. */
export function lineEnd(items: TranscriptItem[], index: number): number {
  const item = items[index];
  if (!item || item.kind !== "line") return 0;
  for (let i = index + 1; i < items.length; i++) {
    const next = items[i];
    if (next.kind === "line") return Math.max(next.start, item.start + 1);
  }
  return item.start + 1;
}

/** The same rule as `interview_quotes.segment_is_off_record`: a line that
 *  TOUCHES a range is off the record, not only one that starts inside it. */
export function lineIsOffRecord(items: TranscriptItem[], index: number, ranges: OffRecordSpan[]): boolean {
  const item = items[index];
  if (!item || item.kind !== "line") return false;
  const start = item.start;
  const end = Math.max(lineEnd(items, index), start + 1);
  return ranges.some((r) => start < r.end_seconds && end > r.start_seconds);
}

/** The range that covers lines `a` to `b` (either order), whole lines only. */
export function rangeFromLines(
  items: TranscriptItem[],
  a: number,
  b: number,
  durationSeconds: number | null,
): OffRecordSpan | null {
  const [from, to] = a <= b ? [a, b] : [b, a];
  const first = items[from];
  const last = items[to];
  if (!first || first.kind !== "line" || !last || last.kind !== "line") return null;
  let end = lineEnd(items, to);
  if (durationSeconds) end = Math.min(end, durationSeconds + 5);
  if (end <= first.start) end = first.start + 1;
  return { start_seconds: first.start, end_seconds: end };
}
