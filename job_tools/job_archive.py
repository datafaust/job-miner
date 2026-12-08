"""Reversible cleanup of confirmed closed jobs; history and files are retained."""

from job_tools import job_history


def archive_closed_jobs():
    """Archive confirmed closures, except favorites, applications and restores."""
    with job_history._database() as db:
        result = db.execute("""UPDATE processed_jobs
            SET closed_archived_at = CURRENT_TIMESTAMP
            WHERE hidden_at IS NULL AND closed_archived_at IS NULL
              AND is_favorite = 0 AND applied_on IS NULL AND keep_closed_visible = 0
              AND job_key IN (SELECT job_key FROM job_availability WHERE availability = 'closed')""")
        return result.rowcount


def restore_job(key):
    """Keep a restored closure visible until it is observed open again."""
    with job_history._database() as db:
        result = db.execute("""UPDATE processed_jobs
            SET closed_archived_at = NULL, keep_closed_visible = 1
            WHERE job_key = ? AND closed_archived_at IS NOT NULL""", (key,))
        return result.rowcount > 0
