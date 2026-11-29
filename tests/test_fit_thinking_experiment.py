"""Paired experiment uses frozen inputs and never replaces production grades."""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from experiments.fit_thinking import run
from job_miner.cli import grade
from job_tools import job_history
from tests import test_fit_grader


class ThinkingExperimentTests(unittest.TestCase):
    setUp = test_fit_grader.FitGraderTests.setUp
    save = test_fit_grader.FitGraderTests.save

    def prepare(self):
        keys = [self.save(f'job-{i}')[0] for i in range(5)]
        sample = self.root / 'sample.json'
        sample.write_text(json.dumps(keys))
        return run.prepare(sample, self.root / 'experiment', 'test-model')

    def answer(self):
        evidence = grade.inventory_evidence(grade.yaml.safe_load(grade.INVENTORY_PATH.read_bytes()))
        return test_fit_grader.FitGraderTests.model_grade(next(iter(evidence)))

    def test_shared_request_defaults_and_response_capture_before_validation(self):
        response = Mock()
        response.json.return_value = {'response': 'not json', 'eval_count': 3}
        captured = []
        with patch.object(grade.requests, 'post', return_value=response) as post:
            with self.assertRaises(ValueError):
                grade.request_grade('prompt', 'model', {}, on_response=captured.append)
            self.assertTrue(post.call_args.kwargs['json']['think'])
            enabled_payload = copy.deepcopy(post.call_args.kwargs['json'])
            self.assertEqual(captured, [response.json.return_value])
            response.json.return_value = {'response': '{}'}
            grade.request_grade('prompt', 'model', {}, think=False)
            self.assertFalse(post.call_args.kwargs['json']['think'])
            self.assertEqual(post.call_args.kwargs['json'], {**enabled_payload, 'think': False})

    def test_preparation_makes_no_requests_and_rejects_overwrite(self):
        with patch.object(grade.requests, 'post') as post:
            output = self.prepare()
            post.assert_not_called()
        manifest = json.loads((output / 'manifest.json').read_text())
        self.assertEqual(manifest['state'], 'prepared')
        self.assertEqual(len(manifest['jobs']), 5)
        self.assertEqual(len(list((output / 'inputs').glob('*.prompt.txt'))), 5)
        sample = self.root / 'sample.json'
        with self.assertRaises(FileExistsError):
            run.prepare(sample, output, 'test-model')
        sample.write_text(json.dumps(['same'] * 5))
        with self.assertRaises(ValueError):
            run.prepare(sample, self.root / 'bad', 'test-model')

    def test_ten_calls_alternate_use_frozen_prompt_and_preserve_grade_table(self):
        output = self.prepare()
        manifest = json.loads((output / 'manifest.json').read_text())
        key = manifest['jobs'][0]['job_key']
        with job_history._database() as connection:
            connection.execute('''INSERT INTO job_fit_grades
                (job_key,model,score,tier,assessment_json,posting_sha256,inventory_sha256,prompt_version)
                VALUES (?, 'old-model', 42, 'weak', '{}', 'old', 'old', 'old')''', (key,))
            before = connection.execute('SELECT * FROM job_fit_grades').fetchall()
        payload = self.answer()
        # A validation failure should be recorded without losing the other nine results.
        calls = []
        def request(prompt, model, evidence, *, think, on_response):
            calls.append((prompt, think))
            on_response({'response': json.dumps(payload), 'eval_count': 10, 'total_duration': 1000})
            if len(calls) == 2:
                return {'score': 'invalid'}
            return copy.deepcopy(payload)
        with patch.object(run, 'PROJECT_DIR', self.root), patch.object(run, 'preflight', return_value={'digest': 'frozen'}), patch.object(run, 'wait_for_cooldown') as wait, patch.object(grade, 'request_grade', side_effect=request):
            self.assertEqual(run.execute(output), 1)
            self.assertEqual(wait.call_count, 10)
        self.assertEqual([think for _, think in calls], [True, False, False, True, True, False, False, True, True, False])
        for i in range(0, 10, 2):
            self.assertEqual(calls[i][0], calls[i + 1][0])
        failed = json.loads((output / 'thinking_off/01.json').read_text())
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['raw_grade'], {'score': 'invalid'})
        self.assertTrue((output / 'thinking_off/01.response.json').exists())
        self.assertIn('failed', (output / 'comparison.md').read_text())
        with job_history._database() as connection:
            self.assertEqual(connection.execute('SELECT * FROM job_fit_grades').fetchall(), before)
            self.assertGreater(connection.execute('SELECT next_allowed FROM fit_batch_state').fetchone()[0], run.time.time())
        with self.assertRaises(ValueError):
            run.execute(output)

    def test_thinking_off_rejects_ignored_toggle(self):
        output = self.prepare()
        manifest = json.loads((output / 'manifest.json').read_text())
        payload = self.answer()
        def request(*args, on_response, **kwargs):
            on_response({'response': json.dumps(payload), 'thinking': 'still enabled'})
            return payload
        with patch.object(run, 'reserve_cooldown'), patch.object(grade, 'request_grade', side_effect=request):
            result = run.evaluate(output, manifest['jobs'][0], False, 'model', {}, False)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('think=false', result['error'])

    def test_interrupt_preserves_partial_report_and_cooldown(self):
        output = self.prepare()
        with patch.object(run, 'PROJECT_DIR', self.root), patch.object(run, 'preflight', return_value={'digest': 'frozen'}), patch.object(run, 'wait_for_cooldown'), patch.object(grade, 'request_grade', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run.execute(output)
        self.assertEqual(json.loads((output / 'manifest.json').read_text())['state'], 'interrupted')
        self.assertEqual(json.loads((output / 'thinking_on/01.json').read_text())['status'], 'interrupted')
        self.assertIn('not run', (output / 'comparison.md').read_text())

    def test_changed_prompt_and_unsupported_model_fail_before_inference(self):
        output = self.prepare()
        (output / 'inputs/01.prompt.txt').write_text('modified')
        with patch.object(grade, 'request_grade') as request:
            with self.assertRaises(ValueError):
                run.execute(output)
            request.assert_not_called()
        response = Mock()
        response.json.return_value = {'capabilities': ['completion']}
        with patch.object(grade.requests, 'post', return_value=response):
            with self.assertRaises(ValueError):
                run.preflight('model')

    def test_cooldown_waits_until_deadline(self):
        from job_miner.cli import grade_batch
        grade_batch.initialize_state()
        with job_history._database() as connection:
            connection.execute('INSERT INTO fit_batch_state VALUES (1, 100)')
        with patch.object(run.time, 'time', side_effect=[40, 85, 101]), patch.object(run.time, 'sleep') as sleep:
            run.wait_for_cooldown()
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 15])
