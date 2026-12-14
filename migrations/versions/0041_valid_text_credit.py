"""Revalidate historical text credits against the standalone text policy."""

from alembic import op
import sqlalchemy as sa

revision = "0041"
down_revision = "0040"
branch_labels = depends_on = None


def upgrade():
    # Old digests cannot prove that their originals were neither links nor
    # forwards. Retain them, but count only credits verified by the new reader.
    # Downgrade intentionally retains the column and any verified credits.
    if "credit_version" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("member_texts")}:
        op.add_column("member_texts", sa.Column("credit_version", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    pass
