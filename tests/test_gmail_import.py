"""Exercise parsing, conservative matching, and restart safety without Gmail calls."""
import base64
from datetime import datetime, timezone
from email.message import EmailMessage
import sqlite3
import unittest
from unittest.mock import Mock, patch

from job_tools.gmail_import import GmailRequests, classify, decode_message, ensure_tables, import_messages, match_job, newest_text

NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)


def message(key='m1', body='We will not be moving forward with your application.', subject='Acme Data Analyst application', html=False):
    mail = EmailMessage()
    mail['From'] = 'Recruiting <jobs@acme.example>'
    mail['Subject'] = subject
    mail.set_content(body, subtype='html' if html else 'plain')
    return dict(id=key, threadId='thread1', internalDate=str(int(NOW.timestamp() * 1000)), raw=base64.urlsafe_b64encode(mail.as_bytes()).decode(), labelIds=['INBOX'])


class FakeGmail:
    def __init__(self, messages, fail=None):
        self.data = {m['id']: m for m in messages}
        self.fail = fail
        self.calls = []

    def users(self):
        return self

    def messages(self):
        return self

    def getProfile(self, **kwargs):
        return self.response({'emailAddress': 'Me@Example.com'})

    @staticmethod
    def response(value):
        class Response:
            def execute(self):
                return value
        return Response()

    def list(self, **kwargs):
        self.calls.append(kwargs)
        ids = list(self.data)
        page = int(kwargs.get('pageToken') or 0)
        result = {'messages': [{'id': ids[page]}]} if page < len(ids) else {}
        if page + 1 < len(ids):
            result['nextPageToken'] = str(page + 1)
        return self.response(result)

    def get(self, **kwargs):
        if kwargs['id'] == self.fail:
            raise RuntimeError('network failure')
        return self.response(self.data[kwargs['id']])


