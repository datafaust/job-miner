import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.fit_model_comparison import run


class ModelComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inventory = self.root / 'inventory.yaml'
        self.inventory.write_text('summary_statements: []\n')
        inventory_hash = hashlib.sha256(self.inventory.read_bytes()).hexdigest()
        self.rows = [dict(job_key=f'job-{i}', model=run.BASELINE, score=20, tier='weak',
                          assessment_json=json.dumps(dict(score=20, tier='weak')),
                          posting_sha256='posting-hash', inventory_sha256=inventory_hash,
                          prompt_version=run.grade.PROMPT_VERSION, graded_at='2026-11-30')
                     for i in range(10)]
        for target, value in (
            ('saved_grades', self.rows), ('preflight', {'digest': 'test-digest'}),
            ('load_saved_posting', dict(title='Test', posting_text='Required Rust', posting_sha256='posting-hash')),
        ):
            mock = patch.object(run, target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(run.grade, 'INVENTORY_PATH', self.inventory)
        mock.start()
        self.addCleanup(mock.stop)

    def test_refuses_changed_inputs_before_inference(self):
        for field in ('inventory_sha256', 'posting_sha256', 'prompt_version'):
            with self.subTest(field=field):
                rows = copy.deepcopy(self.rows)
                rows[0][field] = 'changed'
                with patch.object(run, 'saved_grades', return_value=rows), \
                        patch.object(run, 'evaluate') as inference:
                    with self.assertRaisesRegex(ValueError, 'Baseline inputs changed'):
                        run.prepare(self.root / field)
                    inference.assert_not_called()
                    self.assertFalse((self.root / field).exists())

    def test_completes_without_calling_persistent_grader(self):
        output = self.root / 'experiment'
        manifest = run.prepare(output)
        def evaluate(directory, job, think, model, evidence, monitor_gpu):
            result = dict(status='failed', duration_seconds=1, error='simulated invalid result')
            (directory / 'thinking_on').mkdir(exist_ok=True)
            run.write_json(directory / 'thinking_on' / f'{job["index"]}.json', result)
            return result
        with patch.object(run, 'PROJECT_DIR', self.root), \
                patch.object(run.grade_batch, 'initialize_state'), \
                patch.object(run, 'wait_for_cooldown'), \
                patch.object(run, 'evaluate', side_effect=evaluate) as inference, \
                patch.object(run.grade, 'grade_job') as persistent_grader:
            run.execute(output, manifest)
        self.assertEqual(inference.call_count, 10)
        persistent_grader.assert_not_called()
        integrity = json.loads((output / 'saved_grades_integrity.json').read_text())
        self.assertTrue(integrity['all_saved_grades_unchanged'])
        metrics = json.loads((output / 'metrics.json').read_text())
        self.assertEqual((metrics['attempted'], metrics['valid']), (10, 0))

    def test_five_job_scope_uses_original_order(self):
        manifest = run.prepare(self.root / 'five', limit=5)
        self.assertEqual([j['job_key'] for j in manifest['jobs']], [f'job-{i}' for i in range(5)])
        self.assertEqual(manifest['pacing'], 'batch')
        self.assertEqual(json.loads((self.root / 'five/metrics.json').read_text())['total_jobs'], 5)


if __name__ == '__main__':
    unittest.main()
