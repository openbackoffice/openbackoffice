"""Session 4d: leave cycles (BCEA-literal) + 13th cheque split out of reviews

Rebuilds the quota model from calendar years onto each employee's own hire-date
cycle. See docs/ROADMAP-STAFF-PHASE2.md, decisions D1-D8.

The policy rows are NOT converted — they are dropped and recomputed from the
approved leave requests (decision D8). The requests are the record of what
actually happened; the policy rows were only ever an aggregate over them, and a
year->cycle conversion of an aggregate cannot be done without guessing which
cycle each day fell in. Recomputing is exact and, on dev data, free.

Revision ID: a4d7c1e93b25
Revises: c8f3a2d6e4b1
"""
from collections import defaultdict
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

from app.services import leave_cycles
from app.utils.workdays import DEFAULT_WORKING_DAYS, WORKING_DAYS_SETTINGS_KEY, count_workdays

revision = "a4d7c1e93b25"
down_revision = "c8f3a2d6e4b1"
branch_labels = None
depends_on = None

QUOTA_EXEMPT = ("casual", "contractor")
SICK_DAYS_PER_WORKING_DAY_OF_WEEK = 6


def _working_days_by_tenant(bind) -> dict[int, set[int]]:
    rows = bind.execute(sa.text("SELECT id, settings FROM tenants")).mappings().all()
    result = {}
    for row in rows:
        configured = (row["settings"] or {}).get(WORKING_DAYS_SETTINGS_KEY)
        result[row["id"]] = {int(d) for d in configured} if configured else set(DEFAULT_WORKING_DAYS)
    return result


def _recompute_policies(bind) -> None:
    """Rebuild leave_policies from every approved request, bucketed per cycle."""
    working_days_by_tenant = _working_days_by_tenant(bind)
    types = {
        r["id"]: r for r in bind.execute(sa.text(
            "SELECT id, tenant_id, code, default_days_per_cycle, accrual_mode FROM leave_types"
        )).mappings().all()
    }
    employees = {
        r["id"]: r for r in bind.execute(sa.text(
            "SELECT id, tenant_id, hire_date, employment_type FROM employees"
        )).mappings().all()
    }
    requests = bind.execute(sa.text(
        "SELECT employee_id, leave_type_id, start_date, end_date FROM leave_requests "
        "WHERE status = 'approved'"
    )).mappings().all()

    # (employee_id, leave_type_id, cycle_start, cycle_end) -> used working days
    used: dict[tuple, int] = defaultdict(int)
    for req in requests:
        emp = employees.get(req["employee_id"])
        lt = types.get(req["leave_type_id"])
        if not emp or not lt:
            continue
        if emp["hire_date"] is None or emp["employment_type"] in QUOTA_EXEMPT:
            continue
        if lt["accrual_mode"] == "untracked":
            continue
        length = 36 if lt["accrual_mode"] == "cycle_36_months" else 12
        working_days = working_days_by_tenant.get(emp["tenant_id"], set(DEFAULT_WORKING_DAYS))
        # A request predating the hire date cannot be bucketed — it is bad data,
        # not a cycle question. Leave it out of the aggregate rather than crash
        # the migration on it.
        if req["start_date"] < emp["hire_date"]:
            continue
        for cycle, seg_start, seg_end in leave_cycles.split_by_cycle(
            emp["hire_date"], req["start_date"], req["end_date"], length
        ):
            days = count_workdays(seg_start, seg_end, working_days)
            if days:
                key = (emp["id"], lt["id"], cycle.start, cycle.end)
                used[key] += days

    for (employee_id, leave_type_id, cycle_start, cycle_end), days in used.items():
        lt = types[leave_type_id]
        emp = employees[employee_id]
        working_days = working_days_by_tenant.get(emp["tenant_id"], set(DEFAULT_WORKING_DAYS))
        if lt["accrual_mode"] == "cycle_36_months":
            entitled = Decimal(SICK_DAYS_PER_WORKING_DAY_OF_WEEK * len(working_days))
        else:
            entitled = lt["default_days_per_cycle"] or Decimal("0")
        bind.execute(
            sa.text(
                "INSERT INTO leave_policies "
                "(employee_id, leave_type_id, cycle_start, cycle_end, entitled_days, "
                " used_days, carry_over_from_previous, created_at, updated_at) "
                "VALUES (:e, :t, :cs, :ce, :ent, :used, 0, NOW(), NOW())"
            ),
            {"e": employee_id, "t": leave_type_id, "cs": cycle_start, "ce": cycle_end,
             "ent": entitled, "used": Decimal(days)},
        )


def _backfill_review_cycles(bind) -> None:
    """Existing reviews were keyed on a calendar year; give each the cycle its
    year's anniversary opens."""
    rows = bind.execute(sa.text(
        "SELECT r.id, r.year, e.hire_date FROM annual_reviews r "
        "JOIN employees e ON e.id = r.employee_id"
    )).mappings().all()
    for row in rows:
        hire = row["hire_date"]
        if hire is None or row["year"] < hire.year:
            # No anchor (or a review predating employment): fall back to the
            # calendar year so the NOT NULL constraint holds. Dev data only —
            # a real occurrence means the review or the hire date is wrong.
            bind.execute(
                sa.text(
                    "UPDATE annual_reviews SET cycle_start = make_date(:y, 1, 1), "
                    "cycle_end = make_date(:y, 12, 31) WHERE id = :id"
                ),
                {"y": row["year"], "id": row["id"]},
            )
            continue
        anniversary = leave_cycles.add_months(hire, 12 * (row["year"] - hire.year))
        cycle = leave_cycles.annual_cycle(hire, anniversary)
        bind.execute(
            sa.text("UPDATE annual_reviews SET cycle_start = :cs, cycle_end = :ce WHERE id = :id"),
            {"cs": cycle.start, "ce": cycle.end, "id": row["id"]},
        )


