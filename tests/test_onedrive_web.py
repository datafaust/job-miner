"""Manual-save behavior with mocked OneDrive; never uploads real documents."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import job_miner.web.app as web
import job_miner.web.onedrive as routes
from job_tools import cover_letters as letters, onedrive, resume_web_tasks as tasks
from job_tools import application_documents as documents


class OneDriveWebTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = {'job_key': 'job-a', 'company': 'Acme / Health', 'title': 'Data: Engineer'}
        for obj, name, value in (
            (tasks, 'TASK_ROOT', self.root / 'resumes'),
            (letters, 'TASK_ROOT', self.root / 'letters'),
            (routes, 'EXPORT_ROOT', self.root / 'exports'),
            (documents, 'UPLOAD_ROOT', self.root / 'finals'),
            (documents, 'PACKAGE_ROOT', self.root / 'packages'),
            (web, '_job', lambda job_id: self.job if job_id == 'job-a' else None),
        ):
            patcher = patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = web.app.test_client()
        self.resume_id, self.letter_id = str(uuid4()), str(uuid4())
        for root, task_id in ((tasks.TASK_ROOT, self.resume_id), (letters.TASK_ROOT, self.letter_id)):
            (root / task_id).mkdir(parents=True)
        self.resume = self.root / f'resume-uid-{self.resume_id}.docx'
        self.resume.write_bytes(b'reviewed resume')
        self.status = dict(task_id=self.resume_id, job_id='job-a', state='ready_for_review',
                           created_at='2026-12-03T12:00:00+00:00', resume_generated_at='20261203T120000Z',
                           resume_file=str(self.resume))
        tasks.write_status(tasks.TASK_ROOT / self.resume_id, self.status)
        self.letter = dict(task_id=self.letter_id, job_id='job-a', state='ready_for_review',
                           created_at='2026-12-03T12:00:00+00:00')
        directory = letters.TASK_ROOT / self.letter_id
        tasks.write_status(directory, self.letter)
        for name, value in (('draft.json', {'paragraphs': []}),
                            ('input.json', {'selected_evidence': []}), ('identity.json', {})):
            (directory / name).write_text(json.dumps(value))
        self.url = '/jobs/job-a/onedrive'
        self.auth = self.mock(onedrive, 'access_token', return_value='fake-token')
        self.parent = self.mock(onedrive, 'parent_folder', return_value={'id': 'master'})
        self.folder = self.mock(onedrive, 'ensure_folder', return_value={
            'id': 'folder', 'folder': {}, 'webUrl': 'https://example.test/folder'})
        self.upload = self.mock(onedrive, 'upload_document', return_value={})

    def mock(self, obj, name, **kwargs):
        patcher = patch.object(obj, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def confirm(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        token = re.search(r'name="token" value="([^"]+)"', page.text)[1]
        return page, token

    def save(self, token, indexes=('0',), **extra):
        return self.client.post(self.url, data=dict(token=token, documents=list(indexes), reviewed='yes', **extra))

    def test_preview_has_destination_and_never_contacts_onedrive(self):
        page, _ = self.confirm()
        self.assertIn('Acme - Health - Data- Engineer', page.text)
        self.assertIn(documents.outgoing_filename('resume'), page.text)
        self.assertIn('Cover letter', page.text)
        self.auth.assert_not_called()
        self.upload.assert_not_called()

    def test_resume_uses_clean_filename_and_duplicate_click_is_skipped(self):
        _, token = self.confirm()
        self.assertEqual(self.save(token).status_code, 200)
        call = self.upload.call_args
        self.assertEqual(call.args[2:], (documents.outgoing_filename('resume'), b'reviewed resume'))
        self.assertEqual(self.save(token).status_code, 200)
        self.assertEqual(self.upload.call_count, 1)
        self.auth.assert_called_with(interactive=False)

    def test_letter_only_renders_without_requiring_resume(self):
        self.resume.unlink()
        _, token = self.confirm()
        def render(_draft, _evidence, _identity, _date, output):
            output.write_bytes(b'reviewed letter')
        renderer = self.mock(letters, 'render_docx', side_effect=render)
        self.assertEqual(self.save(token).status_code, 200)
        renderer.assert_called_once()
        self.assertEqual(self.upload.call_args.args[2], documents.outgoing_filename('cover_letter'))
        self.assertEqual(self.upload.call_args.args[3], b'reviewed letter')

    def test_bad_confirmation_review_or_selection_never_uploads(self):
        _, token = self.confirm()
        self.assertEqual(self.save('bad').status_code, 400)
        self.assertEqual(self.client.post(self.url, data={'token': token, 'documents': '0'}).status_code, 409)
        self.assertEqual(self.save(token, ()).status_code, 400)
        self.assertEqual(self.save(token, ('99',)).status_code, 400)
        self.assertEqual(self.save(token, ('0', '0')).status_code, 400)
        other = web.confirmation_signer.dumps({'action': 'onedrive_upload', 'job_id': 'job-b'})
        self.assertEqual(self.save(other).status_code, 400)
        self.auth.assert_not_called()

    def test_stale_resume_or_letter_is_rejected_before_network(self):
        _, token = self.confirm()
        self.resume.write_bytes(b'regenerated')
        self.assertEqual(self.save(token).status_code, 409)
        self.auth.assert_not_called()
        _, token = self.confirm()
        (letters.TASK_ROOT / self.letter_id / 'draft.json').write_text('{"changed":true}')
        self.assertEqual(self.save(token, ('1',)).status_code, 409)
        self.auth.assert_not_called()

    def test_regenerated_resume_is_another_version_in_same_folder(self):
        _, token = self.confirm()
        self.save(token)
        newer = self.root / 'resume-another-uid.docx'
        newer.write_bytes(b'new resume')
        self.status.update(resume_file=str(newer), resume_generated_at='20261203T130000Z')
        tasks.write_status(tasks.TASK_ROOT / self.resume_id, self.status)
        _, token = self.confirm()
        self.assertEqual(self.save(token).status_code, 200)
        self.assertEqual(self.upload.call_count, 2)
        self.assertEqual(self.upload.call_args.args[2], documents.outgoing_filename('resume'))
        self.assertEqual(self.folder.call_args_list[0].args[2], self.folder.call_args_list[2].args[2])
        self.assertNotEqual(self.folder.call_args_list[1].args[2], self.folder.call_args_list[3].args[2])

    def test_partial_failure_records_success_and_retry_skips_it(self):
        self.mock(letters, 'render_docx', side_effect=lambda *args: args[-1].write_bytes(b'letter'))
        _, token = self.confirm()
        self.upload.side_effect = [{}, onedrive.GraphError(503)]
        response = self.save(token, ('0', '1'))
        self.assertEqual(response.status_code, 502)
        self.assertIn(documents.outgoing_filename('resume'), response.text)
        self.upload.side_effect = None
        self.assertEqual(self.save(token, ('0', '1')).status_code, 200)
        self.assertEqual(self.upload.call_count, 3)

    def test_missing_metadata_uses_available_text_and_job_identifier(self):
        self.assertTrue(onedrive.job_folder_name(None, 'Engineer', 'one').startswith('Engineer - Job '))
        self.assertTrue(onedrive.job_folder_name('Acme', None, 'one').startswith('Acme - Job '))
        self.assertNotEqual(onedrive.job_folder_name(None, None, 'one'),
                            onedrive.job_folder_name(None, None, 'two'))

    def test_folder_uses_saved_source_metadata_when_job_metadata_is_missing(self):
        directory = letters.TASK_ROOT / self.letter_id
        (directory / 'input.json').write_text(json.dumps({'job': {'company': 'Source Co', 'title': 'Engineer'}}))
        job = {'job_key': 'job-a', 'title': 'Untitled posting', 'company': None}
        self.assertEqual(routes.folder_for_job(job, [('cover_letter', self.letter)]), 'Source Co - Engineer')
        job['company'] = 'Corrected Co'
        self.assertEqual(routes.folder_for_job(job, [('cover_letter', self.letter)]), 'Corrected Co - Engineer')
        source = self.root / 'source.json'
        source.write_text(json.dumps({'company': {'display_name': 'Raw Company'}}))
        job.update(company=None, detail_file=str(source), title='Analyst')
        self.assertEqual(routes.folder_for_job(job, []), 'Raw Company - Analyst')
