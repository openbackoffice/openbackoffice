/* Reading a stored instant, in the time this business keeps.
 *
 * the operator’s extra round (2026-07-29): "zeitstempel auf den receipts: es sind zwei
 * stunden zurück (utc?)". Yes, and two separate mistakes stacked into one
 * symptom:
 *
 *   1. the API serialises naive UTC WITHOUT a zone suffix
 *      ("2026-07-28T12:05:00"), and `new Date(...)` reads a string without a
 *      zone as LOCAL time — so 12:05 UTC arrived as 12:05 on the clock;
 *   2. nothing then converted it to South African time anyway.
 *
 * `parseApi` fixes the first by stamping the missing Z, and the formatters fix
 * the second by pinning the output to the business time zone. The choice of a
 * FIXED zone over the viewer's is deliberate (scope-sync 2026-07-29): a till
 * receipt states when it was printed at the till, and it has to keep saying
 * that when it is read from Switzerland.
 *
 * Since NI-2 b2 WHICH zone and which number format are the installation's
 * (lib/regional.ts, the bot: Africa/Johannesburg and en-ZA). Both are read on
 * every call rather than captured in a constant, because a module constant is
 * evaluated at import time, before main.tsx has loaded them.
 */

import { appLocale, businessTimeZone } from "@/lib/regional";

export { businessTimeZone };

/** Parse an API timestamp, treating a missing zone as UTC (which it is). */
export function parseApi(iso: string): Date {
  // Already carries a zone (…Z, …+02:00) — or is not a plain datetime at all.
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso);
  return new Date(hasZone ? iso : `${iso}Z`);
}

const DATE_TIME: Intl.DateTimeFormatOptions = {
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
};

/** "28 Jul 2026, 14:05" — business time. */
export function formatDateTime(
  iso: string,
  options: Intl.DateTimeFormatOptions = DATE_TIME,
): string {
  return parseApi(iso).toLocaleString(appLocale(), {
    ...options,
    timeZone: businessTimeZone(),
  });
}

/** "29 Dec 2026": how this app writes a day, everywhere (2026-12-30).
 *
 *  There were four spellings on screen: "14. Okt. 2026" from the browser's own
 *  language, "01 Aug 2026", "2026/12/29" from a bare `toLocaleDateString` in
 *  en-ZA, and "1982-03-21" straight from the API. The month is a word because
 *  03/04 is two different days to the three people using this.
 *
 *  Takes both things the API sends: a date ("2026-12-29"), which has no zone to
 *  get wrong, and an instant, which is shown on the day it fell on here. */
export function formatDate(iso: string | null | undefined, missing = "–"): string {
  return iso ? asDay(iso, { day: "2-digit", month: "short", year: "numeric" }) : missing;
}

/** "29 Dec" this year, "29 Dec 2025" for any other: for a list, where the year
 *  repeats itself on every line. */
export function formatDayShort(iso: string | null | undefined, missing = "–"): string {
  if (!iso) return missing;
  const thisYear = businessDay(new Date().toISOString()).slice(0, 4);
  const itsYear = isDay(iso) ? iso.slice(0, 4) : businessDay(iso).slice(0, 4);
  return itsYear === thisYear ? asDay(iso, { day: "2-digit", month: "short" }) : formatDate(iso);
}

/** "December 2026", for any day of that month. */
export function formatMonth(iso: string): string {
  return asDay(iso, { month: "long", year: "numeric" });
}

const isDay = (iso: string) => /^\d{4}-\d{2}-\d{2}$/.test(iso);

function asDay(iso: string, options: Intl.DateTimeFormatOptions): string {
  return isDay(iso)
    ? new Date(`${iso}T00:00:00Z`).toLocaleDateString(appLocale(), { ...options, timeZone: "UTC" })
    : parseApi(iso).toLocaleDateString(appLocale(), { ...options, timeZone: businessTimeZone() });
}

