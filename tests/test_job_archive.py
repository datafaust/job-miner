"""Closed-job cleanup, retention, restore, and browser controls."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_tools import availability, job_history
from job_tools.job_archive import archive_closed_jobs, restore_job
from job_miner.cli import check_jobs
from job_miner.web.app import app, confirmation_signer


class JobArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patcher = patch.object(job_history, 'HISTORY_DB_PATH', Path(temp.name) / 'history.sqlite3')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app.test_client()

    def save(self, name, status='closed', favorite=0, applied=None, hidden=None):
        url = f'https://example.com/{name}'
        job_history.record_processed(url, '/nonexistent/posting.txt')
        key = job_history.job_key(url)
        with job_history._database() as db:
            db.execute('UPDATE processed_jobs SET is_favorite=?, applied_on=?, hidden_at=? WHERE job_key=?',
                       (favorite, applied, hidden, key))
            db.execute('INSERT INTO prospective_jobs (job_key,job_title,remote_status,location) VALUES (?,?,?,?)',
                       (key, name, 'remote', 'New York, NY'))
        if status:
            availability.record_check(key, status, 'test evidence')
        return key

    def test_cleanup_only_archives_unprotected_confirmed_closures(self):
        closed = self.save('Closed role')
        for status in ('open', 'possibly_closed', 'unknown', None):
            self.save(str(status), status)
        self.save('Favorite role', favorite=1)
        self.save('Applied role', applied='2026-11-01')
        self.save('Hidden role', hidden='2026-11-01')
        self.assertEqual(archive_closed_jobs(), 1)
        self.assertEqual(archive_closed_jobs(), 0)
        with job_history._database() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM processed_jobs').fetchone()[0], 8)
            self.assertEqual(db.execute('SELECT job_key FROM processed_jobs WHERE closed_archived_at IS NOT NULL').fetchall(), [(closed,)])
        self.assertTrue(job_history.is_processed('https://example.com/Closed role'))
        # Archiving doesn't stop future availability checks.
        self.assertIn(closed, [j['job_key'] for j in availability.saved_jobs()])

    def test_restore_survives_cleanup_until_open_again(self):
        key = self.save('Restorable role')
        archive_closed_jobs()
        self.assertTrue(restore_job(key))
        self.assertFalse(restore_job(key))
        availability.record_check(key, 'closed', 'still closed')
        self.assertEqual(archive_closed_jobs(), 0)
        availability.record_check(key, 'open', 'reopened')
        availability.record_check(key, 'closed', 'closed again')
        self.assertEqual(archive_closed_jobs(), 1)

    def test_cli_archives_after_audit(self):
        with patch.object(check_jobs, 'audit', return_value={'closed': 1}) as audit, \
                patch.object(check_jobs, 'archive_closed_jobs', return_value=1) as cleanup, \
                patch('builtins.print'):
            check_jobs.main(['--force'])
        audit.assert_called_once_with(force=True, pages=True)
        cleanup.assert_called_once_with()

    def test_cleanup_archive_view_and_restore_require_tokens(self):
        key = self.save('Archived example')
        self.save('Protected favorite', favorite=1)
        self.assertEqual(self.client.post('/jobs/cleanup-closed').status_code, 400)
        wrong = confirmation_signer.dumps({'archive_closed': False})
        self.assertEqual(self.client.post('/jobs/cleanup-closed', data={'token': wrong}).status_code, 400)
        before = self.client.get('/')
        self.assertIn(b'Show archived', before.data)
        self.assertIn(b'Clean up closed jobs', before.data)
        token = confirmation_signer.dumps({'archive_closed': True})
        response = self.client.post('/jobs/cleanup-closed', data={'token': token}, follow_redirects=True)
        self.assertIn(b'Archived 1 closed jobs', response.data)
        self.assertNotIn(b'Archived example', response.data)
        self.assertIn(b'Protected favorite', response.data)
        archive = self.client.get('/?archive=1')
        self.assertIn(b'Archived example', archive.data)
        self.assertNotIn(b'Protected favorite', archive.data)
        self.assertIn(b'name="archive" value="1"', archive.data)
        self.assertIn(b'archive=1', archive.data)
        with patch('job_miner.web.app._available_models', return_value=([], None)):
            detail = self.client.get(f'/jobs/{key}?archive=1')
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b'archive=1', detail.data)
        self.assertEqual(self.client.post(f'/jobs/{key}/restore').status_code, 400)
        other = confirmation_signer.dumps({'restore_job': 'other'})
        self.assertEqual(self.client.post(f'/jobs/{key}/restore', data={'token': other}).status_code, 400)
        restore = confirmation_signer.dumps({'restore_job': key})
        response = self.client.post(f'/jobs/{key}/restore', data={'token': restore}, follow_redirects=True)
        self.assertIn(b'Job restored', response.data)
        self.assertNotIn(b'Archived example', response.data)
        self.assertIn(b'Archived example', self.client.get('/').data)
        self.assertEqual(archive_closed_jobs(), 0)

    def test_archived_view_pagination_and_filters_keep_context(self):
        for i in range(26):
            self.save(f'Archived role {i:02}')
        archive_closed_jobs()
        page = self.client.get('/?archive=1&sort=title&order=asc')
        self.assertIn(b'26 results', page.data)
        self.assertIn(b'Page 1 of 2', page.data)
        self.assertIn(b'archive=1', page.data)
        next_page = self.client.get('/?archive=1&sort=title&order=asc&page=2')
        self.assertIn(b'Archived role 25', next_page.data)
        self.assertIn(b'1 result', self.client.get('/?archive=1&q=25').data)
        self.assertIn(b'0 results', self.client.get('/').data)
