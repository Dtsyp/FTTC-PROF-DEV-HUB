"""Record annual meetings and give their author an individual reading grant."""
from alembic import op

revision = "0008_pilot_meetings"
down_revision = "0007_catalog_participation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # #31 did not record a date, author, agreements or plan. Preserve those NULLs.
    op.execute("""
        ALTER TABLE hub.meetings
            ADD COLUMN meeting_date date,
            ADD COLUMN plan_id uuid,
            ADD COLUMN author_id uuid REFERENCES hub.profiles,
            ADD COLUMN agreements text,
            ADD COLUMN request_id uuid,
            ADD FOREIGN KEY (plan_id, employee_id) REFERENCES hub.plans (id, owner_id),
            ADD UNIQUE (author_id, request_id),
            ADD CHECK (num_nonnulls(meeting_date, plan_id, author_id, agreements, request_id) IN (0, 5)),
            ADD CHECK (request_id IS NULL OR (
                length(trim(agreements)) BETWEEN 1 AND 4000
                AND length(trim(staff_comment)) BETWEEN 1 AND 4000))
    """)
    op.execute("CREATE INDEX ON hub.meetings (employee_id)")
    # The app may wait for a transfer, but cannot update or delete supervision.
    op.execute("""
        CREATE FUNCTION hub.lock_meeting_assignment(employee uuid, supervisor uuid)
        RETURNS uuid LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT employee_id FROM hub.supervision
            WHERE employee_id = employee AND supervisor_id = supervisor FOR SHARE
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION hub.lock_meeting_assignment(uuid, uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION hub.lock_meeting_assignment(uuid, uuid) TO fttc_app")
    # The app never has INSERT on the grants table. Replays do not fire this trigger.
    op.execute("""
        CREATE FUNCTION hub.grant_meeting_author() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            INSERT INTO hub.meeting_comment_readers (reader_id, meeting_id)
            VALUES (NEW.author_id, NEW.id);
            RETURN NEW;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION hub.grant_meeting_author() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER grant_meeting_author AFTER INSERT ON hub.meetings
        FOR EACH ROW WHEN (NEW.author_id IS NOT NULL)
        EXECUTE FUNCTION hub.grant_meeting_author()
    """)
    op.execute("""
        GRANT INSERT (employee_id, plan_id, author_id, meeting_date, agreements, staff_comment, request_id)
        ON hub.meetings TO fttc_app
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE hub.meetings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM hub.meetings WHERE request_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard meeting history';
            END IF;
        END $$
    """)
    op.execute("DROP TRIGGER grant_meeting_author ON hub.meetings")
    op.execute("DROP FUNCTION hub.grant_meeting_author(), hub.lock_meeting_assignment(uuid, uuid)")
    op.execute("DROP INDEX hub.meetings_employee_id_idx")
    op.execute("REVOKE INSERT (employee_id, staff_comment) ON hub.meetings FROM fttc_app")
    op.execute("""
        ALTER TABLE hub.meetings DROP COLUMN meeting_date, DROP COLUMN plan_id,
            DROP COLUMN author_id, DROP COLUMN agreements, DROP COLUMN request_id
    """)
