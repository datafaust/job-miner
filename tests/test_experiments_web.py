"""Frozen human-labeling pages and the evaluator share the same checked snapshots."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from experiments.fit_labeled import run
from job_miner.web import app as web
from job_tools import fit_labeling as samples

EXISTING = samples.ROOT / '20261201T142804Z'


class ExperimentsWebTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.name = '20261201T142804Z'
        self.path = self.root / self.name
        (self.path / 'frozen').mkdir(parents=True)
        cohort, labels = [], []
        for number in range(1, 4):
            text = f'Frozen job {number}: build APIs.\n<script>literal source text</script>'
            (self.path / 'frozen' / f'{number:02}.txt').write_text(text)
            cohort.append(dict(number=number, job_key=f'job-{number}', company='Example Company',
                title=f'API Engineer {number}', location='Remote US', salary='$100,000',
                frozen_description=f'frozen/{number:02}.txt',
                posting_sha256=hashlib.sha256(text.encode()).hexdigest(),
                fit_score=99, suggested_label='SECRET MODEL ASSESSMENT'))
            labels.append(dict(job_key=f'job-{number}', label=''))
        run.write_json(self.path / 'cohort.json', cohort)
        run.write_json(self.path / 'labels.json', labels)
        mock = patch.object(samples, 'ROOT', self.root)
        mock.start()
        self.addCleanup(mock.stop)
        self.client = web.app.test_client()
        self.base = f'/experiments/{self.name}'

    def page(self, number=1):
        return self.client.get(f'{self.base}?job={number}')

    def token(self, number=1):
        return re.search(rb'name="token" value="([^"]+)"', self.page(number).data)[1].decode()

    def save(self, number=1, label='worth_applying', **extra):
        return self.client.post(self.base + '/labels', data=dict(
            token=self.token(number), job_key=f'job-{number}', label=label, **extra))

    def test_discovery_frozen_description_navigation_and_no_model_data(self):
        with patch.object(web, '_saved_jobs', side_effect=AssertionError('No live jobs')), \
                patch.object(run.grade, 'request_grade') as inference:
            listing = self.client.get('/experiments')
            self.assertIn(self.name.encode(), listing.data)
            self.assertIn(b'0 of 3 labeled', listing.data)
            self.assertIn(b'Start', listing.data)
            page = self.page()
            self.assertEqual(page.status_code, 200)
            for value in (b'API Engineer 1', b'Example Company', b'Remote US', b'$100,000',
                          b'Frozen job 1', b'Job 1 of 3', b'Unlabeled', b'Worth Applying',
                          b'Credible Stretch', b'Irrelevant', b'Left arrow', b'Right arrow'):
                self.assertIn(value, page.data)
            self.assertIn(b'&lt;script&gt;', page.data)
            self.assertNotIn(b'<script>literal', page.data)
            self.assertNotIn(b'SECRET MODEL ASSESSMENT', page.data)
            self.assertNotIn(b'fit_score', page.data)
            self.assertIn(b'fit_labeling.js', page.data)
            inference.assert_not_called()

    @unittest.skipUnless(EXISTING.is_dir(), 'Local prepared sample is not present')
    def test_existing_thirty_job_experiment_is_discovered_without_regeneration(self):
        before = (EXISTING / 'labels.json').read_bytes()
        with patch.object(samples, 'ROOT', EXISTING.parent):
            sample = samples.load(EXISTING.name)
            response = self.client.get('/experiments')
            self.assertIn(EXISTING.name.encode(), response.data)
            self.assertEqual(sample['total'], 30)
            response = self.client.get(f'/experiments/{EXISTING.name}?job=1')
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Data Engineer Intern (2027)', response.data)
        self.assertEqual((EXISTING / 'labels.json').read_bytes(), before)

    def test_save_update_atomicity_and_resume(self):
        first_token, second_token = self.token(1), self.token(2)
        with patch.object(samples.os, 'replace', wraps=samples.os.replace) as replace:
            response = self.client.post(self.base + '/labels', data=dict(
                token=first_token, job_key='job-1', label='worth_applying'))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.location.endswith('?job=2'))
            replace.assert_called_once()
        # A second tab's existing form must preserve the first tab's saved label.
        self.client.post(self.base + '/labels', data=dict(
            token=second_token, job_key='job-2', label='irrelevant'))
        self.assertEqual(samples.load(self.name)['labels'],
                         {'job-1': 'worth_applying', 'job-2': 'irrelevant', 'job-3': ''})
        resumed = web.app.test_client().get(self.base)
        self.assertIn(b'Job 3 of 3', resumed.data)
        self.assertIn(b'2 of 3 labeled', resumed.data)
        self.assertIn(b'Continue', self.client.get('/experiments').data)
        self.save(1, 'credible_stretch')
        self.assertIn(b'Credible Stretch</strong>', self.page(1).data)
        self.assertEqual(samples.load(self.name)['labels']['job-2'], 'irrelevant')

    def test_rejects_invalid_labels_keys_and_unsigned_or_mismatched_forms(self):
        before = (self.path / 'labels.json').read_bytes()
        for label in ('', 'strong', 'Worth Applying', 'unknown'):
            with self.subTest(label=label):
                self.assertEqual(self.save(label=label).status_code, 400)
        for data in (
            dict(job_key='job-1', label='worth_applying'),
            dict(job_key='outsider', label='worth_applying', token=self.token()),
            dict(job_key='outsider', label='worth_applying', token=web.confirmation_signer.dumps(
                dict(experiment=self.name, job_key='outsider', posting_hash='fake'))),
            dict(job_key='job-1', label='worth_applying', token=web.confirmation_signer.dumps(
                dict(experiment='another', job_key='job-1', posting_hash='fake'))),
        ):
            self.assertEqual(self.client.post(self.base + '/labels', data=data).status_code, 400)
        self.assertEqual((self.path / 'labels.json').read_bytes(), before)

    def test_skip_previous_next_do_not_assign_labels(self):
        before = (self.path / 'labels.json').read_bytes()
        page = self.page(2)
        self.assertIn((self.base + '?job=1').encode(), page.data)
        self.assertIn((self.base + '?job=3').encode(), page.data)
        self.client.get(self.base + '?job=3')
        self.assertEqual((self.path / 'labels.json').read_bytes(), before)
        self.assertEqual(self.client.get(self.base + '?job=0').status_code, 400)
        self.assertEqual(self.client.get(self.base + '?job=oops').status_code, 400)

    def test_completion_distribution_and_commands(self):
        for index, label in enumerate(samples.LABELS, 1):
            response = self.save(index, label)
        complete = self.client.get(response.location)
        for text in (b'Labeling complete', b'3 of 3 jobs labeled', b'Worth Applying: 1',
                     b'Credible Stretch: 1', b'Irrelevant: 1', b'labels.json',
                     b'--sample-dir', b'--labels', b'--run-dir', b'--execute', b'Review labels'):
            self.assertIn(text, complete.data)
        self.assertIn(b'Review', self.client.get('/experiments').data)
        self.assertIn(b'API Engineer 1', self.page(1).data)
        self.save(1, 'irrelevant')
        self.assertEqual(samples.load(self.name)['counts']['irrelevant'], 2)

    def test_atomic_write_failure_leaves_previous_labels_intact(self):
        before = (self.path / 'labels.json').read_bytes()
        with patch.object(samples.os, 'replace', side_effect=OSError('disk unavailable')):
            self.assertEqual(self.save().status_code, 400)
        self.assertEqual((self.path / 'labels.json').read_bytes(), before)
        self.assertEqual(list(self.path.glob('.labels-*')), [])

    def test_restricts_experiment_and_snapshot_file_access(self):
        outside = self.root / 'outside.txt'
        outside.write_text('private data')
        (self.root / 'linked').symlink_to(self.path, target_is_directory=True)
        self.assertEqual(self.client.get('/experiments/linked').status_code, 404)
        self.assertEqual(self.client.get('/experiments/..').status_code, 404)
        cohort = json.loads((self.path / 'cohort.json').read_text())
        cohort[0]['frozen_description'] = '../outside.txt'
        run.write_json(self.path / 'cohort.json', cohort)
        response = self.page()
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(b'private data', response.data)

    def test_tampered_snapshot_or_labels_are_rejected(self):
        old_token = self.token()
        (self.path / 'frozen/01.txt').write_text('changed source')
        self.assertEqual(self.page().status_code, 400)
        self.assertEqual(self.client.post(self.base + '/labels', data=dict(
            token=old_token, job_key='job-1', label='worth_applying')).status_code, 400)
        self.assertTrue(all(row['label'] == '' for row in json.loads((self.path / 'labels.json').read_text())))

    def test_evaluation_uses_exact_reviewed_snapshots_without_loading_live_jobs(self):
        for index, label in enumerate(samples.LABELS, 1):
            self.save(index, label)
        inventory = self.root / 'inventory.yaml'
        inventory.write_text('summary_statements: []\n')
        output = self.root / 'evaluation'
        with patch.object(run, 'saved_grades', return_value=[]), \
                patch.object(run, 'load_saved_posting', side_effect=AssertionError('Live description used')), \
                patch.object(run.grade, 'INVENTORY_PATH', inventory), \
                patch.object(run.grade, 'request_grade') as inference:
            manifest = run.prepare(self.path / 'labels.json', output, sample_dir=self.path)
            inference.assert_not_called()
        self.assertEqual(manifest['review_sample'], str(self.path))
        self.assertEqual([j['label'] for j in manifest['jobs']], list(samples.LABELS))
        for job in manifest['jobs']:
            index = job['index']
            expected = (self.path / 'frozen' / f'{index}.txt').read_text()
            frozen = json.loads((output / 'inputs' / f'{index}.json').read_text())
            prompt = (output / 'inputs' / f'{index}.prompt.txt').read_text()
            self.assertEqual(frozen['posting_text'], expected)
            self.assertEqual(job['posting_sha256'], hashlib.sha256(expected.encode()).hexdigest())
            self.assertIn('JOB POSTING:\n' + expected + '\n\nCANDIDATE BACKGROUND:', prompt)
        answer = dict(score=50, summary='Test response only.', requirements=[
            dict(requirement=text, status='gap', evidence_ids=[], reason='No evidence in test inventory.')
            for text in ('APIs', 'Pipelines')])
        with patch.object(run.grade.resume_models, 'openrouter_key', return_value='test-key'), \
                patch.object(run.grade, 'request_grade', side_effect=lambda *a, **k: json.loads(json.dumps(answer))) as inference:
            run.execute(output)
        self.assertEqual(inference.call_count, 3)
        for call, job in zip(inference.call_args_list, manifest['jobs']):
            self.assertEqual(call.args[0], (output / 'inputs' / f'{job["index"]}.prompt.txt').read_text())
        with patch.object(run, 'saved_grades', return_value=[]):
            rows = json.loads((self.path / 'labels.json').read_text())
            rows[0]['label'] = ''
            run.write_json(self.path / 'labels.json', rows)
            with self.assertRaises(ValueError):
                run.prepare(self.path / 'labels.json', self.root / 'incomplete', sample_dir=self.path)

    def test_label_file_symlink_cannot_read_or_overwrite_outside_the_sample(self):
        outside = self.root / 'other-labels.json'
        original = (self.path / 'labels.json').read_bytes()
        outside.write_bytes(original)
        token = self.token()
        (self.path / 'labels.json').unlink()
        (self.path / 'labels.json').symlink_to(outside)
        self.assertEqual(self.page().status_code, 400)
        self.assertEqual(self.client.post(self.base + '/labels', data=dict(
            token=token, job_key='job-1', label='worth_applying')).status_code, 400)
        self.assertEqual(outside.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
