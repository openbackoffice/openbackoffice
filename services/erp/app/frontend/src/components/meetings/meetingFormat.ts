/** Small formatters for the meeting recorder (MEET-1). */

export function formatClock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function formatMinutes(seconds: number): string {
  const minutes = Math.max(0, Math.ceil(seconds / 60));
  return `${minutes} minute${minutes === 1 ? "" : "s"}`;
}

/** "1 h 12 min", "38 min", or "unknown". */
export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds) return "unknown length";
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  return h ? `${h} h ${m} min` : `${Math.max(1, m)} min`;
}

/** The highest count "How many people will speak?" offers (`MAX_SPEAKERS` on the server). */
export const MAX_SPEAKERS = 10;

/** How many people the names list holds, split like the server splits it
 *  (`meeting_pipeline.participant_names`: commas, semicolons, lines).
 *
 *  MEET-3: the operator lists everyone who speaks, himself included ("Luis, a colleague,
 *  the operator" were all three), so the count IS the number of names. Null when
 *  there are none or more than the choice offers: then Automatic stays. */
export function speakersFromNames(names: string): number | null {
  const count = names.split(/[,;\n]+/).filter((n) => n.trim()).length;
  return count >= 1 && count <= MAX_SPEAKERS ? count : null;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(0, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
