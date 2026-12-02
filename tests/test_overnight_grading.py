"""Overnight grading must never replace an existing assessment."""
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from job_miner.cli import grade, grade_batch
from job_tools import job_history
from tests.test_fit_grader import FitGraderTests


class OvernightGradingTests(unittest.TestCase):
    setUp = FitGraderTests.setUp
    save = FitGraderTests.save
    model_grade = staticmethod(FitGraderTests.model_grade)

    def test_only_ungraded_jobs_are_attempted_and_failures_deferred(self):
        graded, _ = self.save('graded')
        with patch.object(grade, 'request_grade', return_value=self.model_grade()):
            grade.main(['--job', graded, '--model', 'old-model'])
        with job_history._database() as db:
            db.execute("UPDATE job_fit_grades SET inventory_sha256='outdated', prompt_version='old'")
            original = db.execute('SELECT * FROM job_fit_grades').fetchone()
        for name in ('new-first', 'new-second', 'hidden'):
            key, _ = self.save(name)
            if name == 'hidden':
                with job_history._database() as db:
                    db.execute('UPDATE processed_jobs SET hidden_at=CURRENT_TIMESTAMP WHERE job_key=?', (key,))
        with patch.object(grade, 'request_grade', side_effect=[ValueError('invalid grade'), self.model_grade()]) as request:
            self.assertEqual(grade_batch.run_batch(grade.DEFAULT_MODEL, ungraded_only=True), 1)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(grade_batch.run_batch(grade.DEFAULT_MODEL, ungraded_only=True), 0)
            self.assertEqual(request.call_count, 2)
        with job_history._database() as db:
            self.assertEqual(db.execute('SELECT * FROM job_fit_grades WHERE job_key=?', (graded,)).fetchone(), original)

    def test_dry_run_reports_only_ungraded_candidates_without_writes(self):
        graded, _ = self.save('graded')
        with patch.object(grade, 'request_grade', return_value=self.model_grade()):
            grade.main(['--job', graded])
        with job_history._database() as db:
            db.execute("UPDATE job_fit_grades SET inventory_sha256='outdated'")
        self.save('new')
        before = job_history.HISTORY_DB_PATH.read_bytes()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(grade_batch, 'run_batch') as run:
            self.assertEqual(grade_batch.main(['--ungraded-only', '--dry-run']), 0)
            run.assert_not_called()
        report = json.loads(output.getvalue())
        self.assertEqual(report['eligible'], 1)
        self.assertEqual(report['reassessment'], 0)
        self.assertEqual(report['by_reason']['already_graded'], 1)
        self.assertEqual(job_history.HISTORY_DB_PATH.read_bytes(), before)

    def test_cli_forwards_policy_and_rejects_force(self):
        with patch.object(grade_batch, 'PROJECT_DIR', self.root), patch.object(grade_batch, 'run_batch', return_value=0) as run:
            self.assertEqual(grade_batch.main(['--ungraded-only']), 0)
            run.assert_called_once_with(grade.DEFAULT_MODEL, monitor_gpu=False, ungraded_only=True)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            grade_batch.main(['--ungraded-only', '--force'])
        with self.assertRaises(ValueError):
            grade_batch.run_batch(ungraded_only=True, force=True)
