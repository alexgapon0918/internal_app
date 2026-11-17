# EXSTNGIMPL-259: allow second_mortgage / student_loan on soft_pull_entries.category

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0012_second_mortgage_fields"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE soft_pull_entries
                DROP CONSTRAINT IF EXISTS soft_pull_entries_category_check;

                ALTER TABLE soft_pull_entries
                ADD CONSTRAINT soft_pull_entries_category_check
                CHECK (category::text = ANY (ARRAY[
                    'mortgage'::text,
                    'second_mortgage'::text,
                    'heloc'::text,
                    'revolving'::text,
                    'installment'::text,
                    'auto_loan'::text,
                    'student_loan'::text
                ]));
            """,
            reverse_sql="""
                ALTER TABLE soft_pull_entries
                DROP CONSTRAINT IF EXISTS soft_pull_entries_category_check;

                ALTER TABLE soft_pull_entries
                ADD CONSTRAINT soft_pull_entries_category_check
                CHECK (category::text = ANY (ARRAY[
                    'mortgage'::text,
                    'heloc'::text,
                    'revolving'::text,
                    'installment'::text,
                    'auto_loan'::text
                ]));
            """,
        ),
    ]
