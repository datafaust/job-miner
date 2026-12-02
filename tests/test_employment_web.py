"""Exercise employment filtering and navigation against saved postings."""
import unittest

from tests import test_job_web
from job_tools import job_history


class EmploymentWebTests(unittest.TestCase):
    setUp = test_job_web.JobWebTests.setUp
    save_idealist = test_job_web.JobWebTests.save_idealist

    def test_badges_filters_and_navigation(self):
        keys={}
        for name, label in (('Contract role', 'Contract, Full-time'),
                            ('Part-time role', 'Part-time'), ('Unknown role', None)):
            key=self.save_idealist(name.replace(' ', ''), name)
            keys[name]=key
            with job_history._database() as db:
                path=db.execute('SELECT detail_file FROM processed_jobs WHERE job_key=?',(key,)).fetchone()[0]
            if label:
                with open(path, 'a') as posting:
                    posting.write('\nEmployment type: '+label+'\n')
        page=self.client.get('/?employment=contract').get_data(as_text=True)
        self.assertIn('Contract role', page)
        self.assertIn('Contract/Freelance', page)
        self.assertNotIn('Part-time role', page)
        self.assertNotIn('Unknown role', page)
        self.assertIn('employment=contract', page)
        self.assertIn('value="contract" selected', page)
        page=self.client.get('/?employment=full_time').get_data(as_text=True)
        self.assertIn('Contract role', page)
        self.assertNotIn('Part-time role', page)
        page=self.client.get('/?employment=unknown').get_data(as_text=True)
        self.assertIn('Unknown role', page)
        self.assertNotIn('Contract role', page)
        detail=self.client.get(f'/jobs/{keys["Contract role"]}?employment=contract').get_data(as_text=True)
        self.assertIn('employment=contract', detail)
        self.assertIn('Contract/Freelance', detail)
        self.assertIn('Full-time', detail)
