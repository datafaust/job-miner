"""Application counts from the dates recorded on saved jobs."""
from flask import render_template

from job_tools import job_history


def register(app):
    @app.get('/dashboard')
    def dashboard():
        with job_history._database() as connection:
            counts = connection.execute('''SELECT applied_on, COUNT(*) FROM processed_jobs
                WHERE applied_on IS NOT NULL GROUP BY applied_on ORDER BY applied_on''').fetchall()
        return render_template('dashboard.html', counts=counts,
                               maximum=max((count for _, count in counts), default=1),
                               total=sum(count for _, count in counts))
