"""Only a provider response may impose OpenRouter backoff; no live API calls."""
import sqlite3
import unittest
import requests

from job_tools.fit_pacing import provider_deadline, record_provider_error
from job_tools.fit_queue import DEFAULT_MODEL


class FitPacingTests(unittest.TestCase):
    def test_no_state_no_backoff(self):
        with sqlite3.connect(':memory:') as db:
            self.assertEqual(provider_deadline(db, DEFAULT_MODEL), 0)
            self.assertFalse(record_provider_error(db, DEFAULT_MODEL, ValueError('invalid grade')))
            self.assertEqual(db.execute('SELECT count(*) FROM sqlite_master').fetchone()[0], 0)

    @staticmethod
    def error(code, hint=None):
        response = requests.Response()
        response.status_code = code
        if hint is not None:
            response.headers['Retry-After'] = hint
        return requests.HTTPError('provider rejected request', response=response)

    def test_documented_statuses_and_header_formats(self):
        for code in (402, 429, 503):
            for hint, expected in (('60', 160), ('Thu, 01 Jan 1970 00:03:20 GMT', 200)):
                with self.subTest(code=code, hint=hint), sqlite3.connect(':memory:') as db:
                    self.assertTrue(record_provider_error(db, DEFAULT_MODEL, self.error(code, hint), now=100))
                    self.assertEqual(provider_deadline(db, DEFAULT_MODEL), expected)
                    self.assertEqual(provider_deadline(db, 'local-model'), 0)
                    self.assertEqual(provider_deadline(db, 'openrouter/other/model'), 0)
                    record_provider_error(db, DEFAULT_MODEL, self.error(code, '10'), now=100)
                    self.assertEqual(provider_deadline(db, DEFAULT_MODEL), expected)

    def test_missing_invalid_expired_hints_do_not_invent_delays(self):
        for hint in (None, '', 'invalid', '-1', '0', 'nan', 'inf', 'Thu, 01 Jan 1970 00:00:01 GMT'):
            with self.subTest(hint=hint), sqlite3.connect(':memory:') as db:
                self.assertTrue(record_provider_error(db, DEFAULT_MODEL, self.error(429, hint), now=100))
                self.assertEqual(provider_deadline(db, DEFAULT_MODEL), 0)

    def test_auth_credit_and_provider_errors_stop_without_fixed_pacing(self):
        for code in (401, 402, 403, 429, 503):
            with sqlite3.connect(':memory:') as db:
                self.assertTrue(record_provider_error(db, DEFAULT_MODEL, self.error(code), now=100))
                self.assertEqual(provider_deadline(db, DEFAULT_MODEL), 0)
        with sqlite3.connect(':memory:') as db:
            self.assertFalse(record_provider_error(db, 'local', self.error(429, '60'), now=100))
            self.assertFalse(record_provider_error(db, DEFAULT_MODEL, self.error(400, '60'), now=100))