class GmailImportTests(unittest.TestCase):
    def setUp(self):
        sleep = patch('job_tools.gmail_import.time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)
        self.db = sqlite3.connect(':memory:')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('CREATE TABLE processed_jobs(job_key TEXT PRIMARY KEY, url TEXT, applied_on TEXT)')
        self.db.execute('CREATE TABLE prospective_jobs(job_key TEXT PRIMARY KEY, company TEXT, job_title TEXT)')
        self.db.execute("INSERT INTO processed_jobs VALUES ('j1', 'https://jobs.example/123', '2026-12-01')")
        self.db.execute("INSERT INTO prospective_jobs VALUES ('j1', 'Acme', 'Data Analyst')")
        self.db.commit()
        self.jobs = [dict(job_key='j1', url='https://jobs.example/123', applied_on='2026-12-01', company='Acme', job_title='Data Analyst')]
        self.addCleanup(self.db.close)

    def test_classification_and_quoted_history(self):
        for body, expected in (
            ('We will not be moving forward with your application.', 'rejected'),
            ('We will not move forward with your application.', 'rejected'),
            ('We are pleased to offer you the position.', 'offer'),
            ('Please send your availability for an interview.', 'interview'),
            ('Thank you for applying.', 'acknowledgment'),
            ('We are reviewing your application.', 'unknown'),
        ):
            with self.subTest(body=body):
                self.assertEqual(classify(dict(subject='', body_text=body))[0], expected)
        event = decode_message(message(body='Thank you for applying.\n\nOn Monday Recruiter wrote:\nWe will not be moving forward.'))
        self.assertEqual(classify(event)[0], 'acknowledgment')
        self.assertNotIn('declined', newest_text('Hello\n> declined'))

    def test_html_mime_and_unicode(self):
        event = decode_message(message(body='<style>unfortunately</style><p>Thank you for applying.</p><p>On Monday Bob wrote:</p><div>We regret to inform you</div>', subject='Acme résumé', html=True))
        self.assertEqual(event['subject'], 'Acme résumé')
        self.assertEqual(classify(event)[0], 'acknowledgment')
        event = decode_message(message(body='<p>Update on your application: <a href="https://jobs.example/123">view job</a></p>', html=True))
        self.assertEqual(match_job(event, self.jobs), ('j1', 'url'))
        event = decode_message(message(body='<a href>Missing URL</a><p>Thank you for applying.</p>', html=True))
        self.assertEqual(classify(event)[0], 'acknowledgment')

    def test_unclear_and_mixed_outcomes_need_review(self):
        self.assertTrue(classify(dict(subject='', body_text='Unfortunately we have a scheduling delay.'))[2])
        kind, _, review = classify(dict(subject='', body_text='We are not moving forward. Please schedule an interview.'))
        self.assertEqual(kind, 'unknown')
        self.assertTrue(review)

    def test_matching_does_not_guess_company_only_or_multiple_jobs(self):
        event = dict(subject='Acme update', sender='Recruiter', body_text='Thank you for your application.')
        self.assertIsNone(match_job(event, self.jobs)[0])
        event['subject'] = 'Acme Data Analyst'
        self.assertEqual(match_job(event, self.jobs), ('j1', 'company_title'))
        duplicate = dict(self.jobs[0], job_key='j2')
        self.assertEqual(match_job(event, self.jobs + [duplicate]), (None, 'ambiguous'))
        self.assertEqual(match_job(event, self.jobs, ['j1']), ('j1', 'thread'))
        event['subject'] = 'Application update'
        event['body_text'] = 'https://jobs.example/1234'
        self.assertIsNone(match_job(event, self.jobs)[0])
        event['body_text'] = 'https://jobs.example/123'
        self.assertEqual(match_job(event, self.jobs), ('j1', 'url'))

    def test_pagination_dedup_and_cursor(self):
        service = FakeGmail([message(), message('m2', 'Thank you for applying.')])
        result = import_messages(service, self.db, now=NOW)
        self.assertEqual(result['captured'], 2)
        self.assertEqual(len(service.calls), 2)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM application_events').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT job_key, event_type, needs_review FROM application_events WHERE message_id="m1"').fetchone()[:], ('j1', 'rejected', 0))
        result = import_messages(service, self.db, now=NOW)
        self.assertEqual(result['duplicates'], 2)
        self.assertEqual(result['captured'], 0)
        self.assertEqual(result['since'], '2026-12-14T00:00:00+00:00')
        self.assertIn('-in:sent', service.calls[-1]['q'])
        self.assertEqual(self.db.execute('SELECT applied_on FROM processed_jobs').fetchone()[0], '2026-12-01')

    def test_failure_preserves_events_without_advancing_cursor(self):
        ensure_tables(self.db)
        self.db.execute("INSERT INTO gmail_import_state VALUES ('me@example.com', '2026-12-10T00:00:00+00:00')")
        self.db.commit()
        service = FakeGmail([message(), message('m2')], fail='m2')
        with self.assertRaisesRegex(RuntimeError, 'network failure'):
            import_messages(service, self.db, now=NOW)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM application_events').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT last_success_at FROM gmail_import_state').fetchone()[0], '2026-12-10T00:00:00+00:00')
        service.fail = None
        result = import_messages(service, self.db, now=NOW)
        self.assertEqual(result['duplicates'], 1)
        self.assertEqual(result['captured'], 1)

    def test_dry_run_does_not_create_tables_or_rows(self):
        before = self.db.total_changes
        result = import_messages(FakeGmail([message()]), self.db, dry_run=True, now=NOW)
        self.assertEqual(result['captured'], 1)
        self.assertEqual(self.db.total_changes, before)
        self.assertIsNone(self.db.execute("SELECT name FROM sqlite_master WHERE name='application_events'").fetchone())

    def test_unmatched_is_retained_and_noise_ignored(self):
        service = FakeGmail([message(subject='Other Corp application'), message('m2', 'Here is a sale!', 'Shopping'), message('m3', 'Unfortunately we cannot continue.', 'Acme update')])
        result = import_messages(service, self.db, now=NOW)
        self.assertEqual(result['captured'], 2)
        self.assertEqual(result['needs_review'], 2)
        self.assertEqual(result['ignored'], 1)
        self.assertTrue(all(r[0] is None for r in self.db.execute('SELECT job_key FROM application_events')))

    def test_sent_messages_are_not_imported(self):
        sent = message()
        sent['labelIds'] = ['SENT']
        result = import_messages(FakeGmail([sent]), self.db, now=NOW)
        self.assertEqual(result['captured'], 0)

    def test_mailbox_scoped_dedup_and_explicit_backfill(self):
        service = FakeGmail([message()])
        import_messages(service, self.db, now=NOW)
        self.db.execute("UPDATE application_events SET mailbox='other@example.com'")
        self.db.commit()
        since = datetime(2026, 1, 1, tzinfo=timezone.utc)
        result = import_messages(service, self.db, now=NOW, since=since)
        self.assertEqual(result['captured'], 1)
        self.assertEqual(result['since'], since.isoformat())


