"""Public feed pagination, shared filtering, and saved-source consumers."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from job_tools import availability, job_history, prospects
from job_tools.resume_inputs import load_posting
from job_tools.job_stats import source_counts
from job_tools.smartrecruiters import (
    fetch_smartrecruiters_jobs, load_smartrecruiters_boards,
    save_smartrecruiters_job, smartrecruiters_candidates,
)


def posting(identifier="123", city="New York", country="us", remote=False, hybrid=False):
    return {
        "id": identifier, "name": "Data Analyst", "active": True, "visibility": "PUBLIC",
        "company": {"identifier": "Acme", "name": "Acme"},
        "location": {"city": city, "region": "NY", "country": country,
                     "remote": remote, "hybrid": hybrid},
        "postingUrl": f"https://jobs.smartrecruiters.com/Acme/{identifier}-data-analyst",
        "applyUrl": f"https://jobs.smartrecruiters.com/Acme/{identifier}-data-analyst?oga=true",
        "releasedDate": "2026-12-20T00:00:00Z",
        "jobAd": {"sections": {
            "companyDescription": {"title": "Company Description", "text": "<p>Technology company</p>"},
            "jobDescription": {"title": "Job Description", "text": "<p>Analyze data with SQL &amp; Python.</p>"},
            "qualifications": {"title": "Qualifications", "text": "<ul><li>SQL experience</li></ul>"},
            "additionalInformation": {"title": "Additional Information", "text": "<p>$90,000 - $120,000</p>"},
        }},
    }


def response(data, status=200):
    result = Mock(status_code=status)
    result.json.return_value = data
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(response=result)
    return result


def page(jobs, offset=0, total=None):
    return response({"content": jobs, "offset": offset, "limit": 100,
                     "totalFound": len(jobs) if total is None else total})


class SmartRecruitersTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        db = patch.object(job_history, "HISTORY_DB_PATH", self.directory / "history.sqlite3")
        db.start()
        self.addCleanup(db.stop)

    def test_config_and_invalid_identifiers(self):
        self.assertEqual([b["board"] for b in load_smartrecruiters_boards()],
                         ["WesternDigital", "AristaNetworks"])
        path = self.directory / "boards.json"
        path.write_text('// Verified boards\n[{"company":"Acme","board":"Acme"},]\n')
        self.assertEqual(load_smartrecruiters_boards(path)[0]["board"], "Acme")
        for data in ({}, [{"company": "", "board": "Acme"}],
                     [{"company": "Acme", "board": "../acme"}],
                     [{"company": "Acme", "board": "Acme"}, {"company": "Acme", "board": "acme"}]):
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_smartrecruiters_boards(path)
        with patch("job_tools.smartrecruiters.get_board") as get:
            with self.assertRaises(ValueError):
                fetch_smartrecruiters_jobs("../Acme")
            get.assert_not_called()

    def test_pagination_full_details_and_shared_http(self):
        jobs = [posting("123"), posting("456")]
        with patch("job_tools.board_http.requests.get", side_effect=[
            page([jobs[0]], total=2), page([jobs[1]], offset=1, total=2),
            response(jobs[0]), response(jobs[1]),
        ]) as get, patch("job_tools.availability.observe_board") as observe:
            result = fetch_smartrecruiters_jobs("Acme")
        self.assertEqual([j["id"] for j in result], ["123", "456"])
        self.assertIn("qualifications", result[1]["jobAd"]["sections"])
        self.assertEqual(get.call_args_list[1].kwargs["params"], {"offset": 1, "limit": 100})
        self.assertEqual(get.call_args_list[2].args[0],
                         "https://api.smartrecruiters.com/v1/companies/Acme/postings/123")
        for call in get.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 30)
            self.assertNotIn("Authorization", call.kwargs["headers"])
        observe.assert_called_once_with("smartrecruiters", "acme", ["123", "456"])

    def test_invalid_or_failed_later_page_never_observed_as_complete(self):
        for second in (page([], offset=1, total=2), page([posting()], offset=1, total=2),
                       response({}), response({}, 503)):
            with self.subTest(second=second), patch("job_tools.smartrecruiters.get_board", side_effect=[
                page([posting()], total=2), second,
            ]), patch("job_tools.availability.observe_board") as observe:
                with self.assertRaises((ValueError, requests.HTTPError)):
                    fetch_smartrecruiters_jobs("Acme")
                observe.assert_not_called()

    def test_overlapping_pages_cannot_be_used_as_complete_feed(self):
        with patch("job_tools.smartrecruiters.get_board", side_effect=[
            page([posting("1"), posting("2")], total=4),
            page([posting("2"), posting("3")], offset=2, total=4),
        ]), patch("job_tools.availability.observe_board") as observe:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                fetch_smartrecruiters_jobs("Acme")
            observe.assert_not_called()

    def test_save_rejects_mismatched_url_board_and_nonpublic_posting(self):
        job = posting()
        with self.assertRaisesRegex(ValueError, "source URL"):
            save_smartrecruiters_job(job, "Other")
        job["postingUrl"] = "https://example.com/Acme/123"
        with self.assertRaisesRegex(ValueError, "source URL"):
            save_smartrecruiters_job(job, "Acme")
        job = posting()
        job["visibility"] = "INTERNAL"
        with self.assertRaisesRegex(ValueError, "public"):
            save_smartrecruiters_job(job, "Acme")

    def test_location_filter_limits_details_without_filtering_availability(self):
        jobs = [posting("1"), posting("2", city="London", country="gb", remote=True),
                posting("3", remote=True), posting("4", remote=True, hybrid=True)]
        with patch("job_tools.smartrecruiters.get_board", side_effect=[page(jobs), response(jobs[2])]) as get, \
             patch("job_tools.availability.observe_board") as observe:
            self.assertEqual([j["id"] for j in fetch_smartrecruiters_jobs("Acme", location="remote")], ["3"])
        self.assertEqual(get.call_count, 2)
        observe.assert_called_once_with("smartrecruiters", "acme", ["1", "2", "3", "4"])

    def test_empty_private_inactive_and_disappeared_postings(self):
        with patch("job_tools.smartrecruiters.get_board", return_value=page([])) as get:
            self.assertEqual(fetch_smartrecruiters_jobs("Acme"), [])
            get.assert_called_once()
        jobs = [posting("1"), posting("2"), posting("3")]
        jobs[1]["visibility"] = "INTERNAL"
        jobs[2]["active"] = False
        with patch("job_tools.smartrecruiters.get_board", side_effect=[page(jobs), response({}, 404)]) as get:
            self.assertEqual(fetch_smartrecruiters_jobs("Acme"), [])
        self.assertEqual(get.call_count, 2)
        with patch("job_tools.smartrecruiters.get_board", side_effect=[page([posting()]), response({"id":"999", "jobAd":{}})]):
            with self.assertRaisesRegex(ValueError, "detail"):
                fetch_smartrecruiters_jobs("Acme")

    def test_relevance_location_history_and_independent_cap(self):
        jobs = [posting("1"), posting("2", remote=True), posting("3", country="gb", remote=True),
                posting("4", remote=True, hybrid=True), posting("5")]
        jobs[-1]["name"] = "Accountant"
        self.assertEqual([c["job"]["id"] for c in smartrecruiters_candidates(jobs, "data analyst", "Acme", "remote")], ["2"])
        with patch("job_tools.smartrecruiters.MAX_SMARTRECRUITERS_SUMMARIES", 1):
            self.assertEqual(len(smartrecruiters_candidates(jobs, "data analyst", "Acme", "nyc")), 1)
        job_history.record_processed(jobs[1]["applyUrl"], "saved.json")
        self.assertEqual(smartrecruiters_candidates(jobs, "data analyst", "Acme", "remote"), [])
        self.assertEqual(job_history.job_key(jobs[0]["postingUrl"]), "smartrecruiters:acme:1")
        self.assertEqual(job_history.job_key(jobs[0]["postingUrl"]),
                         job_history.job_key("https://jobs.smartrecruiters.com/acme/1-new-title?x=2"))

    def test_description_fallback_and_title_priority(self):
        title, fallback = posting("1"), posting("2")
        title["name"] = "Quantum Researcher"
        title["jobAd"]["sections"]["jobDescription"]["text"] = "Research."
        fallback["jobAd"]["sections"]["jobDescription"]["text"] = "Quantum research in Python."
        self.assertEqual([c["job"]["id"] for c in smartrecruiters_candidates([fallback, title], "quantum research", "Acme")], ["1"])
        job_history.record_processed(title["postingUrl"], "saved.json")
        matches = smartrecruiters_candidates([fallback, title], "quantum research", "Acme")
        self.assertEqual([(c["job"]["id"], c["match_type"]) for c in matches], [("2", "description")])

    def test_save_prospect_resume_and_duplicate_guard(self):
        old_cwd = Path.cwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.directory)
        job = posting(remote=True)
        text = save_smartrecruiters_job(job, "Acme", "Acme Inc")
        for section in ("Company Description", "Job Description", "SQL & Python", "Qualifications", "$90,000 - $120,000"):
            self.assertIn(section, text)
        path = Path("jobs/JOB_smartrecruiters_Acme_123.json")
        saved = json.loads(path.read_text())
        self.assertEqual(saved["jobAd"], job["jobAd"])
        fact = prospects.list_prospects()[0]
        self.assertEqual((fact["source"], fact["company"], fact["remote_status"], fact["posted_at"], fact["salary_range"]),
                         ("SmartRecruiters", "Acme Inc", "remote", job["releasedDate"], "$90,000 - $120,000"))
        self.assertIn("SmartRecruiters 1", source_counts([fact["source"]]))
        resume = load_posting(path)
        self.assertEqual(resume["source"], "smartrecruiters")
        self.assertIn("Qualifications", resume["posting_text"])
        self.assertEqual(availability.board_for({"url": job["postingUrl"]}), ("smartrecruiters", "acme"))
        with self.assertRaisesRegex(ValueError, "already processed"):
            save_smartrecruiters_job(job, "Acme")

    def test_audit_uses_list_only_and_marks_failure_unknown(self):
        job = posting()
        job_history.record_processed(job["postingUrl"], "saved.json")
        with patch("job_tools.smartrecruiters.get_board", return_value=page([job])) as get:
            self.assertEqual(availability.audit(force=True, pages=False), {"open": 1})
            get.assert_called_once()
        with patch("job_tools.smartrecruiters.get_board", side_effect=requests.Timeout):
            self.assertEqual(availability.audit(force=True, pages=False), {"unknown": 1})


if __name__ == "__main__":
    unittest.main()
