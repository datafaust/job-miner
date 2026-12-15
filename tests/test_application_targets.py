"""Destination discovery must not choose another employer or an ambiguous role."""
import unittest
from unittest.mock import Mock

from job_tools.application_targets import discover_greenhouse


TARGET = 'https://job-boards.greenhouse.io/twilio/jobs/8044650'


class ApplicationTargetTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(company='Twilio', title='Senior Analytics Engineer',
                        url='https://weworkremotely.com/remote-jobs/twilio-senior-analytics-engineer')
        self.match = {**self.job, 'url': TARGET, 'availability': 'open'}

    def discover(self, *candidates):
        return discover_greenhouse(self.job, lambda: candidates)

    def test_direct_hosted_url_takes_priority_without_loading_jobs(self):
        saved_jobs = Mock(side_effect=AssertionError('unnecessary lookup'))
        target, _ = discover_greenhouse(self.match, saved_jobs)
        self.assertEqual(target, TARGET + '#application')
        saved_jobs.assert_not_called()

    def test_matches_saved_company_and_title_and_explains_provenance(self):
        target, note = self.discover({**self.match, 'company': ' TWILIO ',
                                     'title': ' Senior  Analytics Engineer '})
        self.assertEqual(target, TARGET + '#application')
        self.assertIn('same company and job title', note)
        self.assertIn('location', note)

    def test_other_employers_titles_closed_and_unsupported_urls_do_not_match(self):
        for changes in ({'company': 'Other'}, {'title': 'Analytics Engineer'},
                        {'availability': 'closed'}, {'url': 'https://example.org/jobs/123'},
                        {'url': 'https://job-boards.greenhouse.io.evil.example/twilio/jobs/1'}):
            with self.subTest(changes=changes):
                self.assertEqual(self.discover({**self.match, **changes})[0], '')
        for field in ('company', 'title'):
            self.job[field] = None
            self.assertEqual(self.discover(self.match)[0], '')

    def test_distinct_job_ids_require_manual_selection(self):
        target, note = self.discover(self.match, {**self.match, 'url': TARGET + '1'})
        self.assertEqual(target, '')
        self.assertIn('Multiple', note)

    def test_tracking_and_alternate_host_duplicates_share_identity(self):
        target, _ = self.discover(self.match, {**self.match, 'url':
            'https://boards.greenhouse.io/twilio/jobs/8044650?source=rss'})
        self.assertEqual(target, TARGET + '#application')

    def test_no_match_explains_that_greenhouse_was_not_detected(self):
        target, note = self.discover()
        self.assertEqual(target, '')
        self.assertIn('has not detected Greenhouse', note)
