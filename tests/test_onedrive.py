import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from job_tools import onedrive
from job_miner.cli.onedrive import main


class OneDriveTests(unittest.TestCase):
    def test_folder_names_cannot_escape_parent(self):
        self.assertEqual(onedrive.folder_name('../Acme/', 'Product: Lead'), '-Acme- - Product- Lead')
        with self.assertRaises(ValueError):
            onedrive.folder_name('...', 'Lead')

    def test_connect_missing_parent_does_not_create_it(self):
        with patch.object(onedrive, 'graph', return_value=None) as request:
            with self.assertRaisesRegex(ValueError, 'No files uploaded'):
                onedrive.parent_folder(MagicMock())
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[1], 'GET')

    def test_unreviewed_upload_never_authenticates(self):
        with patch.object(onedrive, 'access_token') as auth:
            with self.assertRaises(SystemExit):
                main(['upload', '--company', 'Acme', '--position', 'Lead',
                               '--resume', 'resume.docx', '--cover-letter', 'letter.docx'])
            auth.assert_not_called()

    def test_upload_preserves_versions_and_reuses_folder(self):
        folder = {'id': 'job', 'folder': {}, 'webUrl': 'https://example.test/job'}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'document.docx'
            source.write_bytes(b'docx bytes')
            with patch.object(onedrive, 'graph', return_value=folder) as request:
                onedrive.upload(MagicMock(), {'id': 'parent'}, 'Acme', 'Lead', source, source)
                first = request.call_args_list
                self.assertEqual([call.args[1] for call in first], ['GET', 'GET', 'PUT', 'PUT'])
                self.assertIn('fausto-lopez-resume.docx', first[2].args[2])
                self.assertIn('fausto-lopez-cover-letter.docx', first[3].args[2])
                self.assertEqual(first[2].kwargs['params']['@microsoft.graph.conflictBehavior'], 'fail')
                onedrive.upload(MagicMock(), {'id': 'parent'}, 'Acme', 'Lead', source, source)
                self.assertNotEqual(first[1].args[2], request.call_args_list[5].args[2])

    def test_http_error_does_not_expose_response(self):
        session = MagicMock()
        session.request.return_value.ok = False
        session.request.return_value.status_code = 403
        session.request.return_value.text = 'private response'
        with self.assertRaisesRegex(ValueError, r'HTTP 403') as error:
            onedrive.graph(session, 'GET', '/me/drive')
        self.assertNotIn('private response', str(error.exception))
