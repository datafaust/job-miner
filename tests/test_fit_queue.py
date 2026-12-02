"""Queue policy regression tests; synthetic postings, no inference or network."""
import hashlib
import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from job_miner.cli import grade, grade_batch
from job_tools import fit_queue, job_history
from job_tools.workflow_config import load_workflow_limits, CONFIG_PATH
from tests import test_fit_grader


class FitQueueTests(unittest.TestCase):
    setUp = test_fit_grader.FitGraderTests.setUp
    save = test_fit_grader.FitGraderTests.save
    model_grade = staticmethod(test_fit_grader.FitGraderTests.model_grade)
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)

    def inspect(self, **kwargs):
        with job_history._database() as db:
            return fit_queue.inspect_queue(db, model=fit_queue.DEFAULT_MODEL,
                inventory_hash=hashlib.sha256(grade.INVENTORY_PATH.read_bytes()).hexdigest(),
                prompt_version=grade.PROMPT_VERSION, now=self.now, **kwargs)

    def test_age_boundaries_and_unknown_dates(self):
        for days, expected in ((0, 'highest'), (14, 'highest'), (15, 'high'),
                               (30, 'high'), (31, 'normal'), (60, 'normal'),
                               (61, 'low'), (5000, 'low')):
            self.assertEqual(fit_queue.posting_priority(
                (self.now - timedelta(days=days)).isoformat(), self.now.date()), expected)
        for value in (None, '', 'not a date'):
            self.assertEqual(fit_queue.posting_priority(value, self.now.date()), 'normal')

    def test_lifecycle_exclusions_unknowns_and_overlapping_reasons(self):
        keys = {name: self.save(name)[0] for name in (
            'hidden', 'archived', 'applied', 'closed', 'unknown', 'unchecked', 'open', 'possible')}
        with job_history._database() as db:
            for name, field in (('hidden', 'hidden_at'), ('archived', 'closed_archived_at'), ('applied', 'applied_on')):
                db.execute(f'UPDATE processed_jobs SET {field} = CURRENT_TIMESTAMP WHERE job_key=?', (keys[name],))
            for name, availability in (('hidden', 'closed'), ('closed', 'closed'), ('unknown', 'unknown'), ('open', 'open'), ('possible', 'possibly_closed')):
                db.execute('INSERT INTO job_availability(job_key, availability) VALUES (?,?)', (keys[name], availability))
        queue, report = self.inspect()
        self.assertEqual({e['job_key'] for e in queue}, {keys[n] for n in ('unknown', 'unchecked', 'open', 'possible')})
        self.assertEqual(queue[-1]['job_key'], keys['possible'])
        self.assertEqual(report['by_reason'], {'already_applied': 1, 'archived': 1, 'confirmed_closed': 1, 'eligible': 4, 'hidden': 1})
        self.assertEqual(sum(report['by_reason'].values()), report['total'])
        self.assertEqual(report['verify_availability_first'], 1)
        # Force does not bypass lifecycle gating.
        self.assertEqual(self.inspect(force=True)[1]['eligible'], 4)

    def test_never_graded_first_age_order_then_stable_ties(self):
        keys = {}
        for name, days in (('old', 100), ('normal', 50), ('high', 20), ('fresh', 1), ('reassess', 0)):
            keys[name], _ = self.save(name)
            with job_history._database() as db:
                db.execute('INSERT INTO prospective_jobs(job_key,job_title,remote_status,posted_at) VALUES (?,?,?,?)',
                    (keys[name], name, 'unknown', (self.now-timedelta(days=days)).isoformat()))
        with patch.object(grade, 'request_grade', return_value=self.model_grade()):
            grade.main(['--job', keys['reassess'], '--model', 'old-model'])
        with job_history._database() as db:
            db.execute("UPDATE job_fit_grades SET inventory_sha256='outdated'")
        queue, report = self.inspect()
        self.assertEqual([e['job_key'] for e in queue], [keys[n] for n in ('fresh', 'high', 'normal', 'old', 'reassess')])
        self.assertEqual(report['reassessment'], 1)

    def test_location_filter_matches_display_and_preserves_manual_override(self):
        labels = {
            'malaysia': 'Kuala Lumpur, Kuala Lumpur, Wilayah Persekutuan Kuala Lumpur, Malaysia',
            'uk': 'UK Only', 'ny': 'New York, NY', 'us': 'United States',
            'worldwide': 'Worldwide', 'unknown': None,
            'mixed': 'Kuala Lumpur, Malaysia; Remote US',
        }
        keys = {}
        for name, location in labels.items():
            keys[name], _ = self.save(name)
            with job_history._database() as db:
                db.execute('''INSERT INTO prospective_jobs
                    (job_key, job_title, remote_status, location) VALUES (?, ?, ?, ?)''',
                    (keys[name], name, 'remote', location))
        expected = {keys[name] for name in ('ny', 'us', 'worldwide', 'unknown', 'mixed')}
        for policy in ({}, {'force': True}, {'ungraded_only': True}):
            with self.subTest(policy=policy):
                queue, report = self.inspect(**policy)
                self.assertEqual({e['job_key'] for e in queue}, expected)
                self.assertEqual(report['by_reason']['incompatible_location'], 2)
        with patch.object(grade, 'request_grade', return_value=self.model_grade()) as request:
            self.assertEqual(grade.main(['--job', keys['malaysia']]), 0)
            request.assert_called_once()

    def test_model_only_change_does_not_queue_historical_grades(self):
        key, path = self.save('graded')
        with patch.object(grade, 'request_grade', side_effect=lambda *a: self.model_grade()):
            grade.main(['--job', key, '--model', 'old-model'])
        self.assertEqual(self.inspect()[1]['by_reason'], {'model_change_only': 1})
        self.assertEqual(self.inspect(force=True)[1]['eligible'], 1)
        path.write_text('Changed posting\nNew responsibilities')
        self.assertEqual(self.inspect()[1]['eligible'], 1)
        grade_batch.initialize_state()
        with job_history._database() as db:
            db.execute('INSERT INTO fit_batch_failures VALUES (?,?)', (key, self.now.timestamp()+60))
        self.assertEqual(self.inspect(force=True)[1]['by_reason'], {'failure_cooldown': 1})

    def test_bounded_bulk_and_manual_override(self):
        hidden, _ = self.save('hidden')
        for i in range(4):
            self.save(f'job-{i}')
        with job_history._database() as db:
            db.execute('UPDATE processed_jobs SET hidden_at=CURRENT_TIMESTAMP WHERE job_key=?', (hidden,))
        with patch.object(grade, 'request_grade', side_effect=lambda *a: self.model_grade()) as request, patch.object(grade_batch, 'PROJECT_DIR', self.root):
            self.assertEqual(grade.main(['--all', '--limit', '2']), 0)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(grade.main(['--job', hidden, '--force']), 0)
            self.assertEqual(request.call_count, 3)

    def test_read_only_inspection_missing_batch_tables_and_invalid_posting(self):
        key, path = self.save('invalid')
        path.unlink()
        before = job_history.HISTORY_DB_PATH.read_bytes()
        with sqlite3.connect(f'{job_history.HISTORY_DB_PATH.as_uri()}?mode=ro', uri=True) as db, patch.object(grade.requests, 'post') as post:
            queue, report = fit_queue.inspect_queue(db, model=fit_queue.DEFAULT_MODEL,
                inventory_hash='hash', prompt_version=grade.PROMPT_VERSION, now=self.now)
            post.assert_not_called()
        self.assertEqual(queue, [])
        self.assertEqual(report['by_reason'], {'invalid_posting': 1})
        self.assertEqual(job_history.HISTORY_DB_PATH.read_bytes(), before)

    def test_config_legacy_default_and_validation(self):
        data = json.loads(CONFIG_PATH.read_text())
        data.pop('fit_grading_batch_size', None)
        path = self.root / 'limits.json'
        path.write_text(json.dumps(data))
        self.assertEqual(load_workflow_limits(path).fit_grading_batch_size, 10)
        for value in (0, -1, True, '100'):
            data['fit_grading_batch_size'] = value
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_workflow_limits(path)

    def test_cli_dry_run_cannot_grade_or_write(self):
        self.save('inspect-only')
        before = job_history.HISTORY_DB_PATH.read_bytes()
        with patch.object(grade_batch, 'initialize_state', side_effect=AssertionError('write')), patch.object(
            grade_batch, 'run_batch', side_effect=AssertionError('grading')
        ), patch.object(grade.requests, 'post', side_effect=AssertionError('network')):
            self.assertEqual(grade_batch.main(['--dry-run', '--limit', '3']), 0)
        self.assertEqual(job_history.HISTORY_DB_PATH.read_bytes(), before)

    def test_unchanged_rubric_changes_and_expired_failure(self):
        key, _ = self.save('fingerprints')
        with patch.object(grade, 'request_grade', return_value=self.model_grade()):
            grade.main(['--job', key])
        self.assertEqual(self.inspect()[1]['by_reason'], {'unchanged': 1})
        grade_batch.initialize_state()
        with job_history._database() as db:
            db.execute("UPDATE job_fit_grades SET prompt_version='fit-grader-v4'")
            db.execute('INSERT INTO fit_batch_failures VALUES (?,?)', (key, self.now.timestamp()-1))
        self.assertEqual(self.inspect()[1]['eligible'], 1)

    def test_default_and_evaluated_transport_settings(self):
        from job_tools import grade_web_tasks
        self.assertEqual(grade.DEFAULT_MODEL, 'openrouter/deepseek/deepseek-v4.1-flash-1017')
        self.assertEqual(grade.DEFAULT_MODEL, grade_web_tasks.DEFAULT_MODEL)
        self.assertEqual(grade.PROMPT_VERSION, 'fit-grader-v5')
        with patch.object(grade.resume_models, 'openrouter_key', return_value='test'), patch.object(grade.requests, 'post') as post:
            post.return_value.json.return_value = {'choices': [{'message': {'content': '{}'}}]}
            grade.request_grade('prompt', grade.DEFAULT_MODEL, {})
        body = post.call_args.kwargs['json']
        self.assertEqual(body['temperature'], 0)
        self.assertEqual(body['max_tokens'], 8192)
        self.assertEqual(body['response_format'], {'type': 'json_object'})

    def test_dry_run_reports_model_appropriate_backoff(self):
        from job_tools.fit_pacing import record_provider_error
        from tests.test_fit_pacing import FitPacingTests
        self.save('cooldown-report')
        grade_batch.initialize_state()
        with job_history._database() as db:
            db.execute('INSERT INTO fit_batch_state VALUES (1,?)', (self.now.timestamp()+600,))
        self.assertFalse(self.inspect()[1]['batch_cooldown_active'])
        with job_history._database() as db:
            record_provider_error(db, fit_queue.DEFAULT_MODEL, FitPacingTests.error(429, '60'), now=self.now.timestamp())
        self.assertTrue(self.inspect()[1]['provider_backoff_active'])
        with job_history._database() as db:
            _, local = fit_queue.inspect_queue(db, model='local', inventory_hash='hash', prompt_version=grade.PROMPT_VERSION, now=self.now)
        self.assertTrue(local['batch_cooldown_active'])
        self.assertFalse(local['provider_backoff_active'])

    def test_single_job_cli_honors_provider_retry_after(self):
        from job_tools.fit_pacing import record_provider_error
        from tests.test_fit_pacing import FitPacingTests
        key, _ = self.save('provider-wait')
        with job_history._database() as db:
            record_provider_error(db, fit_queue.DEFAULT_MODEL, FitPacingTests.error(429, '120'))
        with patch.object(grade, 'request_grade') as request:
            self.assertEqual(grade.main(['--job', key]), 1)
            request.assert_not_called()
