"""Employment tags require explicit signals, not incidental contract language."""
import json
import tempfile
import unittest
from pathlib import Path

from job_tools.employment import classify, employment_tags


class EmploymentTests(unittest.TestCase):
    def test_structured_fields_and_independent_contract_hours(self):
        for metadata, expected in ((['FullTime'], ('full_time',)),
                                   (['part_time'], ('part_time',)),
                                   (['Contract', 'Full-time'], ('contract', 'full_time')),
                                   (['Freelance'], ('contract',))):
            with self.subTest(metadata=metadata):
                self.assertEqual(classify(metadata=metadata), expected)
        self.assertEqual(classify(metadata=['FullTime'], title='Part-time Analyst'), ('full_time',))
        self.assertEqual(classify(metadata=['FullTime'], text='Job type: Contract'), ('contract', 'full_time'))

    def test_explicit_labels_titles_and_duration(self):
        for text in ('Employment type: Contract', 'Job Type:\nContract/Freelance',
                     'This is a 6-month contract.', 'This is a six month contract.'):
            with self.subTest(text=text):
                self.assertEqual(classify(text=text), ('contract',))
        for title in ('Data Analyst (Contract)', 'Data Analyst - Contract',
                      'Freelance Data Analyst', 'Data Analyst Contractor'):
            with self.subTest(title=title):
                self.assertEqual(classify(title=title), ('contract',))
        self.assertEqual(classify(text='Job Type: Contract, Full-time'), ('contract', 'full_time'))

    def test_incidental_mentions_and_unknowns_do_not_imply_contract(self):
        for title, text in (('Contract Manager', 'Manage contracts and work with contractors.'),
                            ('Analyst', 'Collaborate with our full-time and freelance teams.'),
                            ('Contract Analyst', 'Negotiate vendor contracts.'),
                            ('Analyst', 'We do not offer contract roles.'),
                            ('Analyst', '')):
            with self.subTest(title=title, text=text):
                self.assertEqual(classify(title=title, text=text), ('unknown',))

    def test_saved_metadata_and_changed_postings_refresh_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'job.json'
            job={'position':'Analyst', 'employmentType':'FullTime', 'description':'Build dashboards.'}
            path.write_text(json.dumps(job))
            self.assertEqual(employment_tags(path, 'Analyst'), ('full_time',))
            job['employmentType']='Contract'
            path.write_text(json.dumps(job)+'\n')
            self.assertEqual(employment_tags(path, 'Analyst'), ('contract',))
            path.unlink()
            self.assertEqual(employment_tags(path, 'Analyst'), ('unknown',))
