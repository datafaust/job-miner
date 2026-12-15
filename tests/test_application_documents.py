"""Names, immutable packages, and edited finals across download/export/application."""
import html
import io
import json
import os
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

from docx import Document

from tests import test_onedrive_web
from job_miner.workers import application as worker
from job_tools import application_documents as documents, application_forms as forms
from job_tools import cover_letters as letters, resume_web_tasks as tasks
import job_miner.web.app as web


class ApplicationDocumentTests(unittest.TestCase):
    setUp = test_onedrive_web.OneDriveWebTests.setUp
    mock = test_onedrive_web.OneDriveWebTests.mock
    confirm = test_onedrive_web.OneDriveWebTests.confirm
    save = test_onedrive_web.OneDriveWebTests.save

    def import_final(self, body=None, filename='edited.docx', **extra):
        page = self.client.get('/jobs/job-a/documents')
        token = re.search(r'name="token" value="([^"]+)"', page.text)[1]
        if body is None:
            stream = io.BytesIO()
            doc = Document()
            doc.add_paragraph('Reviewed edited resume')
            doc.save(stream)
            body = stream.getvalue()
        return self.client.post('/jobs/job-a/documents', data={'token': token, 'kind': 'resume', 'reviewed': 'yes',
            'document': (io.BytesIO(body), filename), **extra})

    def test_default_and_configured_outgoing_names(self):
        with patch.dict(os.environ, {'APPLICATION_FILENAME_PREFIX': 'fausto-lopez'}):
            self.assertEqual(documents.outgoing_filename('resume'), 'fausto-lopez-resume.docx')
            self.assertEqual(documents.outgoing_filename('cover_letter', '.pdf'), 'fausto-lopez-cover-letter.pdf')
        with patch.dict(os.environ, {'APPLICATION_FILENAME_PREFIX': '../Example Person/'}):
            self.assertEqual(documents.outgoing_filename('resume'), 'example-person-resume.docx')

    def test_download_has_clean_name_without_changing_original(self):
        page = self.client.get('/jobs/job-a/documents')
        url = html.unescape(re.search(r'href="([^"]+/documents/download\?[^"]+)"', page.text)[1])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'reviewed resume')
        self.assertIn(documents.outgoing_filename('resume'), response.headers['Content-Disposition'])
        self.assertEqual(self.resume.read_bytes(), b'reviewed resume')

    def test_edited_docx_is_available_first_downloadable_and_exported_exactly(self):
        self.assertEqual(self.import_final().status_code, 302)
        items = documents.available('job-a')
        edited = items[0]
        self.assertEqual(edited['source'], 'uploaded')
        expected = documents.content(edited, documents.read_document(edited, 'job-a'))
        with web.app.test_request_context():
            url = web.app.jinja_env.globals['document_download_url']('job-a', edited)
        self.assertEqual(self.client.get(url).data, expected)
        _, token = self.confirm()
        self.assertEqual(self.save(token).status_code, 200)
        self.assertEqual(self.upload.call_args.args[2:], (documents.outgoing_filename('resume'), expected))
        self.assertEqual(self.resume.read_bytes(), b'reviewed resume')

    def test_pdf_final_reaches_application_session_with_its_clean_name_and_exact_bytes(self):
        body = b'%PDF-1.7\nreviewed final fixture\n%%EOF\n'
        self.assertEqual(self.import_final(body, 'final.PDF').status_code, 302)
        self.job['url'] = 'https://job-boards.greenhouse.io/acme/jobs/123'
        page = self.client.get('/jobs/job-a/prepare-application')
        self.assertIn('Edited final', page.text)
        token = re.search(r'name="token" value="([^"]+)"', page.text)[1]
        with patch.object(forms, 'TASK_ROOT', self.root / 'applications'), patch(
            'job_miner.web.applications.subprocess.Popen'
        ) as spawn:
            response = self.client.post('/jobs/job-a/prepare-application', data=dict(
                token=token, target=self.job['url'], resume='0', reviewed='yes',
                first_name='Test', last_name='Applicant', email='test@example.test', answers='{}'))
            self.assertEqual(response.status_code, 302)
            spawn.assert_called_once()
            directory = forms.TASK_ROOT / response.location.rsplit('/', 1)[1]
            inputs = json.loads((directory / 'input.json').read_text())
            item = inputs['documents']['resume']
            self.assertEqual(item['filename'], documents.outgoing_filename('resume', '.pdf'))
            self.assertEqual((directory / item['filename']).read_bytes(), body)
        with patch('playwright.sync_api.sync_playwright') as manager, patch.object(
            forms, 'BROWSER_PROFILE', self.root / 'browser'
        ), patch.object(worker, 'prepare'), patch.object(worker, 'take_command', side_effect=[None, 'finish']):
            context = manager.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value
            page = context.pages.__getitem__.return_value
            context.pages = [page]
            page.is_closed.return_value = False
            status = {'target': self.job['url']}
            worker.browser_session(directory, status)
            self.assertEqual(status['state'], 'finished')
        _, token = self.confirm()
        self.assertEqual(self.save(token).status_code, 200)
        self.assertEqual(self.upload.call_args.args[2:], (documents.outgoing_filename('resume', '.pdf'), body))
        self.assertEqual(len(list(documents.PACKAGE_ROOT.glob('*/version-*'))), 1)

    def test_edited_cover_letter_exports_without_resume_or_generation(self):
        body = b'%PDF-1.7\nfinal cover letter fixture\n%%EOF\n'
        self.assertEqual(self.import_final(body, 'letter.pdf', kind='cover_letter').status_code, 302)
        self.resume.unlink()
        _, token = self.confirm()
        with patch.object(letters, 'render_docx') as renderer:
            self.assertEqual(self.save(token).status_code, 200)
        renderer.assert_not_called()
        self.assertEqual(self.upload.call_args.args[2:], (documents.outgoing_filename('cover_letter', '.pdf'), body))

    def test_upload_requires_review_valid_token_and_real_supported_file(self):
        self.assertEqual(self.import_final(reviewed='').status_code, 409)
        self.assertEqual(self.import_final(token='bad').status_code, 400)
        self.assertEqual(self.import_final(b'not a word file').status_code, 400)
        self.assertEqual(self.import_final(b'not pdf', 'final.pdf').status_code, 400)
        self.assertEqual(self.import_final(b'text', 'final.txt').status_code, 400)
        self.assertEqual(self.import_final(kind='other').status_code, 400)
        with patch('job_miner.web.documents.MAX_UPLOAD', 100):
            self.assertEqual(self.import_final(b'x' * 101).status_code, 413)
        self.auth.assert_not_called()

    def test_changed_or_cross_job_edited_document_is_rejected(self):
        self.import_final()
        item = documents.available('job-a')[0]
        with self.assertRaises(ValueError):
            documents.read_document(item, 'other-job')
        status = documents.read_document(item, 'job-a')
        path = documents.UPLOAD_ROOT / item['task_id'] / ('document' + status['suffix'])
        path.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            documents.package(self.job, [item])

    def test_package_reuses_rendered_bytes_and_preserves_versions(self):
        renderer = self.mock(letters, 'render_docx', side_effect=lambda *args: args[-1].write_bytes(b'letter'))
        items = documents.available('job-a')
        directory, manifest = documents.package(self.job, items)
        second, _ = documents.package(self.job, items)
        self.assertEqual(directory, second)
        renderer.assert_called_once()
        self.assertEqual((directory / documents.outgoing_filename('resume')).read_bytes(), b'reviewed resume')
        self.resume.write_bytes(b'new generation')
        newer, _ = documents.package(self.job, documents.available('job-a'))
        self.assertNotEqual(directory, newer)
        self.assertEqual(directory.parent, newer.parent)
        self.assertTrue((directory / 'manifest.json').exists())
        self.assertEqual(manifest['documents']['resume']['source']['task_id'], self.resume_id)

    def test_same_company_title_different_job_and_tampered_package(self):
        item = documents.available('job-a')[0]
        directory, _ = documents.package(self.job, [item])
        other_id = str(uuid4())
        other = dict(self.status, task_id=other_id, job_id='job-b')
        (tasks.TASK_ROOT / other_id).mkdir()
        tasks.write_status(tasks.TASK_ROOT / other_id, other)
        other_job = dict(self.job, job_key='job-b')
        other_dir, _ = documents.package(other_job, documents.available('job-b'))
        self.assertNotEqual(directory.parent, other_dir.parent)
        (directory / documents.outgoing_filename('resume')).write_bytes(b'local edit')
        with self.assertRaisesRegex(ValueError, 'package was edited'):
            documents.package(self.job, [item])

    def test_multiple_versions_of_one_kind_are_rejected(self):
        self.import_final()
        items = [item for item in documents.available('job-a') if item['kind'] == 'resume']
        with self.assertRaisesRegex(ValueError, 'at most one'):
            documents.package(self.job, items)
