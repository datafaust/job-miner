import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from job_tools import job_history, prospects, wwr
from job_tools.availability import check_page
from job_tools.resume_inputs import load_posting

FIXTURE = Path(__file__).parent / "fixtures" / "wwr.rss"


class WWRTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        db = patch.object(job_history, "HISTORY_DB_PATH", self.root / "history.sqlite3")
        db.start()
        self.addCleanup(db.stop)
        self.payload = FIXTURE.read_bytes()
        self.jobs = wwr.parse_wwr_feed(self.payload)

    def test_parse_normalize_and_preserve_original(self):
        self.assertEqual(len(self.jobs), 4)
        first, contract = self.jobs[:2]
        self.assertEqual(first["title"], "Python Engineer")
        self.assertEqual(first["company_name"], "Example & Co")
        self.assertEqual(first["publication_date"], "2026-11-30T22:00:34+00:00")
        self.assertEqual(first["category"], "Back-End Programming")
        self.assertEqual(first["candidate_required_location"], "USA Only")
        self.assertEqual(first["employment_type"], "Full-Time")
        self.assertIsNone(first["salary"])
        self.assertIn("expires_at", first["_rss_item"])
        self.assertIn("logo.png", first["_rss_item"])
        self.assertEqual(contract["id"], "opaque-stable-id-42")
        self.assertIn("$80 - $100", contract["salary"])

    def test_optional_metadata_and_url_fallback(self):
        job = self.jobs[2]
        self.assertEqual(job["id"], job["url"])
        for key in ("company_name", "category", "publication_date", "candidate_required_location", "employment_type", "salary"):
            self.assertIsNone(job[key], key)
        self.assertFalse(wwr.preferred_engagement(job))
        missing_link = self.payload.replace(b'<link>https://weworkremotely.com/remote-jobs/example-python-engineer?utm_source=rss</link>', b'')
        self.assertEqual(wwr.parse_wwr_feed(missing_link)[0]["url"], self.jobs[0]["url"])
        invalid_date = self.payload.replace(b'Mon, 30 Nov 2026 22:00:34 +0000', b'unknown')
        self.assertIsNone(wwr.parse_wwr_feed(invalid_date)[0]["publication_date"])

    def test_stable_urls_duplicate_ingestion_and_existing_consumers(self):
        job = self.jobs[1]
        text = wwr.save_wwr_job(job, self.root / "jobs")
        self.assertIn("Source: We Work Remotely", text)
        self.assertIn(job["url"], text)
        self.assertTrue(job_history.is_processed(job["url"] + '/?utm_campaign=test'))
        with self.assertRaisesRegex(ValueError, "already processed"):
            wwr.save_wwr_job(job, self.root / "jobs")
        path = next((self.root / "jobs").glob("*.json"))
        self.assertEqual(json.loads(path.read_text()), job)
        posting = load_posting(path)
        self.assertEqual(posting["source"], "wwr")
        self.assertIn("Contract", posting["posting_text"])
        facts = prospects.list_prospects()[0]
        self.assertEqual(facts["source"], "We Work Remotely")
        self.assertEqual(facts["remote_status"], "remote")
        self.assertEqual(facts["location"], "Anywhere in the World")
        self.assertEqual(facts["salary_range"], job["salary"])
        self.assertNotIn(job["url"], [x["link"] for x in wwr.wwr_candidates(self.jobs, "python")])
        duplicate = {**self.jobs[0], "url": self.jobs[0]["url"] + '/?ref=feed'}
        self.assertEqual(len(wwr.wwr_candidates([self.jobs[0], duplicate], "python")), 1)

    def test_explicit_engagement_priority_and_relevance(self):
        self.assertFalse(wwr.preferred_engagement(self.jobs[0]))
        self.assertTrue(wwr.preferred_engagement(self.jobs[1]))
        for label in ("Freelance", "Consulting", "Fractional", "Part-Time"):
            self.assertTrue(wwr.preferred_engagement({"employment_type": label}))
        with patch.object(wwr, "LIMITS", replace(wwr.LIMITS, wwr_jobs_per_run=1)):
            self.assertEqual(wwr.wwr_candidates(self.jobs, "python")[0]["job"], self.jobs[1])
        self.assertEqual(wwr.wwr_candidates(self.jobs, "data analyst"), [])
        self.assertEqual(wwr.wwr_candidates(self.jobs, "remote jobs"), [])

    def test_malformed_xml_invalid_items_and_size_limit(self):
        for payload in (b'<rss>', b'<html/>'):
            with self.assertRaises(ValueError):
                wwr.parse_wwr_feed(payload)
        bad = self.payload.replace(b'https://weworkremotely.com/remote-jobs/', b'https://other.example/jobs/')
        self.assertEqual(wwr.parse_wwr_feed(bad), [])
        with patch.object(wwr, "urlopen") as get:
            get.return_value.__enter__.return_value.read.return_value = b'x' * (wwr.MAX_FEED_BYTES + 1)
            with self.assertRaisesRegex(ValueError, "size limit"):
                wwr.fetch_wwr_jobs(cache_path=None)
            get.return_value.__enter__.return_value.read.assert_called_once_with(wwr.MAX_FEED_BYTES + 1)

    def test_http_failures_and_cache(self):
        cache = self.root / "wwr.rss"
        with patch.object(wwr, "urlopen") as get:
            get.return_value.__enter__.return_value.read.return_value = self.payload
            self.assertEqual(wwr.fetch_wwr_jobs(cache_path=cache), self.jobs)
            self.assertEqual(wwr.fetch_wwr_jobs(cache_path=cache), self.jobs)
            get.assert_called_once()
            self.assertEqual(get.call_args.args[0].full_url, wwr.FEED_URL)
            self.assertEqual(get.call_args.kwargs["timeout"], 25)
        for error in (URLError("offline"), HTTPError(wwr.FEED_URL, 503, "Unavailable", {}, None), TimeoutError()):
            with self.subTest(error=error), patch.object(wwr, "urlopen", side_effect=error), patch.object(wwr, "REFRESH_SECONDS", -1):
                with self.assertRaises(OSError):
                    wwr.fetch_wwr_jobs(cache_path=cache)
                self.assertEqual(cache.read_bytes(), self.payload)
        with patch.object(wwr, "urlopen") as get, patch.object(wwr, "REFRESH_SECONDS", -1):
            get.return_value.__enter__.return_value.read.return_value = b'<rss>'
            with self.assertRaisesRegex(ValueError, "malformed"):
                wwr.fetch_wwr_jobs(cache_path=cache)
            self.assertEqual(cache.read_bytes(), self.payload)

    def test_availability_never_requests_individual_pages(self):
        job = self.jobs[0]
        wwr.save_wwr_job(job, self.root)
        with patch("job_tools.availability.requests.get") as get:
            result = check_page({"job_key": job_history.job_key(job["url"]), "url": job["url"]})
        get.assert_not_called()
        self.assertEqual(result, "unknown")


if __name__ == "__main__":
    unittest.main()
