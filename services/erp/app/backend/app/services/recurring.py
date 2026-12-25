"""
Recurring invoice generation — substitutes month placeholders in line item descriptions.

Placeholders (English, per decision 2026-07-01):
  {MONTH_NAME} -> "July"
  {MONTH_NUM}  -> "07"
  {YEAR}       -> "2026"
  {MONTH_YEAR} -> "July 2026"

Amounts and item count stay identical across all generated months.
"""
from datetime import date


def substitute_month_placeholders(text: str, for_date: date) -> str:
    month_name = for_date.strftime("%B")  # "July"
    month_num = for_date.strftime("%m")  # "07"
    year = str(for_date.year)
    month_year = f"{month_name} {year}"
    return (
        text.replace("{MONTH_YEAR}", month_year)
        .replace("{MONTH_NAME}", month_name)
        .replace("{MONTH_NUM}", month_num)
        .replace("{YEAR}", year)
    )


def add_months(d: date, months: int) -> date:
    """Add `months` calendar months to a date, clamping the day if needed (e.g. Jan 31 + 1mo -> Feb 28/29)."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    # Clamp day to the last valid day of the target month
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    last_day_of_month = (next_month_first - date(year, month, 1)).days
    day = min(d.day, last_day_of_month)
    return date(year, month, day)
