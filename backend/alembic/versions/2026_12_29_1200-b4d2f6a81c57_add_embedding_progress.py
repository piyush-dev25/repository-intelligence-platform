"""add embedding progress

Revision ID: b4d2f6a81c57
Revises: 7c1e5a9d3b42
Create Date: 2026-12-29 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b4d2f6a81c57'
down_revision: Union[str, Sequence[str], None] = '7c1e5a9d3b42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # What was last stored in Qdrant for a file (task 6.2b). NULL = not stored.
    op.add_column('file_knowledge', sa.Column('embedded_key', sa.String(length=64), nullable=True))
    # server_default fills the rows that already exist.
    op.add_column('repositories', sa.Column('embedded_file_count', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('repositories', 'embedded_file_count')
    op.drop_column('file_knowledge', 'embedded_key')
