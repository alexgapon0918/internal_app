"""Refuse UPDATE and DELETE on pipeline_stage_events in the database (GV-03).

The model already refuses them through the ORM. This covers every other
client -- a psql session, another service, a raw cursor -- so the log the
stage is derived from cannot be rewritten after the fact. TRUNCATE is not
covered, which keeps test teardown working; nothing in the app truncates.
"""

from django.db import migrations

FORWARD = """
CREATE OR REPLACE FUNCTION pipeline_stage_events_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'pipeline_stage_events is append-only (% refused)', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE TRIGGER pipeline_stage_events_append_only
BEFORE UPDATE OR DELETE ON pipeline_stage_events
FOR EACH ROW EXECUTE FUNCTION pipeline_stage_events_append_only();
"""

REVERSE = """
DROP TRIGGER IF EXISTS pipeline_stage_events_append_only ON pipeline_stage_events;
DROP FUNCTION IF EXISTS pipeline_stage_events_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("pipeline_core", "0001_initial")]

    operations = [migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE)]
