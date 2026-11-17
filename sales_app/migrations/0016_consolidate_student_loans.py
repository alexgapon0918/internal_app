# Student loans are not consolidated unless a rep opts in.
# financial_status is managed = False, so the column is added with raw SQL
# (same approach as 0012_second_mortgage_fields).

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0015_softpull_subcategory"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE financial_status
                ADD COLUMN IF NOT EXISTS consolidate_student_loans
                    BOOLEAN NOT NULL DEFAULT FALSE;
            """,
            reverse_sql="""
                ALTER TABLE financial_status
                DROP COLUMN IF EXISTS consolidate_student_loans;
            """,
        ),
    ]
