"""Time zone, currency, number format and public holidays of this installation.

NI-2 b2 (2026-09-26). Until here these four were the bot's answers written into
the code: `ZoneInfo("Africa/Johannesburg")` in five places, `"ZAR"` as the
default of four money columns and of the POS, `"en-ZA"` in twenty frontend
files, and `country_holidays("ZA")` in the calendar — which is how a Swiss
installation came to show Heritage Day (b1 feedback round).

── What each value is, and whose it is (the operator, 2026-09-26) ────────────────

    time zone        per installation only
    currency         per installation, a company may override it
                     (`tenants.currency`, NULL = this value)
    locale           per installation: number and date FORMAT only. The UI
                     stays English (CLAUDE.md §3, NI-3 struck), so the choice
                     is restricted to English locales: `de-CH` would put
                     German month names into an English screen
    public holidays  per installation, country + optional region, for the
                     calendar. NOT for counting leave: that follows the
                     company's jurisdiction package (NI-4, `app/jurisdictions`)

All five are editable after the first run (Settings → Instance). A stored
amount keeps the currency it was written in; a new time zone moves day and
month boundaries in what is SHOWN, never the stored UTC instants.

── Where they live, and why a cache ────────────────────────────────────────

`app_settings` rows, one per value. The time zone is read synchronously deep
inside PDF rendering and job wrappers that have no session, so — the same shape
as `instance.enabled_modules()` — the rows are held in process memory, loaded at
startup, replaced after a write through the API and reloaded every 30 seconds
by the modules loop. They are a property of the DATA and travel with a restore,
like the module list and unlike arming.

── An installation that never chose ───────────────────────────────────────

`FALLBACK`: UTC, EUR, en-GB, no holidays. Only reachable before `/setup` has
run (the wizard always writes all four) or on a database older than this
release without a `tenant B` tenant — the bot and its dev copy get their values
from migration `f3a8c1d6b2e4`. A neutral value is the point: the fallback is
exactly the place where the bot's answer used to leak into everyone else's
installation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

logger = logging.getLogger(__name__)

TIME_ZONE_KEY = "instance_time_zone"
CURRENCY_KEY = "instance_currency"
LOCALE_KEY = "instance_locale"
HOLIDAY_COUNTRY_KEY = "instance_holiday_country"
HOLIDAY_REGION_KEY = "instance_holiday_region"
KEYS = (TIME_ZONE_KEY, CURRENCY_KEY, LOCALE_KEY, HOLIDAY_COUNTRY_KEY, HOLIDAY_REGION_KEY)

#: ISO 4217 code -> what an amount is prefixed with where the app shows a
#: symbol (invoice PDF, payroll figures, rental tariffs). Only symbols nobody
#: misreads: "$" alone could be four currencies, so USD prints as "USD".
#: The list is also the choice offered in the wizard and in settings.
CURRENCIES: dict[str, str] = {
    "ZAR": "R",
    "CHF": "CHF",
    "EUR": "€",
    "GBP": "£",
    "USD": "USD",
    "AUD": "AUD",
    "CAD": "CAD",
    "NZD": "NZD",
    "SEK": "SEK",
    "NOK": "NOK",
    "DKK": "DKK",
    "BWP": "BWP",
    "NAD": "NAD",
    "KES": "KES",
    "MUR": "MUR",
}

#: English locales only (see the module docstring). Every one of these is in
#: CLDR, so `Intl` in the browser formats it natively.
LOCALES: dict[str, str] = {
    "en-ZA": "English (South Africa)",
    "en-CH": "English (Switzerland)",
    "en-DE": "English (Germany)",
    "en-AT": "English (Austria)",
    "en-NL": "English (Netherlands)",
    "en-GB": "English (United Kingdom)",
    "en-IE": "English (Ireland)",
    "en-US": "English (United States)",
    "en-CA": "English (Canada)",
    "en-AU": "English (Australia)",
    "en-NZ": "English (New Zealand)",
}

REGION_MAX = 40


@dataclass(frozen=True)
class Regional:
    time_zone: str
    currency: str
    locale: str
    #: ISO 3166 alpha-2 as the `holidays` package knows it; None = no layer.
    holiday_country: Optional[str]
    holiday_region: Optional[str]

    @property
    def tz(self) -> ZoneInfo:
        return _zone(self.time_zone)


FALLBACK = Regional(
    time_zone="UTC", currency="EUR", locale="en-GB",
    holiday_country=None, holiday_region=None,
)

_current: Regional = FALLBACK


@lru_cache(maxsize=16)
def _zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def current() -> Regional:
    return _current


def set_current(value: Regional) -> None:
    """Replace the cache. Used by `refresh()`, the API, `/setup` and tests."""
    global _current
    _current = value


def currency_symbol(code: Optional[str]) -> str:
    """"R" for ZAR, the code itself for anything without an unambiguous sign."""
    if not code:
        return ""
    return CURRENCIES.get(code.upper(), code.upper())


def effective_currency(tenant) -> str:
    """The currency a company's amounts are in: its own, else the installation's.

    Takes the tenant row or None (a record without a company gets the
    installation's). The one place the override rule lives.
    """
    own = getattr(tenant, "currency", None) if tenant is not None else None
    return own or _current.currency


# ── validation ───────────────────────────────────────────────────────────────


class RegionalError(ValueError):
    """A value the installation cannot run on. The message is shown to the admin."""


@lru_cache(maxsize=1)
def time_zones() -> frozenset[str]:
    return frozenset(available_timezones())


@lru_cache(maxsize=1)
def holiday_countries() -> dict[str, list[str]]:
    """Country code -> its region codes, as the `holidays` package ships them."""
    import holidays as holidays_lib

    return {
        code: list(subdivs)
        for code, subdivs in sorted(holidays_lib.list_supported_countries(include_aliases=False).items())
    }


def region_labels(country: str) -> dict[str, str]:
    """Region code -> a readable name where the package has one ("ZH" -> "Zürich")."""
    import holidays as holidays_lib

    try:
        aliases = getattr(holidays_lib.country_holidays(country), "subdivisions_aliases", {}) or {}
    except NotImplementedError:
        return {}
    out: dict[str, str] = {}
    for name, code in aliases.items():
        out.setdefault(code, name)
    return out


@lru_cache(maxsize=1)
def holiday_regions() -> dict[str, list[tuple[str, str]]]:
    """Country code -> [(region code, readable name)], for the choice lists.
    Built once per process: it instantiates every country with regions."""
    out: dict[str, list[tuple[str, str]]] = {}
    for code, subdivs in holiday_countries().items():
        labels = region_labels(code) if subdivs else {}
        out[code] = [(r, labels.get(r, r)) for r in subdivs]
    return out


def validate(value: Regional) -> Regional:
    """The same value, normalised, or `RegionalError`. One rule for the wizard
    and the settings screen."""
    tz = value.time_zone.strip()
    if tz not in time_zones():
        raise RegionalError(f"Unknown time zone: {tz or '(empty)'}")
    currency = value.currency.strip().upper()
    if currency not in CURRENCIES:
        raise RegionalError(f"Currency not offered: {currency or '(empty)'}")
    locale = value.locale.strip()
    if locale not in LOCALES:
        raise RegionalError(f"Number format not offered: {locale or '(empty)'}")
    country = (value.holiday_country or "").strip().upper() or None
    region = (value.holiday_region or "").strip() or None
    if country is None:
        region = None
    else:
        countries = holiday_countries()
        if country not in countries:
            raise RegionalError(f"No public holiday calendar for country {country}")
        if region is not None:
            region = region.upper() if region.upper() in countries[country] else region
            if region not in countries[country]:
                raise RegionalError(f"{country} has no region {region}")
    return Regional(tz, currency, locale, country, region)


# ── storage ──────────────────────────────────────────────────────────────────


def _from_rows(rows: dict[str, Optional[str]]) -> Regional:
    """Rows -> value. Each missing or damaged row falls back on its own, so one
    bad row cannot take the time zone with it."""
    out = FALLBACK
    tz = (rows.get(TIME_ZONE_KEY) or "").strip()
    if tz:
        try:
            _zone(tz)
            out = replace(out, time_zone=tz)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("instance_time_zone %r is not a time zone, using %s", tz, FALLBACK.time_zone)
    currency = (rows.get(CURRENCY_KEY) or "").strip().upper()
    if currency:
        out = replace(out, currency=currency)
    locale = (rows.get(LOCALE_KEY) or "").strip()
    if locale:
        out = replace(out, locale=locale)
    country = (rows.get(HOLIDAY_COUNTRY_KEY) or "").strip().upper()
    if country:
        region = (rows.get(HOLIDAY_REGION_KEY) or "").strip() or None
        out = replace(out, holiday_country=country, holiday_region=region)
    return out


async def load(session) -> Regional:
    # A column select, not `session.get()`: `get` answers from the identity map
    # and would hand a long-lived session its own stale copy of the row.
    from sqlmodel import select

    from app.models.app_setting import AppSetting

    result = await session.exec(
        select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(KEYS))
    )
    return _from_rows({k: v for k, v in result.all()})


async def save(session, value: Regional, user_id: Optional[int]) -> None:
    """Write the five rows. Does NOT commit — the caller owns the transaction,
    and calls `set_current` after its commit."""
    from datetime import datetime

    from sqlmodel import select

    from app.models.app_setting import AppSetting

    wanted = {
        TIME_ZONE_KEY: value.time_zone,
        CURRENCY_KEY: value.currency,
        LOCALE_KEY: value.locale,
        HOLIDAY_COUNTRY_KEY: value.holiday_country or "",
        HOLIDAY_REGION_KEY: value.holiday_region or "",
    }
    existing = {
        row.key: row
        for row in (await session.exec(select(AppSetting).where(AppSetting.key.in_(KEYS)))).all()
    }
    for key, v in wanted.items():
        row = existing.get(key)
        if row is None:
            session.add(AppSetting(key=key, value=v, updated_by_user_id=user_id))
        elif row.value != v:
            row.value = v
            row.updated_at = datetime.utcnow()
            row.updated_by_user_id = user_id


async def refresh() -> None:
    """Reload the cache. A failure keeps the previous value: a database hiccup
    must not move the business into UTC for thirty seconds."""
    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            set_current(await load(session))
    except Exception:  # pragma: no cover - defensive
        logger.warning("regional settings: reload failed, keeping the previous values", exc_info=True)
