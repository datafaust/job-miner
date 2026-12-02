"""Regression coverage for capitalization in rendered cover letter signatures."""
import tempfile
import unittest
from pathlib import Path

from docx import Document

from job_tools.cover_letters import render_docx


class CoverLetterSignatureTests(unittest.TestCase):
    def test_signature_capitalizes_each_name(self):
        paragraph = 'This experience would help me contribute to your team. ' * 8
        draft = {
            'paragraphs': [
                {'text': paragraph, 'source_ids': ['source-one']}
                for _ in range(3)
            ],
            'review_notes': [],
        }
        evidence = [{'id': 'source-one'}]
        for name in ('FAUSTO LOPEZ', 'fausto lopez', 'Fausto Lopez'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'cover-letter.docx'
                identity = {'name': name}
                render_docx(draft, evidence, identity, 'December 2, 2026', output)
                paragraphs = [p.text for p in Document(output).paragraphs]
                self.assertEqual(paragraphs[-2:], ['Sincerely,', 'Fausto Lopez'])
                self.assertEqual(paragraphs[0], name)
                self.assertEqual(identity['name'], name)


if __name__ == '__main__':
    unittest.main()
