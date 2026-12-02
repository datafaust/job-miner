"""The shared location policy filters lists while retaining saved detail pages."""
import unittest
from unittest.mock import patch

from tests import test_job_web
from job_miner.web import app as web


class LocationDisplayTests(unittest.TestCase):
    setUp = test_job_web.JobWebTests.setUp
    save_idealist = test_job_web.JobWebTests.save_idealist

    def test_kuala_lumpur_address_is_excluded_without_losing_saved_job(self):
        from job_tools import job_history
        key = self.save_idealist('malaysia', 'Excluded Malaysia role')
        with job_history._database() as db:
            db.execute('UPDATE prospective_jobs SET location=? WHERE job_key=?',
                       ('Kuala Lumpur, Kuala Lumpur, Wilayah Persekutuan Kuala Lumpur, Malaysia', key))
        self.save_idealist('newyork', 'Kept New York role')
        for url in ('/', '/?remote=remote', '/?q=Excluded'):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(b'Excluded Malaysia role', response.data)
        self.assertIn(b'Kept New York role', self.client.get('/').data)
        with patch.object(web, '_available_models', return_value=(['model'], None)):
            self.assertEqual(self.client.get(f'/jobs/{key}').status_code, 200)
        with job_history._database() as db:
            self.assertIsNone(db.execute('SELECT hidden_at FROM processed_jobs WHERE job_key=?', (key,)).fetchone()[0])
