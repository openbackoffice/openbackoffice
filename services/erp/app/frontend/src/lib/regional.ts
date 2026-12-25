/* The installation's time zone, currency and number format (NI-2 b2).
 *
 * Until b2 these were the bot's answers written into the code:
 * `"Africa/Johannesburg"` in lib/datetime.ts, `"en-ZA"` in twenty files and
 * `"ZAR"` in the POS. They now come from GET /branding, which is public
 * because the login page and the public receipt format dates before anyone is
 * signed in (backend: app/core/regional.py).
 *
 * Why module state and not a hook: the formatters (`formatDateTime`,
 * `formatMoney`, …) are plain functions called from hundreds of places,
 * including outside components. `main.tsx` loads /branding BEFORE the first
 * render and calls `setRegional`, so every formatter sees the installation's
 * values from the first frame, and a change in Settings reloads the page.
 *
 * The fallback matches the backend's `regional.FALLBACK` (UTC, EUR, en-GB):
 * what an installation that never chose runs on, and what the page uses if
 * /branding is unreachable. It is deliberately nobody's real answer.
 */

export interface RegionalDisplay {
  timeZone: string;
  currency: string;
  locale: string;
}

export const FALLBACK_REGIONAL: RegionalDisplay = {
  timeZone: "UTC",
  currency: "EUR",
  locale: "en-GB",
};

let current: RegionalDisplay = FALLBACK_REGIONAL;

export function setRegional(value: Partial<RegionalDisplay> | null | undefined): void {
  current = {
    timeZone: value?.timeZone || FALLBACK_REGIONAL.timeZone,
    currency: value?.currency || FALLBACK_REGIONAL.currency,
    locale: value?.locale || FALLBACK_REGIONAL.locale,
  };
}

/** The installation's number and date format ("en-ZA", "en-CH", …). */
export function appLocale(): string {
  return current.locale;
}

/** The zone every stored instant is shown in. */
export function businessTimeZone(): string {
  return current.timeZone;
}

/** The installation's currency — what a company without its own uses. */
export function instanceCurrency(): string {
  return current.currency;
}

/** Same table as the backend's `regional.CURRENCIES`: a sign only where
 *  nobody misreads it ("$" alone could be four currencies). */
const SYMBOLS: Record<string, string> = { ZAR: "R", EUR: "€", GBP: "£" };

/** "R" for ZAR, "€" for EUR, the code for anything else. */
export function currencySymbol(code: string | null | undefined): string {
  if (!code) return "";
  return SYMBOLS[code.toUpperCase()] ?? code.toUpperCase();
}

/** "1 234,56" in the installation's format, two decimals. */
export function formatAmount(value: number | string, fractionDigits = 2): string {
  return Number(value).toLocaleString(appLocale(), {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  });
}

/** "R 1 234.56" / "CHF 1'234.56": an amount with its currency's sign, in the
 *  installation's format. Null for no amount, so a caller can fall back to "—".
 *  NI-4: replaced `formatZar`, which printed Rand for every company. (Not
 *  `invoiceFormat.formatMoney`, which prints the code: "ZAR 1 234.56".) */
export function formatWithSign(amount: number | string | null | undefined, currency: string): string | null {
  if (amount === null || amount === undefined || amount === "") return null;
  const n = Number(amount);
  if (Number.isNaN(n)) return String(amount);
  return `${currencySymbol(currency)} ${formatAmount(n)}`;
}
