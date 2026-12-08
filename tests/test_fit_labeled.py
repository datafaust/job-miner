"""User-labeled evaluation stays isolated and uses production grading functions."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.fit_labeled import run


class LabeledFitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / 'run'
        self.labels = self.root / 'labels.json'
        self.rows = [dict(job_key=f'job-{i}', label=label) for i, label in enumerate(run.LABELS)]
        run.write_json(self.labels, self.rows)
        self.inventory = self.root / 'inventory.yaml'
        self.inventory.write_text('experience:\n- accomplishments:\n  - id: API-1\n'
                                  '    original_text: Built Python APIs and SQL pipelines.\n')
        for target, name, value in (
            (run, 'saved_grades', []),
            (run, 'load_saved_posting', dict(title='API Engineer', posting_text='Build APIs and pipelines.')),
            (run.grade.resume_models, 'openrouter_key', 'test-key'),
        ):
            mock = patch.object(target, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(run.grade, 'INVENTORY_PATH', self.inventory)
        mock.start()
        self.addCleanup(mock.stop)

    def prepare(self):
        return run.prepare(self.labels, self.output)

    @staticmethod
    def answer(score=72):
        return dict(score=score, summary='Documented API work; vendor experience unproven.', requirements=[
            dict(requirement='Backend APIs', status='match', evidence_ids=['API-1'], reason='Built APIs.'),
            dict(requirement='BigQuery pipelines', status='match', evidence_ids=['API-1'], reason='Built pipelines.')])

    def test_prepare_freezes_production_prompt_without_request_or_label_leakage(self):
        with patch.object(run.grade, 'request_grade') as request:
            manifest = self.prepare()
            request.assert_not_called()
        self.assertEqual([r['label'] for r in manifest['jobs']], list(run.LABELS))
        for job in manifest['jobs']:
            prompt = (self.output / 'inputs' / f'{job["index"]}.prompt.txt').read_text()
            self.assertEqual(prompt, run.grade.build_prompt(
                run.load_saved_posting(job['job_key']), run.grade.yaml.safe_load(self.inventory.read_bytes()),
                {'API-1': 'Built Python APIs and SQL pipelines.'}))
            self.assertNotIn(job['label'], prompt)
        self.assertEqual(json.loads((self.output / 'metrics.json').read_text())['attempts'], 0)

    def test_only_exact_labels_distinct_keys_and_fresh_jobs_are_accepted(self):
        for rows in ([], [dict(job_key='x', label='strong')], self.rows * 2,
                     [dict(job_key='x', label='worth_applying', score=80)]):
            with self.subTest(rows=rows):
                run.write_json(self.labels, rows)
                with self.assertRaises(ValueError):
                    self.prepare()
        run.write_json(self.labels, self.rows)
        with patch.object(run, 'saved_grades', return_value=[dict(job_key='job-0')]):
            with self.assertRaisesRegex(ValueError, 'fresh jobs'):
                self.prepare()
        self.assertFalse(self.output.exists())

    def test_execution_reports_user_label_errors_claims_and_partial_cost(self):
        self.prepare()
        answers = iter([self.answer(35), self.answer(49), self.answer(90)])
        def request(prompt, model, evidence, *, on_response):
            on_response(dict(model='deepseek/returned', provider='example-route', usage={'cost': .01}))
            return next(answers)
        with patch.object(run.grade, 'request_grade', side_effect=request) as request_mock, \
                patch.object(run.grade, 'grade_job') as persistent:
            run.execute(self.output)
            self.assertEqual(request_mock.call_count, 3)
            persistent.assert_not_called()
        metrics = run.report(self.output)
        self.assertEqual(metrics['worthwhile_jobs_missed'], ['job-0', 'job-1'])
        self.assertEqual(metrics['serious_false_positives'], ['job-2'])
        self.assertEqual(metrics['label_by_tier']['irrelevant']['strong'], 1)
        self.assertEqual((metrics['attempts'], metrics['retries']), (3, 0))
        self.assertAlmostEqual(metrics['reported_cost_usd'], .03)
        self.assertEqual(len(metrics['unsupported_evidence_or_claim_findings']), 3)
        records = json.loads((self.output / 'records.json').read_text())
        self.assertEqual(records[0]['grade']['requirements'][1]['status'], 'partial')
        self.assertEqual(records[0]['raw_grade']['requirements'][1]['status'], 'match')
        self.assertEqual(records[0]['routed_provider'], 'example-route')
        review = self.root / 'review.json'
        run.write_json(review, {'job-2': ['API source does not establish claimed retail expertise.']})
        self.assertEqual(len(run.report(self.output, review)['unsupported_evidence_or_claim_findings']), 4)

    def test_invalid_and_malformed_responses_preserve_errors_usage_without_retries(self):
        self.prepare()
        invalid = self.answer()
        invalid['requirements'][0]['evidence_ids'] = ['INVENTED']
        answers = iter([invalid, ValueError('invalid JSON'), self.answer()])
        def request(prompt, model, evidence, *, on_response):
            on_response(dict(usage={'cost': .02}))
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return deepcopy(answer)
        with patch.object(run.grade, 'request_grade', side_effect=request) as inference:
            run.execute(self.output)
            self.assertEqual(inference.call_count, 3)
        metrics = run.report(self.output)
        self.assertEqual(len(metrics['failures']), 2)
        self.assertEqual(metrics['responses_with_cost'], 3)
        self.assertAlmostEqual(metrics['reported_cost_usd'], .06)
        self.assertEqual(metrics['unsupported_evidence_or_claim_findings'][0]['evidence_id'], 'INVENTED')
        records = json.loads((self.output / 'records.json').read_text())
        self.assertEqual(records[0]['raw_grade'], invalid)
        self.assertTrue((self.output / 'results/02.response.json').exists())
        with self.assertRaises(ValueError):
            run.execute(self.output)

    def test_frozen_prompt_tampering_stops_before_inference_and_missing_cost_is_unknown(self):
        self.prepare()
        self.assertIsNone(run.report(self.output)['reported_cost_usd'])
        (self.output / 'inputs/01.prompt.txt').write_text('changed')
        with patch.object(run.grade, 'request_grade') as request:
            with self.assertRaisesRegex(ValueError, 'Frozen prompt changed'):
                run.execute(self.output)
            request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