/** "14:05" — business time. */
export function formatTime(iso: string): string {
  return parseApi(iso).toLocaleTimeString(appLocale(), {
    hour: "2-digit",
    minute: "2-digit",
    timeZone: businessTimeZone(),
  });
}

/** The calendar day a stored instant falls on, at the till rather than in UTC. */
export function businessDay(iso: string): string {
  return parseApi(iso).toLocaleDateString("en-CA", { timeZone: businessTimeZone() });
}

/* ── Writing a time back (SO-2 Teil A) ──────────────────────────────────────
 *
 * Everything above reads. Scheduling a post has to go the other way, and the
 * two halves have to agree or they cancel out invisibly: a value converted
 * wrongly on the way in and wrongly back on the way out LOOKS right on screen
 * and is two hours off in the database.
 *
 * `<input type="datetime-local">` hands over a bare wall clock — "2026-08-22
 * T09:00" — with no zone at all. Which zone that is, is a decision, and this
 * module already made it for reading: business time, the installation's zone
 * rather than the viewer's, because a till receipt has to
 * keep saying when it was printed at the till when it is read from Switzerland.
 * A post scheduled for nine in the morning means nine at the farm for the same
 * reason. So the input is read as business time, and the API gets UTC.
 */

/** How far `zone` is ahead of UTC at a given instant, in milliseconds. */
function zoneOffsetMs(instant: number, zone: string): number {
  // `sv-SE` because it formats as "2026-08-22 09:00:00" — an ISO-shaped string
  // with no locale surprises to parse back out.
  const asZoneWallClock = new Date(
    new Date(instant).toLocaleString("sv-SE", { timeZone: zone }) + "Z",
  ).getTime();
  return asZoneWallClock - instant;
}

/** A `datetime-local` value, read as business time, as the naive UTC the API wants.
 *
 *  Returns `""` for an empty input, so a cleared field stays cleared rather than
 *  becoming "now".
 *
 *  The offset has to be looked up AT the instant in question, which is why the
 *  first line only produces a guess to look it up with.
 *
 *  ⚠️ **In the bot's zone the refinement pass is unobservable.** South Africa
 *  keeps no daylight saving, so `zoneOffsetMs` returns
 *  +2h for every instant and the second line's result does not depend on the
 *  first at all — a mutation flipping the sign in the FIRST line leaves the
 *  suite green (tried it). It stays because the helper is written against a
 *  zone parameter and would be wrong the moment anybody points it at one with
 *  DST — which since NI-2 b2 is any installation that picks Europe/Zurich.
 */
export function businessLocalToApi(value: string): string {
  if (!value) return "";
  const asIfUtc = new Date(`${value.length === 16 ? `${value}:00` : value}Z`).getTime();
  if (Number.isNaN(asIfUtc)) return "";
  const zone = businessTimeZone();
  let utc = asIfUtc - zoneOffsetMs(asIfUtc, zone);
  utc = asIfUtc - zoneOffsetMs(utc, zone);
  // Naive: no `Z`, matching every datetime this API stores and returns.
  return new Date(utc).toISOString().slice(0, 19);
}

/** A naive-UTC API timestamp as the `datetime-local` value for the same moment. */
export function apiToBusinessLocal(iso: string | null | undefined): string {
  if (!iso) return "";
  const parts = new Intl.DateTimeFormat("sv-SE", {
    timeZone: businessTimeZone(),
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(parseApi(iso));
  // "2026-08-22 09:00" → "2026-08-22T09:00", which is what the input expects.
  return parts.replace(" ", "T");
}

/** The zone label to put beside a time field, so nobody has to guess:
 *  "SAST" on the bot, "CEST"/"CET" in Zurich depending on the season, or
 *  "GMT+2" where the locale has no abbreviation for the zone. */
export function businessTimeLabel(at: Date = new Date()): string {
  const part = new Intl.DateTimeFormat(appLocale(), {
    timeZone: businessTimeZone(),
    timeZoneName: "short",
  }).formatToParts(at).find((p) => p.type === "timeZoneName");
  return part?.value ?? businessTimeZone();
}
