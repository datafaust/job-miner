"""Verify application history is counted independently of job-list filters."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_miner.web.app import app
from job_tools import job_history


class DashboardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        database = patch.object(job_history, 'HISTORY_DB_PATH', Path(temporary.name) / 'history.sqlite3')
        database.start()
        self.addCleanup(database.stop)
        self.client = app.test_client()

    def save(self, name, applied_on=None, hidden=False, archived=False):
        url = f'https://example.org/{name}'
        job_history.record_processed(url, 'unused.txt')
        key = job_history.job_key(url)
        with job_history._database() as db:
            db.execute('''UPDATE processed_jobs SET applied_on=?, hidden_at=?, closed_archived_at=?
                WHERE job_key=?''', (applied_on, '2026-12-01' if hidden else None,
                                     '2026-12-01' if archived else None, key))
        return key

    def test_empty_history_and_navigation(self):
        self.save('unapplied')
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'No applications recorded yet.', response.data)
        self.assertIn(b'0 applications recorded.', response.data)
        self.assertIn(b'href="/dashboard" aria-current="page"', response.data)
        self.assertNotIn(b'<li class="application-row">', response.data)

    def test_daily_counts_include_hidden_and_archived_jobs_in_date_order(self):
        self.save('later', '2026-12-02')
        self.save('hidden', '2026-12-01', hidden=True)
        self.save('archived', '2026-12-01', archived=True)
        self.save('unapplied')
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('3 applications recorded.', page)
        self.assertEqual(page.count('<li class="application-row">'), 2)
        self.assertLess(page.index('datetime="2026-12-01"'), page.index('datetime="2026-12-02"'))
        self.assertIn('height: 100.0%', page)
        self.assertIn('height: 50.0%', page)
        self.assertIn('>2<span class="visually-hidden"> applications', page)
        self.assertIn('>1<span class="visually-hidden"> application', page)

    def test_clearing_application_removes_it_from_history(self):
        key = self.save('applied', '2026-12-02')
        self.assertIn(b'1 application recorded.', self.client.get('/dashboard').data)
        with job_history._database() as db:
            db.execute('UPDATE processed_jobs SET applied_on=NULL WHERE job_key=?', (key,))
        self.assertIn(b'No applications recorded yet.', self.client.get('/dashboard').data)