def upgrade() -> None:
    bind = op.get_bind()

    # ── leave_types: tracked_yearly (bool) -> accrual_mode (3 states) ──
    op.add_column("leave_types", sa.Column("accrual_mode", sa.String(), nullable=True))
    op.alter_column("leave_types", "default_days_per_year", new_column_name="default_days_per_cycle")
    # sick was the type tracked_yearly could not express: recorded but never
    # checked. It becomes a real 36-month cycle; unpaid stays untracked.
    bind.execute(sa.text(
        "UPDATE leave_types SET accrual_mode = CASE "
        "  WHEN code = 'sick' THEN 'cycle_36_months' "
        "  WHEN tracked_yearly THEN 'cycle_12_months' "
        "  ELSE 'untracked' END"
    ))
    # Sick's fixed figure (if a tenant had typed one) is now derived from the
    # working week instead — drop it rather than leave a stale number in place.
    bind.execute(sa.text("UPDATE leave_types SET default_days_per_cycle = NULL WHERE code = 'sick'"))
    op.alter_column("leave_types", "accrual_mode", nullable=False)
    op.drop_column("leave_types", "tracked_yearly")

    # ── leave_policies: year -> cycle_start/cycle_end, rows recomputed ──
    op.drop_constraint("uq_leave_policy_employee_type_year", "leave_policies", type_="unique")
    bind.execute(sa.text("DELETE FROM leave_policies"))
    op.drop_column("leave_policies", "year")
    op.add_column("leave_policies", sa.Column("cycle_start", sa.Date(), nullable=False))
    op.add_column("leave_policies", sa.Column("cycle_end", sa.Date(), nullable=False))
    op.create_index("ix_leave_policies_cycle_start", "leave_policies", ["cycle_start"])
    op.create_unique_constraint(
        "uq_leave_policy_employee_type_cycle", "leave_policies",
        ["employee_id", "leave_type_id", "cycle_start"],
    )

    # ── leave_requests: the accrual advisory (D6) ──
    op.add_column(
        "leave_requests",
        sa.Column("accrual_shortfall_days", sa.Numeric(5, 2), nullable=True),
    )

    # ── annual_reviews: gains its cycle, loses the 13th cheque ──
    op.add_column("annual_reviews", sa.Column("cycle_start", sa.Date(), nullable=True))
    op.add_column("annual_reviews", sa.Column("cycle_end", sa.Date(), nullable=True))
    _backfill_review_cycles(bind)
    op.alter_column("annual_reviews", "cycle_start", nullable=False)
    op.alter_column("annual_reviews", "cycle_end", nullable=False)

    # ── the 13th cheque's own December round ──
    op.create_table(
        "thirteenth_cheque_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("decided_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("employee_id", "year", name="uq_thirteenth_cheque_employee_year"),
    )
    op.create_index("ix_thirteenth_cheque_decisions_employee_id", "thirteenth_cheque_decisions", ["employee_id"])
    op.create_index("ix_thirteenth_cheque_decisions_year", "thirteenth_cheque_decisions", ["year"])

    # Carry completed reviews' bonuses into the new table so no decision is lost.
    bind.execute(sa.text(
        "INSERT INTO thirteenth_cheque_decisions "
        "(employee_id, year, amount, note, decided_by_user_id, decided_at, updated_at) "
        "SELECT employee_id, year, bonus_amount, "
        "       'Migrated from the annual review (Session 4d)', "
        "       COALESCE(completed_by_user_id, (SELECT id FROM users ORDER BY id LIMIT 1)), "
        "       COALESCE(completed_at, NOW()), NOW() "
        "FROM annual_reviews WHERE bonus_amount IS NOT NULL"
    ))
    op.drop_column("annual_reviews", "bonus_amount")

    _recompute_policies(bind)


def downgrade() -> None:
    bind = op.get_bind()

    op.add_column("annual_reviews", sa.Column("bonus_amount", sa.Numeric(12, 2), nullable=True))
    bind.execute(sa.text(
        "UPDATE annual_reviews r SET bonus_amount = d.amount "
        "FROM thirteenth_cheque_decisions d "
        "WHERE d.employee_id = r.employee_id AND d.year = r.year"
    ))
    op.drop_table("thirteenth_cheque_decisions")
    op.drop_column("annual_reviews", "cycle_end")
    op.drop_column("annual_reviews", "cycle_start")

    op.drop_column("leave_requests", "accrual_shortfall_days")

    op.drop_constraint("uq_leave_policy_employee_type_cycle", "leave_policies", type_="unique")
    op.drop_index("ix_leave_policies_cycle_start", table_name="leave_policies")
    # The cycle rows cannot be mapped back onto calendar years without guessing;
    # dropping them mirrors the upgrade, which recomputes from the requests.
    bind.execute(sa.text("DELETE FROM leave_policies"))
    op.drop_column("leave_policies", "cycle_end")
    op.drop_column("leave_policies", "cycle_start")
    op.add_column("leave_policies", sa.Column("year", sa.Integer(), nullable=False))
    op.create_unique_constraint(
        "uq_leave_policy_employee_type_year", "leave_policies",
        ["employee_id", "leave_type_id", "year"],
    )

    op.add_column("leave_types", sa.Column("tracked_yearly", sa.Boolean(), nullable=True))
    bind.execute(sa.text(
        "UPDATE leave_types SET tracked_yearly = (accrual_mode = 'cycle_12_months')"
    ))
    op.alter_column("leave_types", "tracked_yearly", nullable=False)
    op.drop_column("leave_types", "accrual_mode")
    op.alter_column("leave_types", "default_days_per_cycle", new_column_name="default_days_per_year")
