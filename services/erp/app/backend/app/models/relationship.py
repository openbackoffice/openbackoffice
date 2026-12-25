from datetime import date
from typing import Optional
import sqlalchemy as sa
from sqlmodel import Field, SQLModel


class Relationship(SQLModel, table=True):
    __tablename__ = "relationships"
    __table_args__ = (
        # Mirrors migration 6f7f7ab3d6e2: NULL/blank role counts as its own bucket
        # (COALESCE) and comparison is case-insensitive (lower). Declared here too
        # (not just in the migration) because the test suite builds its schema via
        # SQLModel.metadata.create_all(), which reads __table_args__, not Alembic.
        sa.Index(
            "ix_relationships_person_company_role",
            "person_id",
            "company_id",
            sa.func.coalesce(sa.func.lower(sa.column("role")), ""),
            unique=True,
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="persons.id", index=True)
    company_id: int = Field(foreign_key="companies.id", index=True)
    role: Optional[str] = None  # director, employee, contractor, ...
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    notes: Optional[str] = None