class GmailRequestsTests(unittest.TestCase):
    def setUp(self):
        self.elapsed = 0
        for target, kwargs in (
            ('time.monotonic', {'side_effect': lambda: self.elapsed}),
            ('time.sleep', {'side_effect': self.advance}),
            ('random.uniform', {'return_value': 0}),
            ('sys.stderr', {}),
        ):
            mock = patch('job_tools.gmail_import.' + target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def advance(self, seconds):
        self.elapsed += seconds

    @staticmethod
    def error(status=403, reason='rateLimitExceeded', retry_after=None):
        import json
        import httplib2
        from googleapiclient.errors import HttpError
        headers = {'status': str(status)}
        if retry_after is not None:
            headers['retry-after'] = retry_after
        return HttpError(httplib2.Response(headers), json.dumps({
            'error': {'message': 'API error', 'errors': [{'reason': reason}]}
        }).encode())

    def test_successful_requests_are_paced(self):
        execute = GmailRequests()
        request = Mock()
        for _ in range(3):
            execute(request)
        self.assertEqual(self.elapsed, 2)

    def test_quota_and_temporary_server_errors_retry_same_request(self):
        for status, reason in ((403, 'rateLimitExceeded'), (403, 'userRateLimitExceeded'), (429, ''), (503, 'backendError')):
            with self.subTest(status=status, reason=reason):
                self.elapsed = 0
                request = Mock()
                request.execute.side_effect = [self.error(status, reason), self.error(status, reason), {'ok': True}]
                self.assertEqual(GmailRequests()(request), {'ok': True})
                self.assertEqual(request.execute.call_count, 3)
                self.assertEqual(self.elapsed, 6)

    def test_retry_after_seconds_and_http_date_are_respected(self):
        from email.utils import format_datetime
        from datetime import timedelta
        for hint in ('45', format_datetime(datetime.now(timezone.utc) + timedelta(seconds=46)), 'invalid'):
            with self.subTest(hint=hint):
                self.elapsed = 0
                request = Mock()
                request.execute.side_effect = [self.error(retry_after=hint), {'ok': True}]
                GmailRequests()(request)
                self.assertGreaterEqual(self.elapsed, 44 if hint != 'invalid' else 2)

    def test_permission_and_daily_quota_failures_do_not_retry(self):
        for status, reason in ((401, 'authError'), (403, 'accessNotConfigured'), (403, 'dailyLimitExceeded')):
            with self.subTest(reason=reason):
                request = Mock()
                error = self.error(status, reason)
                request.execute.side_effect = error
                with self.assertRaises(type(error)):
                    GmailRequests()(request)
                self.assertEqual(request.execute.call_count, 1)

    def test_retries_are_bounded(self):
        request = Mock()
        error = self.error()
        request.execute.side_effect = error
        with self.assertRaises(type(error)):
            GmailRequests()(request)
        self.assertEqual(request.execute.call_count, 8)
        self.assertEqual(self.elapsed, 182)


if __name__ == '__main__':
    unittest.main()
