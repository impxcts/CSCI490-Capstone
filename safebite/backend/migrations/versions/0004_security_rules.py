"""database rules that block bad data (a second layer behind app.py's checks)

Revision ID: 0004_security_rules
Revises: 0003_product_categories
Create Date: 2026-11-17

app.py already checks everything people send in. These CHECK rules make the
database itself refuse bad data too, so even if a bug (or an attack) gets
something past the Python code, it still can't be saved.

    users     email has to be lowercase and at most 254 characters
    scans     barcode has to be 6 to 14 numbers
    products  barcode has to be 6 to 14 numbers
    triggers  name has to be 2 to 60 characters
"""
import re

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic
revision = "0004_security_rules"
down_revision = "0003_product_categories"
branch_labels = None
depends_on = None

VALID_BARCODE = re.compile(r"^[0-9]{6,14}$")


def barcode_rule(dialect_name):
    """The "6 to 14 numbers" rule, written the way each database understands it."""
    length_rule = "length(barcode) BETWEEN 6 AND 14"
    if dialect_name == "postgresql":
        # ~ means "matches this pattern" in PostgreSQL
        return f"{length_rule} AND barcode ~ '^[0-9]+$'"
    if dialect_name == "sqlite":
        # SQLite (used by the tests) doesn't have ~, but GLOB does the same job here
        return f"{length_rule} AND barcode NOT GLOB '*[^0-9]*'"
    return length_rule


def delete_junk_barcodes(table_name, key_column):
    """Old versions saved any barcode, so clear out the ones the new rule won't allow.

    These are junk anyway (like "999" or a QR code), since real food barcodes
    are always 6 to 14 numbers. We check them in Python so it works the same on
    every database.
    """
    connection = op.get_bind()
    rows = connection.execute(sa.text(f"SELECT {key_column}, barcode FROM {table_name}")).all()
    junk_keys = [row[0] for row in rows if not VALID_BARCODE.match(row[1] or "")]
    for junk_key in junk_keys:
        # :key is a placeholder, so the value goes in as data, never as SQL
        connection.execute(
            sa.text(f"DELETE FROM {table_name} WHERE {key_column} = :key"), {"key": junk_key}
        )


def upgrade():
    dialect_name = op.get_bind().dialect.name

    delete_junk_barcodes("scans", "id")
    delete_junk_barcodes("products", "barcode")

    with op.batch_alter_table("users") as batch_op:
        batch_op.create_check_constraint("email_is_lowercase", "email = lower(email)")
        batch_op.create_check_constraint("email_not_too_long", "length(email) <= 254")

    with op.batch_alter_table("scans") as batch_op:
        batch_op.create_check_constraint("scan_barcode_is_valid", barcode_rule(dialect_name))

    with op.batch_alter_table("products") as batch_op:
        batch_op.create_check_constraint("product_barcode_is_valid", barcode_rule(dialect_name))

    with op.batch_alter_table("triggers") as batch_op:
        batch_op.create_check_constraint("trigger_name_length", "length(name) BETWEEN 2 AND 60")


def downgrade():
    with op.batch_alter_table("triggers") as batch_op:
        batch_op.drop_constraint("trigger_name_length", type_="check")
    with op.batch_alter_table("products") as batch_op:
        batch_op.drop_constraint("product_barcode_is_valid", type_="check")
    with op.batch_alter_table("scans") as batch_op:
        batch_op.drop_constraint("scan_barcode_is_valid", type_="check")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint("email_not_too_long", type_="check")
        batch_op.drop_constraint("email_is_lowercase", type_="check")
