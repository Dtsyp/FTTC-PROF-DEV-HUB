"""Portfolio owns the next-year draft. A delivery references an immutable release."""
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .scope import SessionQuery

TransferStatus = Literal["not_requested", "pending", "applied", "offered", "conflict", "error"]


def deliver(query: SessionQuery, release: UUID):
    """Caller holds the meeting lock and has checked live authority and release."""
    conn = query.connection
    params = {"release": release}
    row = conn.execute(text("""
        SELECT r.employee_id, r.target_year, p.start_year, x.status
        FROM hub.plan_deliveries x JOIN hub.outcome_releases r ON r.id = x.release_id
        JOIN hub.meetings m ON m.id = r.meeting_id
        JOIN hub.plans p ON p.id = m.plan_id AND p.owner_id = r.employee_id
        JOIN hub.outcome_drafts d ON (d.meeting_id,d.version) = (r.meeting_id,r.version)
        WHERE x.release_id = :release AND EXISTS (
            SELECT FROM unnest(r.selected) pos WHERE d.lines->pos->>'kind' = 'recommendation'
            AND NOT EXISTS (SELECT FROM hub.outcome_changes c
                WHERE c.release_id = r.id AND c.line = pos AND c.field IS NULL)
        )
        FOR UPDATE OF x
    """), params).mappings().one_or_none()
    if not row or row["status"] not in ("pending", "error"):
        return
    year = row["target_year"]
    draft, state = None, "conflict"
    if row["start_year"] is not None and year == row["start_year"] + 1:
        params.update(owner=row["employee_id"], year=year)
        try:
            # Keep the publication and a retryable request if draft creation fails.
            with conn.begin_nested():
                conn.execute(text("""
                    INSERT INTO hub.plan_drafts (owner_id, start_year) VALUES (:owner, :year)
                    ON CONFLICT (owner_id, start_year) DO NOTHING
                """), params)
                draft, existing = conn.execute(text("""
                    SELECT d.id, d.revision > 0 OR p.id IS NOT NULL
                    FROM hub.plan_drafts d LEFT JOIN hub.plans p USING (owner_id, start_year)
                    WHERE d.owner_id = :owner AND d.start_year = :year
                """), params).one()
                state = "offered" if existing else "applied"
        except SQLAlchemyError:
            draft, state = None, "error"
    conn.execute(text("""
        UPDATE hub.plan_deliveries SET draft_id = :draft, status = :state WHERE release_id = :release
    """), dict(params, draft=draft, state=state))
