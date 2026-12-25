import { useMemo } from "react";
import { Field, Select } from "@/components/ui";
import { currencySymbol } from "@/lib/regional";
import type { RegionalOptions, RegionalValues } from "@/lib/types";

/**
 * Time zone, currency, number format and public holidays (NI-2 b2). One form
 * for the first run (SetupPage) and for Settings → Instance, so the two cannot
 * offer different choices.
 *
 * "Number format" and not "language": the UI stays English (CLAUDE.md §3), so
 * the list holds English locales only, and the line under the select shows
 * what the choice actually changes.
 */

const regionNames = (() => {
  try {
    return new Intl.DisplayNames(["en"], { type: "region" });
  } catch {
    return null;
  }
})();

function countryName(code: string): string {
  try {
    return regionNames?.of(code) ?? code;
  } catch {
    return code;
  }
}

/** "1 234,56 · 26 Sept 2026, 14:05 SAST" in the chosen format and zone. */
export function formatExample(locale: string, timeZone: string): string {
  const at = new Date();
  try {
    const number = (1234.56).toLocaleString(locale, { minimumFractionDigits: 2 });
    const when = at.toLocaleString(locale, {
      timeZone, day: "numeric", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit", timeZoneName: "short",
    });
    return `${number} · ${when}`;
  } catch {
    return "";
  }
}

export default function RegionalFields({
  value,
  onChange,
  options,
  disabled = false,
}: {
  value: RegionalValues;
  onChange: (next: RegionalValues) => void;
  options: RegionalOptions;
  disabled?: boolean;
}) {
  const countries = useMemo(
    () => options.holiday_countries
      .map((c) => ({ ...c, name: countryName(c.code) }))
      .sort((a, b) => a.name.localeCompare(b.name)),
    [options.holiday_countries],
  );
  const regions = countries.find((c) => c.code === value.holiday_country)?.regions ?? [];
  const set = (patch: Partial<RegionalValues>) => onChange({ ...value, ...patch });

  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field label="Time zone" htmlFor="regional-tz" hint="Every time on screen, on receipts and in scheduled mails.">
        <Select
          id="regional-tz"
          value={value.time_zone}
          disabled={disabled}
          onChange={(e) => set({ time_zone: e.target.value })}
        >
          {options.time_zones.map((z) => (
            <option key={z} value={z}>{z.replace(/_/g, " ")}</option>
          ))}
        </Select>
      </Field>

      <Field label="Currency" htmlFor="regional-currency" hint="Each company can use its own in Company settings.">
        <Select
          id="regional-currency"
          value={value.currency}
          disabled={disabled}
          onChange={(e) => set({ currency: e.target.value })}
        >
          {options.currencies.map((c) => (
            <option key={c.code} value={c.code}>
              {c.code === currencySymbol(c.code) ? c.code : `${c.code} (${c.label})`}
            </option>
          ))}
        </Select>
      </Field>

      <Field
        label="Number and date format"
        htmlFor="regional-locale"
        hint={formatExample(value.locale, value.time_zone)}
        className="sm:col-span-2"
      >
        <Select
          id="regional-locale"
          value={value.locale}
          disabled={disabled}
          onChange={(e) => set({ locale: e.target.value })}
        >
          {options.locales.map((l) => (
            <option key={l.code} value={l.code}>{l.label}</option>
          ))}
        </Select>
      </Field>

      <Field label="Public holidays" htmlFor="regional-holidays" hint="Shown in the calendar.">
        <Select
          id="regional-holidays"
          value={value.holiday_country ?? ""}
          disabled={disabled}
          onChange={(e) => set({ holiday_country: e.target.value || null, holiday_region: null })}
        >
          <option value="">None</option>
          {countries.map((c) => (
            <option key={c.code} value={c.code}>{c.name}</option>
          ))}
        </Select>
      </Field>

      {regions.length > 0 && (
        <Field label="Region" htmlFor="regional-region" hint="Adds the region's own holidays.">
          <Select
            id="regional-region"
            value={value.holiday_region ?? ""}
            disabled={disabled}
            onChange={(e) => set({ holiday_region: e.target.value || null })}
          >
            <option value="">Whole country</option>
            {regions.map((r) => (
              <option key={r.code} value={r.code}>{r.label === r.code ? r.code : `${r.label} (${r.code})`}</option>
            ))}
          </Select>
        </Field>
      )}
    </div>
  );
}

/** Country -> the currency the wizard proposes for it. Only a first guess:
 *  the select shows it preselected and the admin decides. */
const COUNTRY_CURRENCY: Record<string, string> = {
  ZA: "ZAR", CH: "CHF", LI: "CHF", GB: "GBP", US: "USD", AU: "AUD", CA: "CAD", NZ: "NZD",
  SE: "SEK", NO: "NOK", DK: "DKK", BW: "BWP", NA: "NAD", KE: "KES", MU: "MUR",
  DE: "EUR", AT: "EUR", NL: "EUR", IE: "EUR", FR: "EUR", IT: "EUR", ES: "EUR", BE: "EUR", PT: "EUR",
};

/** A whole first guess from this browser: its zone, and from its language tag
 *  ("de-CH" -> CH) the country for holidays, currency and number format. */
export function guessRegional(options: RegionalOptions): RegionalValues {
  let country: string | null = null;
  try {
    country = new Intl.Locale(navigator.language).maximize().region ?? null;
  } catch {
    country = null;
  }
  const has = (list: { code: string }[], code: string) => list.some((x) => x.code === code);
  const currency = country && COUNTRY_CURRENCY[country] && has(options.currencies, COUNTRY_CURRENCY[country])
    ? COUNTRY_CURRENCY[country]
    : "EUR";
  const locale = country && has(options.locales, `en-${country}`) ? `en-${country}` : "en-GB";
  const holiday = country && has(options.holiday_countries, country) ? country : null;
  return {
    time_zone: guessTimeZone(options),
    currency,
    locale,
    holiday_country: holiday,
    holiday_region: null,
  };
}

/** The browser's own zone, when the product offers it — a sensible first
 *  guess for the wizard, since whoever sets up a machine usually sits next
 *  to it. */
export function guessTimeZone(options: RegionalOptions): string {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone && options.time_zones.includes(zone)) return zone;
  } catch {
    /* fall through */
  }
  return "UTC";
}
