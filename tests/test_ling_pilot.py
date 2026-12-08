import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.ling_pilot import run
from job_miner.cli import grade


class LingPilotTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {'A': 'Developed data APIs and reporting workflows.'}
        self.checklist = {'tasks': {k: {'task': f'Core task {k}', 'essential': k == 'C1'} for k in run.TASK_KEYS}, 'eligibility': []}
        self.answer = {'checks': {k: {'status': 'demonstrated', 'evidence_ids': ['A'], 'reason': 'Specific relevant work.'} for k in run.TASK_KEYS}, 'eligibility': {}}

    def test_exposure_gets_credit_and_missing_central_task_blocks_priority(self):
        self.answer['checks']['C5']['status'] = 'transferable'
        self.assertEqual(run.calculate(self.checklist, self.answer, self.evidence)['coverage'], 95)
        self.assertEqual(run.calculate(self.checklist, self.answer, self.evidence)['decision'], 'priority')
        self.answer['checks']['C5']['status'] = 'demonstrated'
        self.answer['checks']['C1'].update(status='not_evidenced', evidence_ids=[])
        result = run.calculate(self.checklist, self.answer, self.evidence)
        self.assertEqual((result['coverage'], result['decision']), (80, 'low_priority'))
        self.assertEqual(result['missing_essential_tasks'], ['C1'])

    def test_unknown_location_is_flagged_but_credential_needs_review(self):
        self.checklist['eligibility'] = [{'kind': 'location', 'condition': 'US residents'}]
        self.answer['eligibility'] = {'E1': {'status': 'not_established', 'reason': 'Current residence is not provided.'}}
        result = run.calculate(self.checklist, self.answer, self.evidence)
        self.assertEqual(result['decision'], 'priority')
        self.assertEqual(len(result['eligibility_flags']), 1)
        self.checklist['eligibility'][0] = {'kind': 'graduation_cohort', 'condition': 'Spring 2027 graduate'}
        self.assertEqual(run.calculate(self.checklist, self.answer, self.evidence)['decision'], 'eligibility_review')
        self.checklist['eligibility'][0]['kind'] = 'location'
        self.answer['eligibility']['E1']['status'] = 'not_met'
        self.assertEqual(run.calculate(self.checklist, self.answer, self.evidence)['decision'], 'priority')
        self.assertEqual(run.calculate(self.checklist, self.answer, self.evidence)['eligibility_flags'][0]['status'], 'not_established')

    def test_absence_placeholders_and_invented_condition_categories_are_removed(self):
        self.checklist['eligibility'] = [
            {'kind': 'license', 'condition': 'No specific professional license required.'},
            {'kind': 'graduation_cohort', 'condition': 'Not specified'},
            {'kind': 'work_authorization', 'condition': 'US authorization required'},
            {'kind': 'degree', 'condition': 'Bachelors degree required'},
        ]
        cleaned, indices, removed = run.clean_eligibility(self.checklist, 'A bachelors degree is required. Remote US.')
        self.assertEqual(indices, ['E4'])
        self.assertEqual(len(removed), 3)
        self.assertEqual(cleaned['eligibility'][0]['kind'], 'degree')

    def test_model_cannot_confirm_work_rights_from_past_employment(self):
        self.checklist['eligibility'] = [{'kind': 'work_authorization', 'condition': 'US work authorization'}]
        self.answer['eligibility'] = {'E1': {'status': 'confirmed', 'reason': 'Prior Public Trust approval.'}}
        result = run.calculate(self.checklist, self.answer, self.evidence)
        self.assertEqual(result['eligibility_flags'][0]['status'], 'not_established')
        self.assertEqual(result['eligibility_flags'][0]['model_status'], 'confirmed')

    def test_invented_evidence_and_missing_tasks_are_rejected(self):
        self.answer['checks']['C1']['evidence_ids'] = ['FAKE']
        with self.assertRaisesRegex(ValueError, 'accomplishment IDs'):
            run.calculate(self.checklist, self.answer, self.evidence)
        self.answer['checks']['C1']['evidence_ids'] = ['A']
        del self.answer['checks']['C2']
        with self.assertRaisesRegex(ValueError, 'five fixed tasks'):
            run.calculate(self.checklist, self.answer, self.evidence)

    def test_sampling_is_balanced_repeatable_and_excludes_previous_jobs(self):
        rows = [dict(job_key=f'{tier}-{i}', baseline_tier=tier, baseline_model='openrouter/deepseek/test') for tier in ['possible', 'weak'] for i in range(20)]
        excluded = {'possible-0', 'weak-0'}
        a = run.select_jobs(rows, excluded, 20, 43)
        self.assertEqual(a, run.select_jobs(rows, excluded, 20, 43))
        self.assertFalse({r['job_key'] for r in a} & excluded)
        self.assertEqual(sum(r['baseline_tier'] == 'possible' for r in a), 10)
        self.assertEqual(len({r['job_key'] for r in a}), 20)

    def test_duplicate_tasks_and_too_many_essential_tasks_are_rejected(self):
        bad = copy.deepcopy(self.checklist)
        bad['tasks']['C2']['task'] = bad['tasks']['C1']['task']
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            run.validate_checklist(bad)
        for task in self.checklist['tasks'].values():
            task['essential'] = True
        with self.assertRaisesRegex(ValueError, 'one or two'):
            run.validate_checklist(self.checklist)

    def test_live_request_configuration_and_output_limit_failure(self):
        response = unittest.mock.Mock()
        response.json.return_value = {'choices': [{'finish_reason': 'length'}], 'usage': {'cost': .001}}
        with tempfile.TemporaryDirectory() as temp, patch.object(run.requests, 'post', return_value=response) as post, patch.object(run.resume_models, 'openrouter_key', return_value='test-only'):
            with self.assertRaisesRegex(ValueError, 'length-limited'):
                run.call_model(Path(temp), 'assessment', 'prompt', run.assessment_schema(self.checklist, self.evidence))
            payload = post.call_args.kwargs['json']
            self.assertEqual(payload['reasoning'], {'enabled': False})
            self.assertEqual(payload['response_format']['type'], 'json_schema')
            self.assertTrue(payload['response_format']['json_schema']['strict'])
            self.assertEqual(payload['provider']['only'], ['antdigital'])
            self.assertTrue((Path(temp) / 'assessment.response.json').exists())
            self.assertEqual(post.call_count, 2)
            self.assertTrue((Path(temp) / 'assessment_retry1.response.json').exists())

    def test_end_to_end_keeps_grades_separate_and_extracts_without_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'inputs').mkdir()
            posting = {'posting_text': 'Build useful data APIs.'}
            run.write(root / 'inputs/001.json', posting)
            job = dict(index='001', job_key='test-job', title='API Engineer', url='https://example.com/job', posting_sha256=run.hashlib.sha256(posting['posting_text'].encode()).hexdigest())
            manifest = dict(jobs=[job], sample_method='test sample', seed=43, state='prepared')
            prompts = []
            def call(directory, name, prompt, schema):
                prompts.append((name, prompt))
                return copy.deepcopy(self.checklist if name == 'checklist' else self.answer)
            with patch.object(run, 'PROJECT_DIR', root), patch.object(run, 'saved_grades', return_value=[{'unchanged': True}]), patch.object(run.resume_models, 'openrouter_key', return_value='test-only'), patch.object(run, 'call_model', side_effect=call), patch.object(grade, 'grade_job') as production_grader:
                self.assertEqual(run.execute(root, manifest, self.evidence, {'skills': ['PRIVATE_CANDIDATE_MARKER']}), 0)
                production_grader.assert_not_called()
            self.assertNotIn('PRIVATE_CANDIDATE_MARKER', prompts[0][1])
            self.assertIn('PRIVATE_CANDIDATE_MARKER', prompts[1][1])
            self.assertTrue(json.loads((root / 'saved_grades_integrity.json').read_text())['all_saved_grades_unchanged'])
            result = json.loads((root / 'jobs/001/result.json').read_text())
            self.assertEqual(result['actual_source_text'], self.evidence)
            self.assertTrue((root / 'report.md').exists())
            self.assertTrue((root / 'shortlist.csv').exists())

    def test_one_retry_preserves_incomplete_and_complete_responses(self):
        first, second = unittest.mock.Mock(), unittest.mock.Mock()
        first.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"checks":'}}]}
        second.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(self.answer)}}]}
        with tempfile.TemporaryDirectory() as temp, patch.object(run.requests, 'post', side_effect=[first, second]) as post, patch.object(run.resume_models, 'openrouter_key', return_value='test-only'):
            answer = run.call_model(Path(temp), 'assessment', 'prompt', run.assessment_schema(self.checklist, self.evidence))
            self.assertEqual(answer, self.answer)
            self.assertEqual(post.call_count, 2)
            self.assertTrue((Path(temp) / 'assessment.response.json').exists())
            self.assertTrue((Path(temp) / 'assessment_retry1.response.json').exists())

    def test_injected_model_handles_both_stages_without_calling_ling(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'inputs').mkdir()
            run.write(root / 'inputs/001.json', {'posting_text': 'Build useful data APIs.'})
            job = dict(index='001', job_key='test-job', title='API Engineer', url='https://example.com/job')
            calls = []
            def alternate(directory, name, prompt, schema):
                calls.append((name, prompt))
                return copy.deepcopy(self.checklist if name == 'checklist' else self.answer)
            with patch.object(run, 'call_model', side_effect=AssertionError('Ling must not be called')):
                result = run.screen(root, job, self.evidence, {'marker': 'CANDIDATE_ONLY'}, infer=alternate)
            self.assertEqual(result['status'], 'screened')
            self.assertEqual([c[0] for c in calls], ['checklist', 'assessment'])
            self.assertNotIn('CANDIDATE_ONLY', calls[0][1])
            self.assertIn('CANDIDATE_ONLY', calls[1][1])


if __name__ == '__main__':
    unittest.main()
