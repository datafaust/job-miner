"""Check employer evidence and company recovery for pasted postings."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_tools import job_history, manual_jobs, prospects
from job_tools.company import extract_company
from job_tools.resume_inputs import load_saved_posting


POSTING = (
    "Senior Analytics Engineer, Regulatory Reporting\r\n"
    "United States/Remote\r\n\r\n"
    "At Underdog, we make sports more fun.\r\n"
    "Use dbt, Slack, Claude and ChatGPT.\r\n"
    "Underdog is an equal opportunity employer and doesn't discriminate."
)


class CompanyExtractionTests(unittest.TestCase):
    def test_explicit_employer_statements(self):
        for text, company in (
            (POSTING, "Underdog"),
            ("At Acme, Inc., we're building tools.", "Acme, Inc."),
            ("Example Labs is an equal-opportunity employer.", "Example Labs"),
            ("At Example Labs, we build tools.\nEXAMPLE LABS is an equal opportunity employer.", "Example Labs"),
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_company(text), company)

    def test_missing_generic_or_conflicting_employers_stay_empty(self):
        for text in (
            "Experience with Amazon, Google, and Microsoft.\nWork with our customers at Acme.",
            "At our company, we build tools.",
            "The company is an equal opportunity employer.",
            "At scale, we process billions of events.",
            "At Acme, we build tools.\nOther Co is an equal opportunity employer.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(extract_company(text))

    def test_manual_parser_prioritizes_explicit_fields_and_title(self):
        self.assertEqual(manual_jobs.parse_posting(POSTING)["company"], "Underdog")
        labelled = "Job title: Engineer\nCompany: Recruiting Co\n" + POSTING
        self.assertEqual(manual_jobs.parse_posting(labelled)["company"], "Recruiting Co")
        title = "Engineer at Recruiting Co\n" + POSTING
        self.assertEqual(manual_jobs.parse_posting(title)["company"], "Recruiting Co")

    def test_legacy_manual_jobs_recover_company_without_changing_source(self):
        for without_url in (False, True):
            with self.subTest(without_url=without_url), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(job_history, "HISTORY_DB_PATH", root / "history.sqlite3"), \
                     patch.object(manual_jobs, "JOBS_DIR", root / "jobs"):
                    # Model a posting saved before description extraction existed.
                    with patch.object(manual_jobs, "extract_company", return_value=None):
                        key = manual_jobs.save_posting(
                            POSTING, "https://job-boards.greenhouse.io/underdog/jobs/4727925005",
                            without_url=without_url,
                        )
                    self.assertIsNone(prospects.list_prospects()[0]["company"])
                    url, filename = job_history.saved_job(key)
                    path = Path(filename)
                    original = path.read_bytes()
                    self.assertEqual(prospects.backfill(), 1)
                    self.assertEqual(prospects.list_prospects()[0]["company"], "Underdog")
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(load_saved_posting(key)["posting_text"], POSTING)
                    with job_history._database() as connection:
                        connection.execute("UPDATE prospective_jobs SET company = 'User correction' WHERE job_key = ?", (key,))
                    prospects.extract_and_save(url, path)
                    self.assertEqual(prospects.list_prospects()[0]["company"], "User correction")

    def test_resume_brief_does_not_acquire_an_employer_during_backfill(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(job_history, "HISTORY_DB_PATH", root / "history.sqlite3"), \
                 patch.object(manual_jobs, "JOBS_DIR", root / "jobs"):
                manual_jobs.save_posting(POSTING, input_kind="resume_brief", title="Consultant")
                self.assertEqual(prospects.backfill(), 1)
                self.assertIsNone(prospects.list_prospects()[0]["company"])


if __name__ == "__main__":
    unittest.main()
