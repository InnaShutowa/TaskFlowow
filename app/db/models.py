"""SQLAlchemy ORM mappings for the TaskFlow schema."""

from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Identity,
    Index,
    MetaData,
    PrimaryKeyConstraint,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import BIGINT, BOOLEAN, DATE, SMALLINT, TEXT, TIMESTAMP
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData()


class AppUser(Base):
    __tablename__ = "app_user"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_app_user"),
        UniqueConstraint("telegram_id", name="uq_app_user_telegram_id"),
    )

    id: Mapped[int] = mapped_column(BIGINT, Identity(always=True), nullable=False)
    telegram_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    first_name: Mapped[str] = mapped_column(TEXT, nullable=False)
    utc_offset_minutes: Mapped[int] = mapped_column(
        SMALLINT, nullable=False, server_default="240"
    )
    is_deleted: Mapped[bool] = mapped_column(
        BOOLEAN, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")
    )


class Category(Base):
    __tablename__ = "category"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_category"),
        ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_category_user_id_app_user",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("user_id", "id", name="uq_category_user_id_id"),
        CheckConstraint(
            "is_system = false OR "
            "(name = 'Другое' AND name_key = 'другое' AND deleted_at IS NULL)",
            name="ck_category_system_invariants",
        ),
        Index(
            "uq_category_user_name_key_active",
            "user_id",
            "name_key",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_category_one_system_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("is_system"),
        ),
    )

    id: Mapped[int] = mapped_column(BIGINT, Identity(always=True), nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    name: Mapped[str] = mapped_column(TEXT, nullable=False)
    name_key: Mapped[str] = mapped_column(TEXT, nullable=False)
    is_system: Mapped[bool] = mapped_column(
        BOOLEAN, nullable=False, server_default=text("false")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )


class Task(Base):
    __tablename__ = "task"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_task"),
        ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name="fk_task_user_id_app_user",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["user_id", "category_id"],
            ["category.user_id", "category.id"],
            name="fk_task_user_category_category",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('pending', 'completed')", name="ck_task_status"
        ),
        CheckConstraint(
            "(status = 'pending' AND completed_date IS NULL) OR "
            "(status = 'completed' AND completed_date IS NOT NULL)",
            name="ck_task_status_completed_date",
        ),
        Index("ix_task_user_category", "user_id", "category_id"),
        Index(
            "ix_task_pending_by_user_date",
            "user_id",
            "planned_date",
            postgresql_where=text("deleted_at IS NULL AND status = 'pending'"),
        ),
        Index(
            "ix_task_completed_by_user_date",
            "user_id",
            "completed_date",
            postgresql_where=text("deleted_at IS NULL AND status = 'completed'"),
        ),
    )

    id: Mapped[int] = mapped_column(BIGINT, Identity(always=True), nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    category_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    title: Mapped[str] = mapped_column(TEXT, nullable=False)
    description: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    planned_date: Mapped[date] = mapped_column(DATE, nullable=False)
    status: Mapped[str] = mapped_column(TEXT, nullable=False)
    completed_date: Mapped[date | None] = mapped_column(DATE, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
