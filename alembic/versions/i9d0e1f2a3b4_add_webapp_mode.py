"""add webapp mode

Revision ID: i9d0e1f2a3b4
Revises: h8c9d0e1f2a3
Create Date: 2026-12-15 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'i9d0e1f2a3b4'
down_revision: Union[str, None] = 'h8c9d0e1f2a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('devices') as batch_op:
        batch_op.add_column(
            sa.Column('mode', sa.String(10), nullable=False, server_default='playlist')
        )
        batch_op.add_column(
            sa.Column('webapp_asset_id', sa.String(36), nullable=True)
        )
        batch_op.create_foreign_key(
            'fk_devices_webapp_asset_id', 'assets',
            ['webapp_asset_id'], ['id'],
            ondelete='SET NULL',
        )

    with op.batch_alter_table('assets') as batch_op:
        batch_op.add_column(
            sa.Column('webapp_manifest', sa.Text, nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table('assets') as batch_op:
        batch_op.drop_column('webapp_manifest')

    with op.batch_alter_table('devices') as batch_op:
        batch_op.drop_constraint('fk_devices_webapp_asset_id', type_='foreignkey')
        batch_op.drop_column('webapp_asset_id')
        batch_op.drop_column('mode')
