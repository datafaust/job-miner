"""Application preparation boundaries; all browser traffic uses local fixtures."""
import fcntl
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import job_miner.web.app as web
from job_miner.workers import application as worker
from job_tools import application_forms as forms, cover_letters as letters, resume_web_tasks as tasks
from job_tools import application_documents as documents

TARGET = 'https://job-boards.greenhouse.io/acme/jobs/123'


class ApplicationPreparationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = {'job_key': 'job-a', 'title': 'Engineer', 'company': 'Acme', 'url': TARGET}
        for obj, name, value in (
            (forms, 'TASK_ROOT', self.root / 'applications'),
            (forms, 'PROFILE_PATH', self.root / 'profile.json'),
            (forms, 'BROWSER_PROFILE', self.root / 'browser'),
            (tasks, 'TASK_ROOT', self.root / 'resumes'),
            (letters, 'TASK_ROOT', self.root / 'letters'),
            (documents, 'UPLOAD_ROOT', self.root / 'finals'),
            (documents, 'PACKAGE_ROOT', self.root / 'packages'),
            (web, '_job', lambda job_id: self.job if job_id == 'job-a' else None),
        ):
            self.enterContext(patch.object(obj, name, value))
        self.spawn = self.enterContext(patch('job_miner.web.applications.subprocess.Popen'))
        self.client = web.app.test_client()
        self.resume_id = str(uuid4())
        self.resume = self.root / 'rendered.docx'
        self.resume.write_bytes(b'reviewed resume')
        directory = tasks.TASK_ROOT / self.resume_id
        directory.mkdir(parents=True)
        tasks.write_status(directory, dict(task_id=self.resume_id, job_id='job-a',
            created_at=tasks.now_utc(), resume_generated_at='20261208T120000Z',
            resume_file=str(self.resume), state='ready_for_review'))
        self.url = '/jobs/job-a/prepare-application'

    def confirm(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        return re.search(r'name="token" value="([^"]+)"', page.text)[1]

    def start(self, token=None, **extra):
        return self.client.post(self.url, data={
            'token': token or self.confirm(), 'target': TARGET, 'resume': '0',
            'reviewed': 'yes', 'first_name': 'Test', 'last_name': 'Applicant',
            'email': 'applicant@example.test', 'answers': '{}', **extra})

    def directory(self, response):
        return forms.TASK_ROOT / response.location.rsplit('/', 1)[1]

    def test_preview_is_read_only_and_requires_generated_resume(self):
        self.confirm()
        self.spawn.assert_not_called()
        self.assertFalse(forms.TASK_ROOT.exists())
        self.resume.unlink()
        self.assertIn('Render a tailored resume', self.client.get(self.url).text)
        self.assertEqual(self.client.get('/jobs/missing/prepare-application').status_code, 404)

    def test_start_pins_documents_profile_and_replay_does_not_spawn_twice(self):
        token = self.confirm()
        response = self.start(token, remember='yes')
        self.assertEqual(response.status_code, 302)
        directory = self.directory(response)
        self.assertEqual((directory / documents.outgoing_filename('resume')).read_bytes(), self.resume.read_bytes())
        inputs = json.loads((directory / 'input.json').read_text())
        self.assertEqual(inputs['documents']['resume']['sha256'], letters.digest(self.resume))
        self.assertEqual(inputs['profile']['email'], 'applicant@example.test')
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(forms.PROFILE_PATH.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.start(token).location, response.location)
        self.spawn.assert_called_once()
        self.assertIn('Application browser', self.client.get(response.location).text)

    def test_start_checks_token_destination_review_profile_and_document_types(self):
        self.assertEqual(self.start('bad').status_code, 400)
        other = web.confirmation_signer.dumps({'action': 'prepare_application', 'job_id': 'other'})
        self.assertEqual(self.start(other).status_code, 400)
        for data in ({'reviewed': ''}, {'target': 'http://127.0.0.1/admin'},
                     {'resume': '999'}, {'cover_letter': '0'}, {'answers': '[]'},
                     {'email': ''}, {'answers': '{"Privacy consent":"Yes"}'}):
            with self.subTest(data=data):
                self.assertEqual(self.start(**data).status_code, 409)
        self.spawn.assert_not_called()

    def test_changed_resume_hash_and_job_binding_rejected_before_spawn(self):
        directory = tasks.TASK_ROOT / self.resume_id
        status = tasks.read_status(directory)
        status['render_snapshot'] = {'resume_sha256': letters.digest(self.resume)}
        tasks.write_status(directory, status)
        token = self.confirm()
        self.resume.write_bytes(b'changed')
        self.assertEqual(self.start(token).status_code, 409)
        self.resume.write_bytes(b'reviewed resume')
        token = self.confirm()
        status['job_id'] = 'job-b'
        tasks.write_status(directory, status)
        self.assertEqual(self.start(token).status_code, 409)
        self.spawn.assert_not_called()

    def test_spawn_failure_shows_recoverable_status(self):
        self.spawn.side_effect = OSError('cannot spawn')
        response = self.start()
        self.assertEqual(tasks.read_status(self.directory(response))['state'], 'failed')

    def test_optional_cover_letter_is_rendered_and_pinned_from_the_selected_version(self):
        task_id = str(uuid4())
        directory = letters.TASK_ROOT / task_id
        directory.mkdir(parents=True)
        tasks.write_status(directory, dict(task_id=task_id, job_id='job-a',
            created_at=tasks.now_utc(), state='ready_for_review'))
        for filename, value in (('draft.json', {'paragraphs': []}),
                                ('input.json', {'selected_evidence': []}), ('identity.json', {})):
            (directory / filename).write_text(json.dumps(value))
        with patch.object(letters, 'render_docx', side_effect=lambda *args: args[-1].write_bytes(b'letter')):
            response = self.start(cover_letter='1')
        self.assertEqual(response.status_code, 302)
        self.assertEqual((self.directory(response) / documents.outgoing_filename('cover_letter')).read_bytes(), b'letter')

    def test_session_commands_require_bound_token_and_do_not_mutate_worker_status(self):
        response = self.start()
        directory = self.directory(response)
        task_id = directory.name
        url = response.location + '/control'
        token = web.confirmation_signer.dumps({'application_control': task_id})
        self.assertEqual(self.client.post(url, data={'action': 'cancel'}).status_code, 400)
        self.assertEqual(self.client.post(url, data={'token': token, 'action': 'submit'}).status_code, 400)
        self.assertEqual(self.client.post(url, data={'token': token, 'action': 'resume'}).status_code, 409)
        self.assertEqual(self.client.post(url, data={'token': token, 'action': 'cancel'}).status_code, 302)
        self.assertEqual(worker.take_command(directory), 'cancel')
        self.assertEqual(tasks.read_status(directory)['state'], 'queued')
        self.assertIsNone(worker.take_command(directory))

    def test_stale_worker_is_reported_and_session_id_is_validated(self):
        response = self.start()
        directory = self.directory(response)
        status = tasks.read_status(directory)
        status['heartbeat'] = time.time() - 100
        tasks.write_status(directory, status)
        page = self.client.get(response.location)
        self.assertIn('stopped responding', page.text)
        self.assertNotIn('http-equiv="refresh"', page.text)
        self.assertEqual(self.client.get('/application-session/not-a-uuid').status_code, 404)

    def test_worker_cancel_before_start_and_global_session_lock(self):
        response = self.start()
        directory = self.directory(response)
        (directory / 'command.json').write_text('{"action":"cancel"}')
        with patch.object(worker, 'browser_session') as browser:
            worker.run(directory.name)
            worker.run(directory.name)
            browser.assert_not_called()
        self.assertEqual(tasks.read_status(directory)['state'], 'cancelled')
        response = self.start()
        directory = self.directory(response)
        with (forms.TASK_ROOT / 'browser.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(worker, 'browser_session') as browser:
                worker.run(directory.name)
                browser.assert_not_called()
        self.assertIn('Another application browser', tasks.read_status(directory)['message'])

    def test_worker_failure_has_no_sensitive_exception_text(self):
        response = self.start()
        directory = self.directory(response)
        with patch.object(worker, 'browser_session', side_effect=RuntimeError('secret-token')):
            worker.run(directory.name)
        self.assertEqual(tasks.read_status(directory)['state'], 'failed')
        self.assertNotIn('secret-token', (directory / 'status.json').read_text())


class ApplicationProfileTests(unittest.TestCase):
    def test_supported_urls_and_rejection_of_other_destinations(self):
        for url in (TARGET, 'https://boards.greenhouse.io/acme/jobs/123?gh_src=abc',
                    'https://boards.eu.greenhouse.io/embed/job_app?for=acme&token=123'):
            self.assertTrue(forms.greenhouse_url(url).endswith('#application'))
        for url in ('http://boards.greenhouse.io/acme/jobs/123',
                    'https://boards.greenhouse.io.evil.test/acme/jobs/123',
                    'https://user@boards.greenhouse.io/acme/jobs/123',
                    'https://boards.greenhouse.io:123/acme/jobs/123',
                    'https://boards.greenhouse.io/acme',
                    'https://boards.greenhouse.io/embed/job_app?for=acme&token=x'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                forms.greenhouse_url(url)

    def test_manual_only_answers_and_invalid_profiles(self):
        for profile in ([], {'first_name': 4}, {'answers': []},
                        {'answers': {'Gender': 'Other'}}, {'answers': {'I certify': 'Yes'}}):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                forms.validate_profile(profile)


class GreenhouseBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Install Playwright to run browser fixture tests.')
        cls.playwright = sync_playwright().start()
        if not Path(cls.playwright.chromium.executable_path).exists():
            cls.playwright.stop()
            raise unittest.SkipTest('Run python -m playwright install chromium for browser fixture tests.')
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        fixture = (Path(__file__).parent / 'fixtures/greenhouse_application.html').read_text()
        self.context.route('**/*', lambda route: route.fulfill(content_type='text/html', body=fixture))
        self.page.goto(TARGET)
        self.profile = forms.validate_profile(dict(first_name='Test', last_name='Applicant',
            email='applicant@example.test', phone='5551234567', country='United States',
            location='New York, New York, United States', linkedin='https://example.test/profile',
            answers={'Will you require sponsorship?': 'No', 'Why are you interested?': 'Approved response.'}))

    def test_native_actions_uploads_parser_dropdowns_and_manual_fields_without_submission(self):
        docs = {}
        for kind in ('resume', 'cover_letter'):
            docs[kind] = self.root / (kind + '.docx')
            docs[kind].write_bytes(b'fixture document')
        report = forms.fill_form(forms.application_frame(self.page), self.profile, docs)
        self.assertEqual(self.page.locator('#email').input_value(), 'applicant@example.test')
        self.assertEqual(self.page.locator('#first_name').input_value(), 'Test')
        self.assertEqual(self.page.locator('#country').input_value(), 'US')
        self.assertEqual(self.page.locator('.select__single-value').inner_text(), self.profile['location'])
        self.assertEqual(self.page.locator('#question_2').input_value(), 'no')
        self.assertEqual(self.page.locator('#question_3').input_value(), 'Approved response.')
        self.assertEqual(self.page.locator('#question_4').input_value(), '')
        self.assertEqual(self.page.locator('#gender').input_value(), '')
        self.assertFalse(self.page.locator('#privacy').is_checked())
        self.assertEqual(self.page.evaluate('window.submissions'), 0)
        self.assertEqual(len(report['attached']), 2)
        self.assertTrue(any('Favorite programming language' in item for item in report['attention']))

    def test_ambiguous_or_missing_options_are_reported(self):
        self.profile['country'] = 'Not an option'
        self.profile['location'] = 'Not a location'
        report = forms.fill_form(self.page, self.profile, {'resume': self.root / 'missing.docx'})
        self.assertTrue(any('Check field: Country' in item for item in report['attention']))
        self.assertTrue(any('Check field: Location' in item for item in report['attention']))
        self.assertTrue(any('attachment' in item for item in report['attention']))
        self.assertEqual(self.page.evaluate('window.submissions'), 0)

    def test_external_redirect_is_not_filled(self):
        self.page.goto('https://external.example.test/jobs/123')
        with self.assertRaises(ValueError):
            forms.application_frame(self.page, timeout=100)
        self.assertEqual(self.page.locator('#email').input_value(), '')

    def test_different_greenhouse_job_is_not_filled(self):
        self.page.goto(TARGET.replace('/123', '/456'))
        with self.assertRaises(ValueError):
            forms.application_frame(self.page, timeout=100, expected_url=TARGET)
        self.assertEqual(self.page.locator('#email').input_value(), '')

    def test_unsupported_form_is_rejected_before_upload(self):
        self.page.locator('form').evaluate('(el) => el.replaceWith(...el.childNodes)')
        document = self.root / 'resume.docx'
        document.write_bytes(b'resume')
        with self.assertRaises(ValueError):
            forms.fill_form(self.page, self.profile, {'resume': document})
        self.assertEqual(self.page.locator('#resume').evaluate('(el) => el.files.length'), 0)

    def test_worker_keeps_the_live_browser_until_finish_and_does_not_mark_applied(self):
        directory = self.root / 'request'
        directory.mkdir()
        profile_dir = self.root / 'browser-profile'
        (directory / 'resume.docx').write_bytes(b'resume')
        (directory / 'input.json').write_text(json.dumps(dict(profile=self.profile,
            documents={'resume': {'sha256': letters.digest(directory / 'resume.docx')}})))
        status = dict(target=TARGET, state='queued')
        states = []

        def command(_directory):
            states.append(status['state'])
            if status['state'] in ('ready_for_review', 'needs_attention'):
                self.assertFalse(self.page.is_closed())
                # First review tick leaves the browser alive; second finishes it.
                return 'finish' if states.count(status['state']) == 2 else None
            return None

        with patch('playwright.sync_api.sync_playwright') as manager, patch.object(
            forms, 'BROWSER_PROFILE', profile_dir
        ), patch.object(worker, 'take_command', side_effect=command):
            manager.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value = self.context
            worker.browser_session(directory, status)
        self.assertTrue(self.page.is_closed())
        self.assertEqual(status['state'], 'finished')
        self.assertGreaterEqual(states.count('needs_attention'), 2)
        self.assertNotIn('applied_on', status)

    def test_worker_rejects_changed_pinned_document_before_launching_browser(self):
        directory = self.root / 'request'
        directory.mkdir()
        (directory / 'resume.docx').write_bytes(b'changed')
        (directory / 'input.json').write_text(json.dumps(dict(profile=self.profile,
            documents={'resume': {'sha256': 'different'}})))
        with patch('playwright.sync_api.sync_playwright') as manager, self.assertRaises(ValueError):
            worker.browser_session(directory, dict(target=TARGET))
        manager.assert_not_called()
