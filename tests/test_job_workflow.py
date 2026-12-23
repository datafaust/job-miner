import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from job_miner.search.workflow import JobCrew
from job_tools import job_history, prospects
from job_tools.greenhouse import MAX_GREENHOUSE_SUMMARIES
from job_tools.workflow_config import LIMITS


class JobWorkflowTests(unittest.TestCase):
    def setUp(self):
        adzuna_env_patch = patch.dict(os.environ, {"ADZUNA_APP_ID": "", "ADZUNA_APP_KEY": ""})
        adzuna_env_patch.start()
        self.addCleanup(adzuna_env_patch.stop)
        idealist_limits_patch = patch(
            "job_miner.search.workflow.LIMITS",
            replace(LIMITS, idealist_candidates_per_run=3, idealist_jobs_per_run=1),
        )
        idealist_limits_patch.start()
        self.addCleanup(idealist_limits_patch.stop)
        log_directory = tempfile.TemporaryDirectory()
        self.addCleanup(log_directory.cleanup)
        self.summary_log = Path(log_directory.name) / "summary_attempts.jsonl"
        summary_log_patch = patch("job_miner.search.workflow.SUMMARY_LOG_PATH", self.summary_log)
        summary_log_patch.start()
        self.addCleanup(summary_log_patch.stop)
        crewai_log_patch = patch("job_miner.search.workflow.CREWAI_LOG_PATH", Path(log_directory.name) / "crewai_log.txt")
        crewai_log_patch.start()
        self.addCleanup(crewai_log_patch.stop)
        summary_patch = patch("job_miner.search.workflow.record_ai_result")
        self.record_ai_result = summary_patch.start()
        self.addCleanup(summary_patch.stop)
        greenhouse_patch = patch("job_miner.search.workflow.scrape_greenhouse")
        self.scrape_greenhouse = greenhouse_patch.start()
        self.scrape_greenhouse.return_value = []
        self.addCleanup(greenhouse_patch.stop)
        boards_patch = patch("job_miner.search.workflow.load_greenhouse_boards", return_value=[{"company": "Stripe", "token": "stripe"}])
        boards_patch.start()
        self.addCleanup(boards_patch.stop)
        lever_boards_patch = patch("job_miner.search.workflow.load_lever_boards", return_value=[])
        lever_boards_patch.start()
        self.addCleanup(lever_boards_patch.stop)
        ashby_boards_patch = patch("job_miner.search.workflow.load_ashby_boards", return_value=[])
        ashby_boards_patch.start()
        self.addCleanup(ashby_boards_patch.stop)
        smart_boards_patch = patch("job_miner.search.workflow.load_smartrecruiters_boards", return_value=[])
        smart_boards_patch.start()
        self.addCleanup(smart_boards_patch.stop)
        remote_patch = patch("job_miner.search.workflow.fetch_remoteok_jobs", return_value=[])
        self.fetch_remoteok_jobs = remote_patch.start()
        self.addCleanup(remote_patch.stop)
        remotive_patch = patch("job_miner.search.workflow.fetch_remotive_jobs", return_value=[])
        self.fetch_remotive_jobs = remotive_patch.start()
        self.addCleanup(remotive_patch.stop)
        wwr_patch = patch("job_miner.search.workflow.fetch_wwr_jobs", return_value=[])
        self.fetch_wwr_jobs = wwr_patch.start()
        self.addCleanup(wwr_patch.stop)

    def test_contract_only_pass_skips_other_boards_and_keeps_relevance_gate(self):
        candidates = [{"text": "Data Analyst\nContract/Freelance", "link": "https://example.com/contract"},
                      {"text": "Data Engineer\nContract/Freelance", "link": "https://example.com/next"}]
        with patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.BrowserTools") as browser, \
             patch("job_miner.search.workflow.Crew") as crew, \
             patch("job_miner.search.workflow.load_greenhouse_boards") as greenhouse, \
             patch("job_miner.search.workflow.load_lever_boards") as lever, \
             patch("job_miner.search.workflow.load_ashby_boards") as ashby, \
             patch("job_miner.search.workflow.load_smartrecruiters_boards") as smartrecruiters, \
             patch("job_miner.search.workflow.fetch_adzuna_jobs") as adzuna:
            search.search_idealist.run.return_value = json.dumps(candidates)
            browser.scrape_idealist_job_details.run.side_effect = [None, "Accepted contract posting"]
            output = JobCrew("data analyst", "remote", summarize=False, idealist_sort="newest",
                             idealist_job_type="contract", idealist_only=True).run()
        search.search_idealist.run.assert_called_once_with("data analyst", "remote", "newest", "contract")
        self.assertEqual(browser.scrape_idealist_job_details.run.call_count, 2)
        self.assertEqual(browser.scrape_idealist_job_details.run.call_args.args, (candidates[1]["link"], "data analyst"))
        self.assertIn("Accepted contract posting", output)
        for source in (greenhouse, lever, ashby, smartrecruiters, adzuna, self.fetch_remoteok_jobs, self.fetch_remotive_jobs, self.fetch_wwr_jobs, crew):
            source.assert_not_called()
        self.record_ai_result.assert_not_called()

    def test_contract_only_pass_with_no_results(self):
        with patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "nyc", summarize=False,
                             idealist_job_type="contract", idealist_only=True).run()
        self.assertIn("No unprocessed Idealist jobs", output)
        browser.scrape_idealist_job_details.run.assert_not_called()
        self.scrape_greenhouse.assert_not_called()

    def test_unhelpful_model_output_cannot_replace_a_real_posting(self):
        candidates = [
            {
                "text": "Software Engineer (Early Career)\nExample Organization\nRemote",
                "link": "https://www.idealist.org/en/nonprofit-job/6965cacf0cf845ffaaae044a336111ec-software-engineer",
            },
            {
                "text": "Business Systems Engineer\nAnother Organization",
                "link": "https://www.idealist.org/en/nonprofit-job/f74488e68a154b1aa8e1e641f3d1dc38-engineer",
            },
        ]
        original_posting = "Software Engineer (Early Career)\nSalary: USD $72,000 - $82,000 / year"

        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = json.dumps(candidates)
            browser.scrape_idealist_job_details.run.return_value = original_posting
            with patch(
                "job_miner.search.workflow.Crew.kickoff",
                side_effect=["I cannot choose a job", "No further action is needed."],
            ):
                output = JobCrew("software engineer", "nyc", model="qwen2.5:1.5b").run()

        search.search_idealist.run.assert_called_once_with("software engineer", "nyc", "relevance", "all")
        self.scrape_greenhouse.assert_called_once_with("stripe")
        browser.scrape_idealist_job_details.run.assert_called_once_with(
            candidates[0]["link"], "software engineer"
        )
        self.assertIn(candidates[0]["link"], output)
        self.assertIn(original_posting, output)
        self.assertIn("did not produce a job-specific summary", output)
        self.assertNotIn("No further action is needed", output)
        self.assertEqual(self.record_ai_result.call_args.args[3], "failed")
        attempts = [json.loads(line) for line in self.summary_log.read_text().splitlines()]
        self.assertEqual(attempts[0]["raw_output"], "No further action is needed.")
        self.assertIn("Expected first line", attempts[0]["reason"])
        self.assertEqual(attempts[0]["status"], "failed")

    def test_no_results_stops_before_scraping_or_ai_summary(self):
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = "[]"
            with patch("job_miner.search.workflow.Crew") as crew:
                output = JobCrew("nonexistent role", "nyc").run()

        self.assertIn("No unprocessed Idealist jobs", output)
        self.scrape_greenhouse.assert_called_once_with("stripe")
        browser.scrape_idealist_job_details.run.assert_not_called()
        crew.assert_not_called()
        self.record_ai_result.assert_not_called()

    def test_no_summary_still_saves_job_and_prospect_without_ai_result(self):
        job = {
            "id": 8172487, "title": "Data Analyst",
            "absolute_url": "https://boards.greenhouse.io/stripe/jobs/8172487",
            "location": {"name": "New York, NY"},
            "content": "<p>Analyze data and build dashboards.</p>",
        }
        self.scrape_greenhouse.return_value = [job]
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = Path.cwd()
            try:
                os.chdir(directory)
                with patch.object(job_history, "HISTORY_DB_PATH", Path(directory) / "history.sqlite3"), \
                     patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.Crew") as crew:
                    search.search_idealist.run.return_value = "[]"
                    output = JobCrew("data analyst", "nyc", summarize=False).run()
                    self.assertTrue(job_history.is_processed(job["absolute_url"]))
                    self.assertEqual(prospects.list_prospects()[0]["job_title"], "Data Analyst")
                    self.assertEqual(job_history.saved_ai_results(), [])
                    crew.assert_not_called()
                    self.record_ai_result.assert_not_called()
                    self.assertFalse(self.summary_log.exists())
                    self.assertIn("Original posting text:", output)
                    self.assertNotIn("AI result:", output)
            finally:
                os.chdir(old_cwd)

    def test_no_summary_uses_search_order_without_selection_agent(self):
        candidates = [
            {"text": f"Data Analyst {number}\nExample", "link": f"https://example.com/{number}"}
            for number in range(2)
        ]
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser, \
             patch("job_miner.search.workflow.Crew") as crew:
            search.search_idealist.run.return_value = json.dumps(candidates)
            browser.scrape_idealist_job_details.run.return_value = "Posting text"
            output = JobCrew("data analyst", "nyc", summarize=False, idealist_sort="newest").run()

        search.search_idealist.run.assert_called_once_with("data analyst", "nyc", "newest", "all")
        browser.scrape_idealist_job_details.run.assert_called_once_with(candidates[0]["link"], "data analyst")
        crew.assert_not_called()
        self.assertIn(candidates[0]["link"], output)

    def test_idealist_tries_next_listing_after_relevance_rejection(self):
        candidates = [
            {"text": "Financial Analyst\nExample", "link": "https://example.com/1"},
            {"text": "Data Analyst\nExample", "link": "https://example.com/2"},
        ]
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Data Analyst\nAnalyze data."):
            search.search_idealist.run.return_value = json.dumps(candidates)
            browser.scrape_idealist_job_details.run.side_effect = [None, "Analyze data."]
            output = JobCrew("data analyst", "nyc").run()

        self.assertEqual(browser.scrape_idealist_job_details.run.call_count, 2)
        self.assertEqual(self.record_ai_result.call_args.args[0], candidates[1]["link"])
        self.assertIn(candidates[1]["link"], output)

    def test_remote_choice_reaches_both_sources(self):
        with patch("job_miner.search.workflow.greenhouse_candidates", return_value=[]) as candidates, \
             patch("job_miner.search.workflow.SearchTools") as search:
            self.scrape_greenhouse.return_value = [{"title": "Example"}]
            search.search_idealist.run.return_value = "[]"
            JobCrew("data analyst", "remote").run()

        candidates.assert_called_once_with([{"title": "Example"}], "data analyst", "Stripe", "remote")
        search.search_idealist.run.assert_called_once_with("data analyst", "remote", "relevance", "all")

    def test_remoteok_result_is_saved_and_summarized(self):
        job = {"id": "123", "position": "Data Analyst", "url": "https://remoteok.com/remote-jobs/123-data-analyst"}
        candidate = {"text": "Data Analyst\nExample\nRemote OK", "link": job["url"], "job": job}
        self.fetch_remoteok_jobs.return_value = [job]
        with patch("job_miner.search.workflow.remoteok_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_remoteok_job", return_value="Source: Remote OK\nOriginal posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Data Analyst\nUseful summary"):
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "remote").run()
        candidates.assert_called_once_with([job], "data analyst")
        save.assert_called_once_with(job)
        self.assertIn("Source: Remote OK", output)
        self.assertIn(job["url"], output)
        self.assertEqual(self.record_ai_result.call_args.args[0], job["url"])

    def test_wwr_result_uses_existing_save_and_no_summary_flow(self):
        job = {"title": "Data Analyst", "url": "https://weworkremotely.com/remote-jobs/analyst"}
        candidate = {"text": "Data Analyst\nExample\nWe Work Remotely", "link": job["url"], "job": job}
        self.fetch_wwr_jobs.return_value = [job]
        with patch("job_miner.search.workflow.wwr_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_wwr_job", return_value="Source: We Work Remotely\nOriginal posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew") as crew:
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "remote", summarize=False).run()
        candidates.assert_called_once_with([job], "data analyst")
        save.assert_called_once_with(job)
        self.assertIn("We Work Remotely", output)
        self.assertIn(job["url"], output)
        crew.assert_not_called()
        self.record_ai_result.assert_not_called()

    def test_wwr_failure_does_not_block_existing_sources(self):
        self.fetch_wwr_jobs.side_effect = OSError("offline")
        with patch("job_miner.search.workflow.SearchTools") as search:
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "remote", summarize=False).run()
        search.search_idealist.run.assert_called_once()
        self.assertIn("No unprocessed Idealist jobs", output)

    def test_remotive_result_is_saved_and_summarized(self):
        job = {"id": 123, "title": "Data Analyst",
               "url": "https://remotive.com/remote-jobs/data/data-analyst-123"}
        candidate = {"text": "Data Analyst\nExample\nRemotive", "link": job["url"], "job": job}
        self.fetch_remotive_jobs.return_value = [job]
        with patch("job_miner.search.workflow.remotive_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_remotive_job", return_value="Source: Remotive\nOriginal posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Data Analyst\nUseful summary"):
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "remote").run()
        candidates.assert_called_once_with([job], "data analyst")
        save.assert_called_once_with(job)
        self.assertIn("Source: Remotive", output)
        self.assertIn(job["url"], output)
        self.assertEqual(self.record_ai_result.call_args.args[0], job["url"])

    def test_adzuna_result_uses_existing_save_and_summary_flow(self):
        job = {"id": "123", "title": "Data Analyst",
               "redirect_url": "https://www.adzuna.com/details/123"}
        candidate = {"text": "Data Analyst\nExample\nNew York, NY\nSource: The Adzuna API",
                     "link": job["redirect_url"], "job": job}
        with patch.dict(os.environ, {"ADZUNA_APP_ID": "id", "ADZUNA_APP_KEY": "key"}), \
             patch("job_miner.search.workflow.fetch_adzuna_jobs", return_value=[job]) as fetch, \
             patch("job_miner.search.workflow.adzuna_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_adzuna_job", return_value="Source: The Adzuna API\nDescription snippet") as save, \
             patch("job_miner.search.workflow.SearchTools") as search:
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "nyc", summarize=False).run()
        fetch.assert_called_once_with("data analyst", "nyc")
        candidates.assert_called_once_with([job], "data analyst", "nyc")
        save.assert_called_once_with(job)
        self.assertIn("Source: The Adzuna API", output)
        self.assertIn(job["redirect_url"], output)

    def test_lever_result_is_saved_and_summarized(self):
        job = {"id": "abc123", "text": "Data Analyst",
               "hostedUrl": "https://jobs.lever.co/palantir/abc123"}
        candidate = {"text": "Data Analyst\nPalantir\nNew York, NY",
                     "link": job["hostedUrl"], "job": job, "match_type": "title"}
        with patch("job_miner.search.workflow.load_lever_boards", return_value=[{"company": "Palantir", "site": "palantir"}]), \
             patch("job_miner.search.workflow.fetch_lever_jobs", return_value=[job]) as fetch, \
             patch("job_miner.search.workflow.lever_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_lever_job", return_value="Original Lever posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Data Analyst\nUseful summary"):
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "nyc").run()
        fetch.assert_called_once_with("palantir", eu=False)
        candidates.assert_called_once_with([job], "data analyst", "Palantir", "nyc")
        save.assert_called_once_with(job, site="palantir", company="Palantir")
        self.assertIn("Original Lever posting", output)
        self.assertEqual(self.record_ai_result.call_args.args[0], job["hostedUrl"])

    def test_ashby_result_is_saved_and_summarized(self):
        url = "https://jobs.ashbyhq.com/ramp/11111111-1111-1111-1111-111111111111"
        job = {"title": "Data Analyst", "jobUrl": url}
        candidate = {"text": "Data Analyst\nRamp\nNew York, NY", "link": url,
                     "job": job, "match_type": "title"}
        with patch("job_miner.search.workflow.load_ashby_boards", return_value=[{"company": "Ramp", "board": "ramp"}]), \
             patch("job_miner.search.workflow.fetch_ashby_jobs", return_value=[job]) as fetch, \
             patch("job_miner.search.workflow.ashby_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_ashby_job", return_value="Original Ashby posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Data Analyst\nUseful summary"):
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "nyc").run()
        fetch.assert_called_once_with("ramp")
        candidates.assert_called_once_with([job], "data analyst", "Ramp", "nyc")
        save.assert_called_once_with(job, board="ramp", company="Ramp")
        self.assertIn("Original Ashby posting", output)
        self.assertEqual(self.record_ai_result.call_args.args[0], url)

    def test_smartrecruiters_result_is_saved_and_summarized(self):
        from tests.test_smartrecruiters import posting
        job = posting()
        candidate = {"text": "Data Analyst\nAcme\nNew York, NY", "link": job["postingUrl"],
                     "job": job, "match_type": "title"}
        with patch("job_miner.search.workflow.load_smartrecruiters_boards", return_value=[{"company": "Acme", "board": "Acme"}]), \
             patch("job_miner.search.workflow.fetch_smartrecruiters_jobs", return_value=[job]) as fetch, \
             patch("job_miner.search.workflow.smartrecruiters_candidates", return_value=[candidate]) as candidates, \
             patch("job_miner.search.workflow.save_smartrecruiters_job", return_value="Original SmartRecruiters posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Data Analyst\nUseful summary"):
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "nyc").run()
        fetch.assert_called_once_with("Acme", location="nyc")
        candidates.assert_called_once_with([job], "data analyst", "Acme", "nyc")
        save.assert_called_once_with(job, board="Acme", company="Acme")
        self.assertIn("Original SmartRecruiters posting", output)
        self.assertEqual(self.record_ai_result.call_args.args[0], job["postingUrl"])

    def test_smartrecruiters_failed_board_continues_and_no_summary_obeys_cap(self):
        from tests.test_smartrecruiters import posting
        import requests
        boards = [{"company": name, "board": name} for name in ("Failed", "First", "Second")]
        jobs = [posting("1"), posting("2")]
        candidates = [{"text": job["name"], "link": job["postingUrl"], "job": job,
                       "match_type": "title"} for job in jobs]
        with patch("job_miner.search.workflow.load_smartrecruiters_boards", return_value=boards), \
             patch("job_miner.search.workflow.fetch_smartrecruiters_jobs", side_effect=[requests.Timeout(), [jobs[0]], [jobs[1]]]) as fetch, \
             patch("job_miner.search.workflow.smartrecruiters_candidates", side_effect=[[candidates[0]], [candidates[1]]]), \
             patch("job_miner.search.workflow.save_smartrecruiters_job", return_value="Saved public posting") as save, \
             patch("job_miner.search.workflow.MAX_SMARTRECRUITERS_SUMMARIES", 1), \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew") as crew:
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("data analyst", "nyc", summarize=False).run()
        self.assertEqual(fetch.call_count, 3)
        save.assert_called_once_with(jobs[0], board="First", company="First")
        self.assertIn("Saved public posting", output)
        crew.assert_not_called()

    def test_scraped_posting_is_returned_if_organizer_fails(self):
        candidate = {
            "text": "Software Engineer\nExample Organization",
            "link": "https://www.idealist.org/en/nonprofit-job/6965cacf0cf845ffaaae044a336111ec-software-engineer",
        }
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = json.dumps([candidate])
            browser.scrape_idealist_job_details.run.return_value = "Actual job details"
            with patch("job_miner.search.workflow.Crew.kickoff", side_effect=RuntimeError("model failed")):
                output = JobCrew("software engineer", "nyc").run()

        self.assertIn(candidate["link"], output)
        self.assertIn("Actual job details", output)
        self.assertIn("could not summarize", output)
        self.assertEqual(self.record_ai_result.call_args.args[3], "failed")
        attempt = json.loads(self.summary_log.read_text().splitlines()[0])
        self.assertIsNone(attempt["raw_output"])
        self.assertEqual(attempt["reason"], "CrewAI raised RuntimeError")
        self.assertIn("model failed", attempt["error"])

    def test_explicit_no_summary_needed_is_accepted(self):
        candidate = {
            "text": "Software Engineer (Early Career)\nExample Organization",
            "link": "https://www.idealist.org/en/nonprofit-job/6965cacf0cf845ffaaae044a336111ec-software-engineer",
        }
        decision = (
            "NO_SUMMARY_NEEDED: Software Engineer (Early Career)\n"
            "Reason: The posting already separates duties, qualifications, benefits, and application details."
        )
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = json.dumps([candidate])
            browser.scrape_idealist_job_details.run.return_value = "Actual job details"
            with patch("job_miner.search.workflow.Crew.kickoff", return_value=decision):
                output = JobCrew("software engineer", "nyc").run()

        self.assertIn("No summary needed for Software Engineer (Early Career)", output)
        self.assertIn("already separates duties", output)
        self.assertIn("Actual job details", output)
        self.assertEqual(self.record_ai_result.call_args.args[3], "not_needed")
        attempt = json.loads(self.summary_log.read_text().splitlines()[0])
        self.assertEqual(attempt["raw_output"], decision)
        self.assertEqual(attempt["status"], "not_needed")

    def test_valid_summary_is_saved_with_the_selected_job_id(self):
        candidate = {
            "text": "Data Analyst\nExample Organization",
            "link": "https://www.idealist.org/en/nonprofit-job/8a10b7bd05454fe1b631295eb611de92-data-analyst",
        }
        summary = "SUMMARY: Data Analyst\nBuild dashboards."
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = json.dumps([candidate])
            browser.scrape_idealist_job_details.run.return_value = "Build dashboards and reports."
            with patch("job_miner.search.workflow.Crew.kickoff", return_value=summary):
                output = JobCrew("data analyst", "nyc", model="qwen2.5:7b").run()

        self.assertIn(summary, output)
        self.record_ai_result.assert_called_once_with(
            candidate["link"], "Data Analyst", "qwen2.5:7b", "summarized", summary
        )

    def test_incomplete_no_summary_decision_is_rejected(self):
        candidate = {
            "text": "Software Engineer (Early Career)\nExample Organization",
            "link": "https://www.idealist.org/en/nonprofit-job/6965cacf0cf845ffaaae044a336111ec-software-engineer",
        }
        with patch("job_miner.search.workflow.SearchTools") as search, patch("job_miner.search.workflow.BrowserTools") as browser:
            search.search_idealist.run.return_value = json.dumps([candidate])
            browser.scrape_idealist_job_details.run.return_value = "Actual job details"
            with patch("job_miner.search.workflow.Crew.kickoff", return_value="NO_SUMMARY_NEEDED: Software Engineer (Early Career)"):
                output = JobCrew("software engineer", "nyc").run()

        self.assertIn("did not produce a job-specific summary", output)
        self.assertNotIn("NO_SUMMARY_NEEDED:", output)
        self.assertEqual(self.record_ai_result.call_args.args[3], "failed")

    def test_greenhouse_result_is_summarized_even_without_idealist_results(self):
        job = {
            "id": 8172487,
            "title": "Software Engineer",
            "absolute_url": "https://stripe.com/jobs/search?gh_jid=8172487",
            "location": {"name": "Remote"},
            "content": "&lt;p&gt;Build services.&lt;/p&gt;",
        }
        self.scrape_greenhouse.return_value = [job]
        candidate = {"text": "Software Engineer\nStripe\nRemote", "link": job["absolute_url"], "job": job}
        with patch("job_miner.search.workflow.greenhouse_candidates", return_value=[candidate]), \
             patch("job_miner.search.workflow.save_greenhouse_job", return_value="Software Engineer\nBuild services.") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.BrowserTools") as browser, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="SUMMARY: Software Engineer\nBuild services."):
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("software engineer", "nyc").run()

        save.assert_called_once_with(job, board_token="stripe")
        self.record_ai_result.assert_called_once_with(
            job["absolute_url"], "Software Engineer", "openhermes", "summarized",
            "SUMMARY: Software Engineer\nBuild services.",
        )
        browser.scrape_idealist_job_details.run.assert_not_called()
        self.assertIn("SUMMARY: Software Engineer", output)
        self.assertIn("No unprocessed Idealist jobs", output)

    def test_configured_boards_continue_after_failure_and_save_with_correct_token(self):
        boards = [
            {"company": "Airbnb", "token": "airbnb"},
            {"company": "Figma", "token": "figma"},
            {"company": "GitHub", "token": "github"},
        ]
        jobs = {
            "figma": [{
                "id": 10, "title": "Software Engineer",
                "absolute_url": "https://boards.greenhouse.io/figma/jobs/10",
                "location": {"name": "Remote"}, "content": "<p>Build software.</p>",
            }],
            "github": [{
                "id": 20, "title": "Software Engineer",
                "absolute_url": "https://boards.greenhouse.io/github/jobs/20",
                "location": {"name": "Remote"}, "content": "<p>Build software.</p>",
            }],
        }

        def fetch(token):
            if token == "airbnb":
                raise ValueError("Invalid response")
            return jobs[token]

        with patch("job_miner.search.workflow.load_greenhouse_boards", return_value=boards), \
             patch("job_miner.search.workflow.greenhouse_candidates", side_effect=lambda items, query, company, location: [
                 {"text": f"{items[0]['title']}\n{company}\nRemote", "link": items[0]["absolute_url"],
                  "job": items[0], "match_type": "title"}
             ]), \
             patch("job_miner.search.workflow.save_greenhouse_job", return_value="Original posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="No summary"):
            self.scrape_greenhouse.side_effect = fetch
            search.search_idealist.run.return_value = "[]"
            JobCrew("software engineer", "nyc").run()

        self.assertEqual([call.args[0] for call in self.scrape_greenhouse.call_args_list],
                         ["airbnb", "figma", "github"])
        self.assertEqual([call.kwargs["board_token"] for call in save.call_args_list],
                         ["figma", "github"])
        self.assertEqual(self.record_ai_result.call_count, 2)

    def test_greenhouse_ai_summary_attempts_respect_cap(self):
        candidates = [
            {
                "text": f"Engineer {number}\nStripe\nRemote",
                "link": f"https://stripe.com/jobs/search?gh_jid={number}",
                "job": {"id": number, "title": f"Engineer {number}"},
            }
            for number in range(1, 8)
        ]
        with patch("job_miner.search.workflow.greenhouse_candidates", return_value=candidates), \
             patch("job_miner.search.workflow.save_greenhouse_job", return_value="Original posting") as save, \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.Crew.kickoff", return_value="No summary") as kickoff:
            search.search_idealist.run.return_value = "[]"
            output = JobCrew("engineer", "nyc").run()

        expected = min(len(candidates), MAX_GREENHOUSE_SUMMARIES)
        self.assertEqual(save.call_count, expected)
        self.assertEqual(kickoff.call_count, expected)
        self.assertEqual(self.record_ai_result.call_count, expected)
        self.assertNotIn(f"gh_jid={expected + 1}", output)
        self.assertIn("No unprocessed Idealist jobs", output)

    def test_idealist_can_process_multiple_jobs_when_configured(self):
        candidates = [
            {"text": f"Engineer {number}\nExample", "link": f"https://example.com/{number}"}
            for number in range(1, 5)
        ]
        with patch("job_miner.search.workflow.LIMITS", replace(LIMITS, idealist_candidates_per_run=3,
                                           idealist_jobs_per_run=2)), \
             patch("job_miner.search.workflow.SearchTools") as search, \
             patch("job_miner.search.workflow.BrowserTools") as browser, \
             patch.object(JobCrew, "_select_candidate", return_value=candidates[0]), \
             patch.object(JobCrew, "_summarize_job", return_value="summary") as summarize:
            search.search_idealist.run.return_value = json.dumps(candidates)
            browser.scrape_idealist_job_details.run.return_value = "Posting text"
            JobCrew("engineer", "nyc").run()

        self.assertEqual(browser.scrape_idealist_job_details.run.call_count, 2)
        self.assertEqual(summarize.call_count, 2)
        self.assertEqual(
            [call.args[0] for call in browser.scrape_idealist_job_details.run.call_args_list],
            [candidates[0]["link"], candidates[1]["link"]],
        )


if __name__ == "__main__":
    unittest.main()
