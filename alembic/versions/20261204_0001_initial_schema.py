"""Create the initial TaskFlow schema.

Revision ID: 20261204_0001
Revises:
Create Date: 2026-12-04
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261204_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "app_user",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("first_name", sa.Text(), nullable=False),
        sa.Column(
            "utc_offset_minutes", sa.SmallInteger(), nullable=False, server_default="240"
        ),
        sa.Column(
            "is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_app_user"),
        sa.UniqueConstraint("telegram_id", name="uq_app_user_telegram_id"),
    )

    op.create_table(
        "category",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_category"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["app_user.id"],
            name="fk_category_user_id_app_user", ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("user_id", "id", name="uq_category_user_id_id"),
        sa.CheckConstraint(
            "is_system = false OR "
            "(name = 'Другое' AND name_key = 'другое' AND deleted_at IS NULL)",
            name="ck_category_system_invariants",
        ),
    )

    # This candidate key must exist before task's composite FK is declared.
    op.create_index(
        "uq_category_user_name_key_active",
        "category",
        ["user_id", "name_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_category_one_system_per_user",
        "category",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_system"),
    )

    op.create_table(
        "task",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("category_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("planned_date", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("completed_date", sa.Date(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_task"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["app_user.id"],
            name="fk_task_user_id_app_user", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "category_id"], ["category.user_id", "category.id"],
            name="fk_task_user_category_category", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'completed')", name="ck_task_status"
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND completed_date IS NULL) OR "
            "(status = 'completed' AND completed_date IS NOT NULL)",
            name="ck_task_status_completed_date",
        ),
    )

    op.create_index("ix_task_user_category", "task", ["user_id", "category_id"])
    op.create_index(
        "ix_task_pending_by_user_date",
        "task",
        ["user_id", "planned_date"],
        postgresql_where=sa.text("deleted_at IS NULL AND status = 'pending'"),
    )
    op.create_index(
        "ix_task_completed_by_user_date",
        "task",
        ["user_id", "completed_date"],
        postgresql_where=sa.text("deleted_at IS NULL AND status = 'completed'"),
    )

    op.execute(
        """
        CREATE FUNCTION create_default_category_for_user()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            INSERT INTO category (user_id, name, name_key, is_system)
            VALUES (NEW.id, 'Другое', 'другое', true);
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_app_user_create_default_category
        AFTER INSERT ON app_user
        FOR EACH ROW
        EXECUTE FUNCTION create_default_category_for_user();
        """
    )
    op.execute(
        """
        CREATE FUNCTION protect_system_category()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF OLD.is_system THEN
                RAISE EXCEPTION 'System category cannot be updated or deleted'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_category_protect_system
        BEFORE UPDATE OR DELETE ON category
        FOR EACH ROW
        EXECUTE FUNCTION protect_system_category();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_category_protect_system ON category")
    op.execute("DROP TRIGGER IF EXISTS trg_app_user_create_default_category ON app_user")
    op.execute("DROP FUNCTION IF EXISTS protect_system_category()")
    op.execute("DROP FUNCTION IF EXISTS create_default_category_for_user()")

    op.drop_index("ix_task_completed_by_user_date", table_name="task")
    op.drop_index("ix_task_pending_by_user_date", table_name="task")
    op.drop_index("ix_task_user_category", table_name="task")
    op.drop_table("task")

    op.drop_index("uq_category_one_system_per_user", table_name="category")
    op.drop_index("uq_category_user_name_key_active", table_name="category")
    op.drop_table("category")
    op.drop_table("app_user")
