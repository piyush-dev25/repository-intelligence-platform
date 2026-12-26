"""add file dependencies

Revision ID: 7c1e5a9d3b42
Revises: 0283373c91ad
Create Date: 2026-12-06 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c1e5a9d3b42'
down_revision: Union[str, Sequence[str], None] = '0283373c91ad'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Edges of the dependency graph (task 5.4). Every FK cascades, so
    # deleting a file or a repo removes its edges automatically.
    op.create_table('file_dependencies',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('repository_id', sa.Integer(), nullable=False),
    sa.Column('source_file_id', sa.Integer(), nullable=False),
    sa.Column('target_file_id', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('external_name', sa.String(length=512), nullable=True),
    sa.Column('raw_module', sa.String(length=2048), nullable=False),
    sa.Column('line', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['repository_id'], ['repositories.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_file_id'], ['repository_files.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['target_file_id'], ['repository_files.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_file_dependencies_id'), 'file_dependencies', ['id'], unique=False)
    op.create_index(op.f('ix_file_dependencies_repository_id'), 'file_dependencies', ['repository_id'], unique=False)
    op.create_index(op.f('ix_file_dependencies_source_file_id'), 'file_dependencies', ['source_file_id'], unique=False)
    op.create_index(op.f('ix_file_dependencies_target_file_id'), 'file_dependencies', ['target_file_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_file_dependencies_target_file_id'), table_name='file_dependencies')
    op.drop_index(op.f('ix_file_dependencies_source_file_id'), table_name='file_dependencies')
    op.drop_index(op.f('ix_file_dependencies_repository_id'), table_name='file_dependencies')
    op.drop_index(op.f('ix_file_dependencies_id'), table_name='file_dependencies')
    op.drop_table('file_dependencies')
