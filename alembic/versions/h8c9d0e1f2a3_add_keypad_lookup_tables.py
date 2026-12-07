"""add keypad lookup tables

Revision ID: h8c9d0e1f2a3
Revises: g7b8c9d0e1f2
Create Date: 2026-12-04 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'h8c9d0e1f2a3'
down_revision: Union[str, None] = 'g7b8c9d0e1f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'lookup_tables',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('code_length', sa.Integer, nullable=False, server_default='3'),
        sa.Column('tag_id', sa.String(36), sa.ForeignKey('tags.id', ondelete='SET NULL'), nullable=True),
        sa.Column('item_template', sa.Text, nullable=True),
        sa.Column('created_at', sa.DateTime, nullable=True),
        sa.Column('updated_at', sa.DateTime, nullable=True),
    )
    op.create_table(
        'lookup_entries',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('lookup_table_id', sa.String(36), sa.ForeignKey('lookup_tables.id', ondelete='CASCADE'), nullable=False),
        sa.Column('code', sa.String(10), nullable=False),
        sa.Column('label', sa.String(255), nullable=True),
        sa.Column('asset_id', sa.String(36), sa.ForeignKey('assets.id', ondelete='SET NULL'), nullable=True),
        sa.Column('playlist_id', sa.String(36), sa.ForeignKey('playlists.id', ondelete='SET NULL'), nullable=True),
        sa.Column('is_enabled', sa.Boolean, server_default='1'),
        sa.Column('created_at', sa.DateTime, nullable=True),
        sa.UniqueConstraint('lookup_table_id', 'code', name='uq_lookup_entry_table_code'),
    )
    op.create_table(
        'keypad_widgets',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('device_id', sa.String(36), sa.ForeignKey('devices.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('lookup_table_id', sa.String(36), sa.ForeignKey('lookup_tables.id', ondelete='SET NULL'), nullable=True),
        sa.Column('config', sa.Text, nullable=True),
        sa.Column('is_active', sa.Boolean, server_default='1'),
        sa.Column('created_at', sa.DateTime, nullable=True),
        sa.Column('updated_at', sa.DateTime, nullable=True),
    )


def downgrade() -> None:
    op.drop_table('keypad_widgets')
    op.drop_table('lookup_entries')
    op.drop_table('lookup_tables')
