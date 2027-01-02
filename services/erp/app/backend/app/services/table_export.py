"""One table, two files: CSV for an import, XLSX for a person to read.

Born in the RENT-FIN-2 walk-through (2026-12-03). The rentals' CSV opened in
Excel as a wall of text: no column widths, dates and amounts as strings, and
several stays crammed into one cell, so a column did not hold the same thing
from row to row. The answer is not a cleverer CSV (a CSV has no formats) but a
real spreadsheet beside it, built from the SAME rows, so the two can never
disagree on what was exported.

A table is a list of `Col` and a list of rows of native values (`date`,
`Decimal`, `int`, `str`, `None`). Rows marked as continuation repeat the key
columns of the row above (so a filter on them still works) and are shown grey;
their amounts stay empty, so a sum counts every payment once.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

import xlsxwriter
from fastapi.responses import Response

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

KINDS = ("text", "date", "money", "int")


@dataclass(frozen=True)
class Col:
    name: str
    kind: str = "text"          # see KINDS
    total: bool = False         # a SUBTOTAL under the column (money only)


@dataclass
class Table:
    sheet: str
    cols: list[Col]
    rows: list[list[Any]] = field(default_factory=list)
    #: Indexes of rows that continue the row above (shown grey in the XLSX).
    continuation: set[int] = field(default_factory=set)
    #: The totals are left out when the rows mix currencies: a sum of two
    #: currencies is a number nobody can use.
    totals: bool = True
    #: One sentence under the table (XLSX only), for a file that travels alone.
    note: Optional[str] = None

    def add(self, row: list[Any], *, continues: bool = False) -> None:
        if continues:
            self.continuation.add(len(self.rows))
        self.rows.append(row)


def _text(value: Any, kind: str) -> str:
    if value is None:
        return ""
    if kind == "money":
        return f"{Decimal(value):.2f}"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def to_csv(table: Table) -> bytes:
    buf = io.StringIO()
    # The BOM lets Excel read the file as UTF-8 (guest names with accents).
    buf.write("﻿")
    writer = csv.writer(buf)
    writer.writerow([c.name for c in table.cols])
    for row in table.rows:
        writer.writerow([_text(v, c.kind) for v, c in zip(row, table.cols)])
    return buf.getvalue().encode("utf-8")


def _width(table: Table, i: int) -> float:
    col = table.cols[i]
    if col.kind == "date":
        longest = 10
    else:
        longest = max((len(_text(r[i], col.kind)) for r in table.rows), default=0)
        if col.kind == "money":
            longest += longest // 3        # the thousands separators
    return min(max(len(col.name), longest) + 2, 48)


def to_xlsx(table: Table) -> bytes:
    buf = io.BytesIO()
    book = xlsxwriter.Workbook(buf, {"in_memory": True})
    sheet = book.add_worksheet(table.sheet[:31])
    head = book.add_format({"bold": True, "bg_color": "#E7E6E6", "bottom": 1,
                            "text_wrap": True, "valign": "top"})
    plain = {"valign": "top"}
    grey = {"font_color": "#7F7F7F"}
    formats: dict[tuple[str, bool], Any] = {}
    for kind in KINDS:
        for muted in (False, True):
            spec = dict(plain, **(grey if muted else {}))
            if kind == "date":
                spec["num_format"] = "dd.mm.yyyy"
            elif kind == "money":
                spec["num_format"] = "#,##0.00"
            formats[(kind, muted)] = book.add_format(spec)

    for c, col in enumerate(table.cols):
        sheet.write(0, c, col.name, head)
        sheet.set_column(c, c, _width(table, c))
    for r, row in enumerate(table.rows, start=1):
        muted = (r - 1) in table.continuation
        for c, (value, col) in enumerate(zip(row, table.cols)):
            fmt = formats[(col.kind, muted)]
            if value is None or value == "":
                sheet.write_blank(r, c, None, fmt)
            elif col.kind == "date":
                sheet.write_datetime(r, c, _as_datetime(value), fmt)
            elif col.kind in ("money", "int"):
                sheet.write_number(r, c, float(value), fmt)
            else:
                sheet.write_string(r, c, str(value), fmt)

    last = len(table.rows)
    if last:
        sheet.autofilter(0, 0, last, len(table.cols) - 1)
    if last and table.totals and any(c.total for c in table.cols):
        bold = book.add_format({"bold": True, "top": 1})
        bold_money = book.add_format({"bold": True, "top": 1, "num_format": "#,##0.00"})
        r = last + 2
        sheet.write(r, 0, "Total", bold)
        for c, col in enumerate(table.cols):
            if not col.total:
                continue
            letter = xlsxwriter.utility.xl_col_to_name(c)
            value = sum((Decimal(row[c]) for row in table.rows if row[c] not in (None, "")),
                        Decimal("0"))
            # SUBTOTAL(9, …) sums only what a filter shows; the cached value
            # is for viewers that never recalculate (previews, mail clients).
            sheet.write_formula(r, c, f"=SUBTOTAL(9,{letter}2:{letter}{last + 1})",
                                bold_money, float(value))
    if table.note:
        sheet.write_string(last + 4, 0, table.note, book.add_format({"font_color": "#808080"}))
    sheet.freeze_panes(1, 0)
    sheet.set_landscape()
    sheet.fit_to_pages(1, 0)
    sheet.repeat_rows(0)
    book.close()
    return buf.getvalue()


def _as_datetime(value: date):
    return value if isinstance(value, datetime) else datetime(value.year, value.month, value.day)


def response(table: Table, name: str, fmt: str) -> Response:
    """`name` without extension; `fmt` is `csv` or `xlsx`."""
    if fmt == "xlsx":
        content, media = to_xlsx(table), XLSX_TYPE
    else:
        content, media = to_csv(table), "text/csv; charset=utf-8"
    return Response(
        content=content, media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"',
                 "Cache-Control": "no-store"},
    )


def currencies_agree(values: list[Optional[str]]) -> bool:
    return len({v for v in values if v}) <= 1
