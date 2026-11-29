"""Provider routing and catalog behavior without paid network calls."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from job_tools import resume_models as models
from job_tools.resume_selection import run_selection_agent
from job_miner.resumes.workflow import prepare_run


class ResumeModelTests(unittest.TestCase):
    def setUp(self):
        self.key = patch.object(models, 'openrouter_key', return_value='test-secret')
        self.key.start()
        self.addCleanup(self.key.stop)
        models._catalog_expires = 0

    def test_local_and_remote_options_are_separate(self):
        local = models.llm_options('qwen2.5:7b')
        self.assertEqual(local['model'], 'ollama/qwen2.5:7b')
        self.assertIn('num_ctx', local)
        remote = models.llm_options('openrouter/vendor/model')
        self.assertEqual(remote['model'], 'openrouter/vendor/model')
        self.assertEqual(remote['api_key'], 'test-secret')
        self.assertNotIn('num_ctx', remote)
        self.assertNotIn('num_predict', remote)

    def test_catalog_filters_non_text_models_and_caches(self):
        response = Mock()
        response.json.return_value = {'data': [
            {'id': 'vendor/text', 'name': 'Text', 'context_length': 32000,
             'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']},
             'pricing': {'prompt': '0.000001', 'completion': '0.000002'}},
            {'id': 'vendor/image', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['image']}},
            {'id': 'vendor/audio', 'architecture': {'input_modalities': ['audio'], 'output_modalities': ['text']}},
        ]}
        with patch.object(models.requests, 'get', return_value=response) as get:
            catalog = models.openrouter_models()
            self.assertEqual(len(catalog), 1)
            self.assertEqual(catalog[0]['id'], 'openrouter/vendor/text')
            self.assertEqual(catalog[0]['prompt_price'], '0.000001')
            models.validate_remote_model('openrouter/vendor/text')
            with self.assertRaisesRegex(ValueError, 'available'):
                models.validate_remote_model('openrouter/vendor/unknown')
            get.assert_called_once()
        self.assertNotIn('test-secret', json.dumps(catalog))

    def test_missing_key_and_catalog_error_are_safe(self):
        with patch.object(models, 'openrouter_key', return_value=''):
            for operation in (models.openrouter_models, lambda: models.llm_options('openrouter/vendor/model')):
                with self.assertRaisesRegex(ValueError, 'OPENROUTER_API_KEY'):
                    operation()
        with patch.object(models.requests, 'get', side_effect=requests.RequestException('test-secret')):
            with self.assertRaises(ValueError) as caught:
                models.openrouter_models()
        self.assertNotIn('test-secret', str(caught.exception))

    def test_env_uses_project_root_without_overriding_exported_values(self):
        self.key.stop()
        with patch.object(models, 'load_dotenv') as load, patch.dict(models.os.environ, {'OPENROUTER_API_KEY': 'exported'}):
            self.assertEqual(models.openrouter_key(), 'exported')
            load.assert_called_once_with(models.PROJECT_DIR / '.env', override=False)

    def test_remote_agent_uses_existing_crew_and_sanitizes_failure(self):
        from test_resume_selection import INVENTORY
        with patch('job_tools.resume_selection.LLM') as llm, patch('job_tools.resume_selection.Agent'), patch('job_tools.resume_selection.Task'), patch('job_tools.resume_selection.Crew') as crew:
            crew.return_value.kickoff.return_value = '{}'
            self.assertEqual(run_selection_agent('Posting', INVENTORY, 'Policy', model='openrouter/vendor/model', rewrite_mode='none'), '{}')
            self.assertEqual(llm.call_args.kwargs['model'], 'openrouter/vendor/model')
            from openai import OpenAIError
            crew.return_value.kickoff.side_effect = OpenAIError('test-secret')
            with self.assertRaisesRegex(RuntimeError, 'OpenRouter generation failed') as caught:
                run_selection_agent('Posting', INVENTORY, 'Policy', model='openrouter/vendor/model', rewrite_mode='none')
            self.assertNotIn('test-secret', str(caught.exception))

    def test_remote_cancellation_propagates(self):
        from test_resume_selection import INVENTORY
        from job_miner.workers.resume import SelectionCanceled
        with patch('job_tools.resume_selection.LLM'), patch('job_tools.resume_selection.Agent'), patch('job_tools.resume_selection.Task'), patch('job_tools.resume_selection.Crew') as crew:
            crew.return_value.kickoff.side_effect = SelectionCanceled()
            with self.assertRaises(SelectionCanceled):
                run_selection_agent('Posting', INVENTORY, 'Policy', model='openrouter/vendor/model', rewrite_mode='none')

    def test_remote_manifest_records_only_applicable_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'inventory.yaml').write_text('{}')
            (root / 'prompt.md').write_text('Policy')
            posting = dict(job_id='local:abc', url=None, title='Role', source='text', source_file='job.txt', source_sha256='a', posting_sha256='b', posting_text='Posting')
            run = prepare_run(posting, model='openrouter/vendor/model', rewrite_mode='none', inventory_path=root / 'inventory.yaml', prompt_path=root / 'prompt.md', output_dir=root / 'runs')
            manifest = json.loads((run / 'manifest.json').read_text())
            self.assertEqual(manifest['provider'], 'openrouter')
            self.assertNotIn('num_ctx', manifest['generation_config'])
            self.assertNotIn('test-secret', json.dumps(manifest))
