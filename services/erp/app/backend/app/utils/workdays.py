"""Working-day arithmetic for the leave module.

All "today"-style decisions in the leave domain use the installation's time
zone (`core/timezone.business_tz`, the bot: Africa/Johannesburg) — a request
entered Friday 23:30 UTC is already Saturday on the farm, and the policy year is
the local year. Leave dates themselves are plain DATE columns.

The public holidays subtracted from a quota are those of the COMPANY's
jurisdiction (NI-4, `app/jurisdictions`), carried on the `WorkWeek`; a company
without one subtracts none. The calendar's holiday layer is the installation's
own choice and is NOT read from here.
"""
from datetime import date, datetime, timedelta
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

import holidays as holidays_lib

from app import jurisdictions
from app.core.timezone import business_tz
from app.jurisdictions import Jurisdiction
from app.models.tenant import Tenant

# Python date.weekday() numbering: 0=Monday .. 6=Sunday.
DEFAULT_WORKING_DAYS = [0, 1, 2, 3, 4]

# Key inside tenants.settings (JSON). tenant B can add 5/6 (Sat/Sun) for peak-time
# cleaning/kitchen shifts; tenant A stays on the Mon-Fri default.
WORKING_DAYS_SETTINGS_KEY = "leave_working_days"


def sast_now() -> datetime:
    return datetime.now(tz=business_tz())


def to_sast_date(dt: datetime) -> date:
    """UTC (or any aware) datetime -> the calendar date in business time."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(business_tz()).date()


def sast_today() -> date:
    return sast_now().date()


class WorkWeek(frozenset):
    """A company's working weekdays together with the law they are counted under.

    NI-4: the leave engine threads `working_days` through a dozen functions and
    reads it as a set (`in`, `len`). Carrying the jurisdiction on that same
    value means every count already knows whose public holidays to subtract and
    whether the statutory gates apply — without a second parameter that one
    call site would forget. `count_workdays` refuses a plain set for exactly
    that reason: a bare set would silently mean "no holidays".
    """

    jurisdiction: Optional[Jurisdiction]

    def __new__(cls, days: Iterable[int], jurisdiction: Optional[Jurisdiction] = None):
        week = super().__new__(cls, (int(d) for d in days))
        week.jurisdiction = jurisdiction
        return week

    @property
    def holiday_country(self) -> Optional[str]:
        return self.jurisdiction.holiday_country if self.jurisdiction else None

    def holidays_in(self, years: Iterable[int]):
        """The public holidays that never count as leave taken. Empty without
        a jurisdiction."""
        return public_holidays_in(self.holiday_country, years)


def tenant_working_days(tenant: Optional[Tenant]) -> WorkWeek:
    package = jurisdictions.of_tenant(tenant)
    if tenant and tenant.settings:
        configured = tenant.settings.get(WORKING_DAYS_SETTINGS_KEY)
        if configured:
            return WorkWeek(configured, package)
    return WorkWeek(DEFAULT_WORKING_DAYS, package)


def public_holidays_in(country: Optional[str], years: Iterable[int]) -> dict[date, str]:
    """Static/offline calculation via the `holidays` package — same source the
    calendar aggregator has used since Session 2.9. No country, no holidays."""
    if not country:
        return {}
    return holidays_lib.country_holidays(country, years=list(set(years)))


def count_workdays(start: date, end: date, working_days: WorkWeek) -> int:
    """Inclusive day count of working days in [start, end], minus the public
    holidays of the company's jurisdiction. A public holiday never counts as
    leave taken, even if it falls on a configured working day."""
    if not isinstance(working_days, WorkWeek):
        raise TypeError("count_workdays needs a WorkWeek (tenant_working_days), not a plain set")
    if end < start:
        raise ValueError("end date before start date")
    hols = working_days.holidays_in({start.year, end.year})
    count = 0
    d = start
    while d <= end:
        if d.weekday() in working_days and d not in hols:
            count += 1
        d += timedelta(days=1)
    return count


# split_workdays_by_year() lived here until Session 4d. Quotas no longer reset at
# New Year, so bucketing by calendar year meant nothing: see
# leave_balance.split_workdays_by_cycle(), which cuts at the employee's own
# anniversary and takes the cycle length from the leave type.
