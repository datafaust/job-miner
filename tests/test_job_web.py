"""Exercise the saved-job browser with a temporary history and source files."""

import re
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import yaml
from docx import Document
import job_miner.resumes.render as render_resume
import job_miner.web.app as job_web
from job_tools import job_history
from job_tools import search_runs
from job_tools import manual_jobs
from job_tools import prospects
from job_tools import resume_web_tasks as tasks
from job_miner.web.app import app

REAL_AVAILABLE_MODELS = job_web._available_models


class JobWebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_patch = patch.object(job_history, "HISTORY_DB_PATH", self.root / "history.sqlite3")
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.task_patch = patch.object(tasks, "TASK_ROOT", self.root / "requests")
        self.task_patch.start()
        self.addCleanup(self.task_patch.stop)
        self.manual_dir_patch = patch.object(manual_jobs, "JOBS_DIR", self.root / "jobs")
        self.manual_dir_patch.start()
        self.addCleanup(self.manual_dir_patch.stop)
        self.model_patch = patch.object(job_web, "_available_models", return_value=(["qwen2.5:7b"], None))
        self.model_patch.start()
        self.addCleanup(self.model_patch.stop)
        self.client = app.test_client()

    def test_batch_summary_empty_finished_and_running(self):
        self.assertIn(b"No scheduled runs recorded yet.", self.client.get("/").data)
        run_id, before = search_runs.start_run("batch.log")
        job_history.record_processed("https://example.com/new", "new.txt")
        search_runs.finish_run(run_id, before, 4, 1)
        search_runs.start_run("next.log")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"1 job was added during the last run at ", response.data)
        self.assertIn(b"Some searches failed.", response.data)
        self.assertIn(b"Search in progress.", response.data)

    def save_idealist(self, job_id, title, *, company="Acme", facts=True):
        url = f"https://www.idealist.org/en/nonprofit-job/{job_id}-{title.lower().replace(' ', '-')}"
        key = job_history.job_key(url)
        path = self.root / f"{job_id}.txt"
        path.write_text(f"NONPROFIT\nPublished 2 days ago\n{title}\n{company}\nFull posting body.", encoding="utf-8")
        job_history.record_processed(url, str(path))
        if facts:
            with job_history._database() as connection:
                connection.execute(
                    """INSERT INTO prospective_jobs
                       (job_key, job_title, company, remote_status, location, salary_range)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (key, title, company, "remote", "New York, NY", "$90,000–$110,000"),
                )
        return key

    def test_location_filter_applies_to_list_counts_and_preserves_records(self):
        fixtures = [
            ("Excluded UK role", "UK Only", "remote"),
            ("Excluded California role", "Remote - California, USA", "remote"),
            ("Excluded Notion hybrid role", "San Francisco, California", "hybrid"),
            ("Kept New York role", "Remote - NY", "remote"),
            ("Kept unknown location", None, "remote"),
            ("Kept multiple locations", "Remote - CA; Remote - TX", "remote"),
            ("Kept unknown arrangement", "UK Only", "unknown"),
            ("Kept New York hybrid role", "New York, NY", "hybrid"),
            ("Kept unknown hybrid location", None, "hybrid"),
            ("Kept multiple hybrid locations", "San Francisco, CA; New York, NY", "hybrid"),
        ]
        keys = []
        for index, (title, location, status) in enumerate(fixtures):
            key = self.save_idealist(f"location{index}", title)
            keys.append(key)
            with job_history._database() as connection:
                connection.execute(
                    "UPDATE prospective_jobs SET location = ?, remote_status = ? WHERE job_key = ?",
                    (location, status, key),
                )
        for url in ("/", "/?remote=remote", "/?remote=hybrid", "/?q=Excluded", "/?page=99&sort=location"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(b"Excluded UK role", response.data)
                self.assertNotIn(b"Excluded California role", response.data)
                self.assertNotIn(b"Excluded Notion hybrid role", response.data)
        page = self.client.get("/")
        for title, _, _ in fixtures[3:]:
            self.assertIn(title.encode(), page.data)
        self.assertIn(b"7 postings collected", page.data)
        self.assertIn(b"7 results", page.data)
        # Filtering the list does not delete, hide, or break direct detail links.
        self.assertIn(b"Excluded UK role", self.client.get(f"/jobs/{keys[0]}").data)
        with job_history._database() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM processed_jobs").fetchone()[0], 10)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM processed_jobs WHERE hidden_at IS NOT NULL"
            ).fetchone()[0], 0)

    def test_edit_company_with_and_without_extracted_facts(self):
        for index, facts in enumerate((True, False)):
            with self.subTest(facts=facts):
                key = self.save_idealist(str(index) * 32, "Data Engineer", facts=facts)
                route = f"/jobs/{key}/company"
                token = job_web.confirmation_signer.dumps({"company_job": key})
                self.assertIn(b'Save company', self.client.get(f"/jobs/{key}").data)
                self.assertEqual(self.client.post(route, data={"company": "New Co"}).status_code, 400)
                self.assertEqual(self.client.post(route, data={"token": token, "company": "  "}).status_code, 400)
                response = self.client.post(route, data={"token": token, "company": "  Correct Company  ", "q": "Data"})
                self.assertEqual(response.status_code, 302)
                self.assertIn("q=Data", response.location)
                self.assertIn(b"Correct Company", self.client.get(response.location).data)
                self.assertIn(b"Correct Company", self.client.get("/").data)
                with job_history._database() as connection:
                    row = connection.execute("SELECT company, remote_status FROM prospective_jobs WHERE job_key = ?", (key,)).fetchone()
                self.assertEqual(row, ("Correct Company", "remote" if facts else "unknown"))

    def test_hide_job_preserves_history_and_artifacts(self):
        key = self.save_idealist("a" * 32, "Data Engineer", company="Hidden Company")
        other = self.save_idealist("b" * 32, "Research Analyst")
        listing = self.client.get("/")
        self.assertIn(b"data-hide-job", listing.data)
        token = job_web.confirmation_signer.dumps({"hide_job": key})
        route = f"/jobs/{key}/hide"
        self.assertEqual(self.client.get(route).status_code, 404)
        self.assertEqual(self.client.post(route).status_code, 400)
        wrong = job_web.confirmation_signer.dumps({"hide_job": other})
        self.assertEqual(self.client.post(route, data={"token": wrong}).status_code, 400)
        response = self.client.post(route, data={"token": token, "q": "Data", "page": "2"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("q=Data", response.location)
        self.assertIn("page=2", response.location)
        listing = self.client.get("/")
        self.assertNotIn(b"Data Engineer", listing.data)
        self.assertNotIn(b"Hidden Company", listing.data)
        self.assertIn(b"1 posting collected", listing.data)
        self.assertIn(b"Research Analyst", listing.data)
        url, detail_file = job_history.saved_job(key)
        self.assertTrue(Path(detail_file).is_file())
        self.assertTrue(job_history.is_processed(url))
        self.assertEqual(job_history.filter_unprocessed([{"link": url}]), [])
        self.assertEqual(self.client.get(f"/jobs/{key}").status_code, 200)
        self.assertEqual(self.client.post(route, data={"token": token}).status_code, 302)
        with job_history._database() as connection:
            self.assertIsNotNone(connection.execute(
                "SELECT hidden_at FROM processed_jobs WHERE job_key = ?", (key,)
            ).fetchone()[0])

    def test_existing_database_gets_visibility_column(self):
        import sqlite3
        with sqlite3.connect(job_history.HISTORY_DB_PATH) as connection:
            connection.execute("""CREATE TABLE processed_jobs (
                job_key TEXT PRIMARY KEY, url TEXT NOT NULL, detail_file TEXT NOT NULL,
                processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            connection.execute("INSERT INTO processed_jobs (job_key, url, detail_file) VALUES (?, ?, ?)",
                               ("old", "https://example.com/job", "old.txt"))
        with job_history._database() as connection:
            self.assertEqual(connection.execute(
                "SELECT job_key, hidden_at FROM processed_jobs"
            ).fetchone(), ("old", None))

    def test_empty_database_has_helpful_message(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"No saved jobs yet", response.data)

    def test_add_pasted_job_from_dialog_and_reopen_posting(self):
        page = self.client.get("/")
        self.assertIn(b"data-open-add-job", page.data)
        self.assertIn(b'<dialog class="add-job-dialog"', page.data)
        self.assertIn(b'id="add-job-url" name="url" type="url"', page.data)
        self.assertIn(b"Job information", page.data)
        add_dialog = re.search(rb'<dialog\b[^>]*id="add-job-dialog".*?</dialog>', page.data, re.S).group(0)
        token = re.search(rb'name="token" value="([^"]+)"', add_dialog).group(1).decode()
        posting = "Job title: Data Analyst\nCompany: Example Co\nLocation: Remote - US\nSalary: $90,000 - $110,000\n\nAnalyze data."
        url = "https://example.com/jobs/data-analyst"
        response = self.client.post("/jobs/add", data={"token": token, "posting_text": posting, "url": url})
        self.assertEqual(response.status_code, 302)
        from urllib.parse import parse_qs, urlsplit
        key = parse_qs(urlsplit(response.location).query)["added"][0]
        self.assertEqual(key, job_history.job_key(url))
        self.assertIn(b"Saved", self.client.get(response.location).data)
        detail = self.client.get(f"/jobs/{key}")
        self.assertIn(b"Data Analyst", detail.data)
        self.assertIn(b"Example Co", detail.data)
        self.assertIn(b"Analyze data.", detail.data)
        self.assertIn(b"Original listing", detail.data)
        self.assertIn(b"Data Analyst", self.client.get("/").data)
        self.assertEqual(self.client.post("/jobs/add", data={"token": token, "posting_text": posting, "url": url}).status_code, 400)
        with job_history._database() as connection:
            row = connection.execute("SELECT salary_range, remote_status, posted_at FROM prospective_jobs WHERE job_key = ?", (key,)).fetchone()
        self.assertEqual(row, ("$90,000 - $110,000", "remote", None))
        self.assertEqual(prospects.backfill(), 1)
        self.assertEqual(job_history.saved_job(key)[0], url)

    def test_add_job_with_url_and_invalid_input(self):
        token = job_web.confirmation_signer.dumps({"add_job": True})
        self.assertEqual(self.client.post("/jobs/add", data={"posting_text": "Engineer"}).status_code, 400)
        missing_url = self.client.post("/jobs/add", data={
            "token": token, "posting_text": "Job title: Engineer\nJob URL: https://example.com/job"
        })
        self.assertEqual(missing_url.status_code, 400)
        self.assertIn(b"Enter the original listing URL", missing_url.data)
        self.assertIn(b"data-open-on-load", missing_url.data)
        bad = self.client.post("/jobs/add", data={"token": token, "posting_text": "", "url": "https://example.com/job"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn(b"Paste a job description", bad.data)
        bad_url = self.client.post("/jobs/add", data={"token": token, "posting_text": "Engineer", "url": "not a url"})
        self.assertEqual(bad_url.status_code, 400)
        response = self.client.post("/jobs/add", data={"token": token, "posting_text": "Job title: Engineer\nBuild things.", "url": "https://example.com/job"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(b"Original listing", self.client.get("/jobs/" + job_history.job_key("https://example.com/job")).data)
        self.assertEqual(self.client.get("/jobs/add").status_code, 404)

    def test_recruiter_posting_without_url_supports_resume_and_backfill(self):
        token = job_web.confirmation_signer.dumps({"add_job": True})
        posting = "Job title: Recruiter Engineer\nCompany: Example Co\nBuild data systems."
        data = {"token": token, "posting_text": posting, "without_url": "1",
                "url": "https://example.com/old-selection"}
        response = self.client.post("/jobs/add", data=data)
        self.assertEqual(response.status_code, 302)
        from urllib.parse import parse_qs, urlsplit
        key = parse_qs(urlsplit(response.location).query)["added"][0]
        self.assertTrue(key.startswith("local:"))
        self.assertEqual(job_history.saved_job(key)[0], "")
        loaded = job_web.load_saved_posting(key)
        self.assertIsNone(loaded["url"])
        self.assertEqual(loaded["posting_text"], posting)
        detail = self.client.get(f"/jobs/{key}")
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Recruiter Engineer", detail.data)
        self.assertNotIn(b"Original listing", detail.data)
        self.assertIn(b"Manual", self.client.get("/?source=Manual").data)
        self.assertEqual(self.client.post(f"/jobs/{key}/resume/confirm", data={"model": "qwen2.5:7b"}).status_code, 200)
        self.assertEqual(prospects.backfill(), 1)
        with job_history._database() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM prospective_jobs").fetchone()[0], 1)
        self.assertEqual(self.client.post("/jobs/add", data=data).status_code, 400)
        data["posting_text"] = posting + "\nDifferent opportunity."
        self.assertEqual(self.client.post("/jobs/add", data=data).status_code, 302)

    def test_recruiter_option_survives_validation_error(self):
        token = job_web.confirmation_signer.dumps({"add_job": True})
        response = self.client.post("/jobs/add", data={"token": token, "without_url": "1", "posting_text": ""})
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Paste a job description", response.data)
        self.assertRegex(response.data, rb'id="add-job-without-url"[^>]+checked')
        self.assertRegex(response.data, rb'id="add-job-url"[^>]+disabled')
        self.assertIn(b"data-open-on-load", response.data)

    def test_resume_brief_saves_manual_record_and_opens_resume_controls(self):
        self.assertIn(b"Resume from prompt", self.client.get("/").data)
        token = job_web.confirmation_signer.dumps({"resume_brief": True})
        prompt = (
            "Target profile: Independent Senior Technology Consultant\n"
            "This is a general-purpose standing résumé, not an application for a specific vacancy.\n"
            "Prioritize NYC municipal government and PEPFAR experience.\n"
            "Preserve factual accuracy and original accomplishment wording wherever possible."
        )
        data = {"token": token, "title": "Independent Senior Technology Consultant", "prompt": prompt}
        response = self.client.post("/jobs/resume-brief", data=data)
        self.assertEqual(response.status_code, 302)
        key = response.location.split("/jobs/", 1)[1]
        loaded = job_web.load_saved_posting(key)
        self.assertEqual(loaded["input_kind"], "resume_brief")
        self.assertEqual(loaded["source"], "manual")
        self.assertEqual(loaded["posting_text"], prompt)
        self.assertIsNone(loaded["url"])
        detail = self.client.get(response.location)
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Resume prompt", detail.data)
        self.assertIn(b'value="none" selected', detail.data)
        self.assertIn(b"Independent Senior Technology Consultant", self.client.get("/?source=Manual").data)
        with job_history._database() as connection:
            row = connection.execute("SELECT company, location, salary_range FROM prospective_jobs WHERE job_key = ?", (key,)).fetchone()
        self.assertEqual(row, (None, None, None))
        self.assertEqual(self.client.post(f"/jobs/{key}/resume/confirm", data={"model": "qwen2.5:7b"}).status_code, 200)
        self.assertEqual(prospects.backfill(), 1)
        self.assertEqual(self.client.post("/jobs/resume-brief", data=data).status_code, 400)

    def test_resume_brief_rejects_bad_token_and_preserves_invalid_form(self):
        self.assertEqual(self.client.post("/jobs/resume-brief", data={"title": "Consultant", "prompt": "Use Python"}).status_code, 400)
        wrong_token = job_web.confirmation_signer.dumps({"add_job": True})
        self.assertEqual(self.client.post("/jobs/resume-brief", data={"token": wrong_token}).status_code, 400)
        token = job_web.confirmation_signer.dumps({"resume_brief": True})
        for title, prompt in [("", "<script>alert(1)</script>"), ("Consultant", ""), ("x" * 161, "Use Python")]:
            with self.subTest(title=title):
                response = self.client.post("/jobs/resume-brief", data={"token": token, "title": title, "prompt": prompt})
                self.assertEqual(response.status_code, 400)
                self.assertRegex(response.data, rb'id="resume-brief-dialog"[^>]+data-open-on-load')
                self.assertNotIn(b"<script>alert(1)</script>", response.data)
        self.assertEqual(job_web._saved_jobs(), [])

    def test_manual_parser_keeps_missing_facts_empty(self):
        facts = manual_jobs.parse_posting(
            "Job title: Researcher\nCompany: N/A\nLocation: Not listed\nSalary: Unknown\nPosted: N/A\nResearch topics."
        )
        self.assertEqual(facts["job_title"], "Researcher")
        self.assertIsNone(facts["company"])
        self.assertIsNone(facts["location"])
        self.assertIsNone(facts["salary_range"])
        self.assertIsNone(facts["posted_at"])
        self.assertIsNone(facts["posted_text"])
        self.assertEqual(facts["remote_status"], "unknown")

    def test_all_saved_jobs_and_detail_even_without_optional_rows(self):
        first = self.save_idealist("a" * 32, "Data Engineer")
        second = self.save_idealist("b" * 32, "Research Analyst", facts=False)
        job_history.record_ai_result(
            "https://www.idealist.org/en/nonprofit-job/" + "a" * 32 + "-data-engineer",
            "Data Engineer", "local", "summarized", "Strong SQL role.",
        )

        listing = self.client.get("/")
        self.assertEqual(listing.status_code, 200)
        self.assertIn(b"Data Engineer", listing.data)
        self.assertIn(b"Research Analyst", listing.data)
        self.assertIn(b"2 postings collected", listing.data)

        detail = self.client.get(f"/jobs/{first}")
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Full posting body.", detail.data)
        self.assertIn(b"Strong SQL role.", detail.data)
        self.assertIn(b"Original listing", detail.data)

        missing_facts = self.client.get(f"/jobs/{second}")
        self.assertEqual(missing_facts.status_code, 200)
        self.assertIn(b"Research Analyst", missing_facts.data)
        self.assertIn(b"Full posting body.", missing_facts.data)

    def test_search_filters_pagination_and_return_to_results(self):
        first = self.save_idealist("a" * 32, "Data Engineer", company="Northstar")
        self.save_idealist("b" * 32, "Research Analyst", company="Southstar", facts=False)
        for number in range(25):
            self.save_idealist(f"{number:032x}", f"Role {number}")

        page_two = self.client.get("/?page=2")
        self.assertEqual(page_two.status_code, 200)
        self.assertIn(b"Page 2 of 2", page_two.data)
        self.assertEqual(page_two.data.count(b'<tr data-href='), 2)

        filtered = self.client.get("/?q=northstar&source=Idealist&remote=remote")
        self.assertIn(b"Data Engineer", filtered.data)
        self.assertNotIn(b"Research Analyst", filtered.data)
        self.assertIn(b"1 result", filtered.data)

        detail = self.client.get(f"/jobs/{first}?q=northstar&source=Idealist&remote=remote&page=2")
        self.assertIn(b"q=northstar", detail.data)
        self.assertIn(b"page=2", detail.data)
        self.assertEqual(self.client.get("/jobs/unknown").status_code, 404)

    def test_sort_headers_order_dates_across_pages_and_keep_context(self):
        keys = []
        for number in range(27):
            key = self.save_idealist(f"{number:032x}", f"Role {number:02d}")
            keys.append(key)
            with job_history._database() as connection:
                connection.execute(
                    "UPDATE prospective_jobs SET posted_at = ? WHERE job_key = ?",
                    (f"2026-10-{number + 1:02d}T12:00:00Z", key),
                )
        with job_history._database() as connection:
            connection.execute("UPDATE prospective_jobs SET posted_at = NULL WHERE job_key = ?", (keys[0],))

        newest = self.client.get("/?sort=posted&order=desc")
        self.assertEqual(newest.status_code, 200)
        self.assertIn(b'aria-sort="descending"', newest.data)
        self.assertLess(newest.data.index(b"Role 26"), newest.data.index(b"Role 25"))
        self.assertNotIn(b"Role 00", newest.data)
        self.assertIn(b"sort=posted&amp;order=asc", newest.data)

        oldest = self.client.get("/?sort=posted&order=asc&page=2")
        self.assertIn(b"Role 00", oldest.data)  # Unknown dates remain last.
        self.assertIn(b"Role 26", oldest.data)
        self.assertIn(b"sort=posted&amp;order=asc", oldest.data)

        filtered = self.client.get("/?q=Role+02&sort=posted&order=asc")
        self.assertIn(b"Role 02", filtered.data)
        self.assertIn(b'name="sort" value="posted"', filtered.data)
        detail = self.client.get(f"/jobs/{keys[2]}?sort=posted&order=asc")
        self.assertIn(b"sort=posted", detail.data)
        self.assertIn(b'name="order" value="asc"', detail.data)

        by_title = self.client.get("/?sort=title&order=desc")
        self.assertLess(by_title.data.index(b"Role 26"), by_title.data.index(b"Role 25"))

    def test_posting_text_is_escaped(self):
        key = self.save_idealist("c" * 32, "Security Engineer")
        path = self.root / f"{'c' * 32}.txt"
        path.write_text("Published 1 day ago\nSecurity Engineer\n<script>alert(1)</script>", encoding="utf-8")
        response = self.client.get(f"/jobs/{key}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"&lt;script&gt;alert(1)&lt;/script&gt;", response.data)
        self.assertNotIn(b"<script>alert(1)</script>", response.data)

    def test_remote_resume_works_without_ollama_and_revalidates_on_start(self):
        key = self.save_idealist("e" * 32, "Remote Engineer")
        model = "openrouter/vendor/model"
        with patch.object(job_web, "_available_models", return_value=([], "Ollama stopped")) as local, patch.object(job_web.resume_models, "openrouter_key", return_value="secret"), patch.object(job_web.resume_models, "openrouter_models", return_value=[{"id": model, "name": "Model"}]) as catalog:
            detail = self.client.get(f"/jobs/{key}")
            self.assertIn(b'OpenRouter', detail.data)
            self.assertIn(b'id="openrouter-dialog"', detail.data)
            self.assertIn(b'value="openrouter/qwen/qwen4-max" selected', detail.data)
            self.assertNotIn(b'name="model" required disabled', detail.data)
            local.reset_mock()
            confirm = self.client.post(f"/jobs/{key}/resume/confirm", data={"model": model})
            self.assertEqual(confirm.status_code, 200)
            self.assertIn(b"API charges", confirm.data)
            token = re.search(rb'name="token" value="([^"]+)"', confirm.data).group(1).decode()
            with patch.object(job_web.subprocess, "Popen"):
                started = self.client.post("/resume/start", data={"token": token})
            self.assertEqual(started.status_code, 302)
            local.assert_not_called()
            self.assertEqual(catalog.call_count, 2)
            status = tasks.read_status(tasks.TASK_ROOT / started.location.rsplit("/", 1)[-1])
            self.assertEqual(status["model"], model)
            self.assertNotIn("secret", json.dumps(status))
            catalog.return_value = []
            self.assertEqual(self.client.post("/resume/start", data={"token": token}).status_code, 400)
            self.assertEqual(self.client.post(f"/jobs/{key}/resume/confirm", data={"model": "__openrouter__"}).status_code, 400)

    def test_remote_catalog_endpoint_failure_and_missing_key(self):
        with patch.object(job_web.resume_models, "openrouter_key", return_value=""):
            self.assertEqual(self.client.get("/resume/models/openrouter").status_code, 503)
            key = self.save_idealist("f" * 32, "Engineer")
            detail = self.client.get(f"/jobs/{key}").data
            self.assertIn(b'value="openrouter/qwen/qwen4-max" disabled', detail)
            resume_picker = re.search(rb'<select[^>]*id="model"[^>]*>(.*?)</select>', detail, re.S).group(1)
            self.assertLess(resume_picker.index(b'value="openrouter/qwen/qwen4-max"'),
                            resume_picker.index(b'value="qwen2.5:7b"'))
            response = self.client.post(f"/jobs/{key}/resume/confirm", data={"model": "openrouter/vendor/model"})
            self.assertEqual(response.status_code, 400)
            self.assertIn(b"OPENROUTER_API_KEY", response.data)
        with patch.object(job_web.resume_models, "openrouter_models", return_value=[{"id": "openrouter/vendor/model"}]):
            self.assertEqual(self.client.get("/resume/models/openrouter").json["models"][0]["id"], "openrouter/vendor/model")

    def test_model_choice_requires_confirmation_and_starts_once(self):
        key = self.save_idealist("d" * 32, "Data Engineer")
        detail = self.client.get(f"/jobs/{key}")
        self.assertIn(b"Select a model", detail.data)
        self.assertIn(b"qwen2.5:7b", detail.data)

        invalid = self.client.post(f"/jobs/{key}/resume/confirm", data={"model": "not-installed"})
        self.assertEqual(invalid.status_code, 400)
        self.assertFalse(tasks.TASK_ROOT.exists())

        confirm = self.client.post(
            f"/jobs/{key}/resume/confirm", data={"model": "qwen2.5:7b", "q": "data"}
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertIn(b"Confirm and start", confirm.data)
        self.assertFalse(tasks.TASK_ROOT.exists())
        token = re.search(rb'name="token" value="([^"]+)"', confirm.data).group(1).decode()

        with patch.object(job_web.subprocess, "Popen") as launch:
            started = self.client.post("/resume/start", data={"token": token})
            repeated = self.client.post("/resume/start", data={"token": token})
        self.assertEqual(started.status_code, 302)
        self.assertEqual(repeated.status_code, 302)
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0][1:3],
                         ["-m", "job_miner.workers.resume"])
        self.assertEqual(launch.call_args.kwargs["cwd"], job_web.PROJECT_DIR)
        task_id = started.location.rsplit("/", 1)[-1]
        status = tasks.read_status(tasks.TASK_ROOT / task_id)
        self.assertEqual(status["job_id"], key)
        self.assertEqual(status["model"], "qwen2.5:7b")
        self.assertEqual(status["state"], "queued")
        self.assertEqual(status["rewrite_mode"], "none")
        self.assertIn(b"Selection queued", self.client.get(started.location).data)
        self.assertIn(b"Recent selection attempts", self.client.get(f"/jobs/{key}").data)
        status.update(
            state="failed", message="A custom resume could not be made because the selection did not pass validation.",
            errors=["summary has too few words"],
        )
        tasks.write_status(tasks.TASK_ROOT / task_id, status)
        failed_page = self.client.get(started.location)
        self.assertIn(b"Custom resume could not be made", failed_page.data)
        self.assertIn(b"summary has too few words", failed_page.data)

    def test_bullet_modes(self):
        key = self.save_idealist("f" * 32, "Engineer")
        self.assertIn(b'<option value="none" selected>', self.client.get(f"/jobs/{key}").data)
        for mode in ("none", "light", "targeted"):
            confirm = self.client.post(f"/jobs/{key}/resume/confirm", data={
                "model": "qwen2.5:7b", "rewrite_mode": mode,
            })
            self.assertEqual(confirm.status_code, 200)
            token = re.search(rb'name="token" value="([^"]+)"', confirm.data).group(1).decode()
            with patch.object(job_web.subprocess, "Popen"):
                started = self.client.post("/resume/start", data={"token": token})
            task_id = started.location.rsplit("/", 1)[-1]
            self.assertEqual(tasks.read_status(tasks.TASK_ROOT / task_id)["rewrite_mode"], mode)
        self.assertEqual(self.client.post(f"/jobs/{key}/resume/confirm", data={
            "model": "qwen2.5:7b", "rewrite_mode": "invalid",
        }).status_code, 400)

    def test_render_download_and_validation_gate(self):
        from tests.test_resume_selection import INVENTORY, SELECTION

        key = self.save_idealist("e" * 32, "Engineer")
        task_id = str(uuid4())
        task_dir = tasks.TASK_ROOT / task_id
        task_dir.mkdir(parents=True)
        (task_dir / "inventory.yaml").write_text(yaml.safe_dump(INVENTORY), encoding="utf-8")
        selection = task_dir / "selection.json"
        selection.write_text(json.dumps(SELECTION), encoding="utf-8")
        status = dict(task_id=task_id, job_id=key, model="qwen2.5:7b",
                      detail_url=f"/jobs/{key}", state="ready_for_review",
                      created_at=tasks.now_utc(), run_dir=str(task_dir),
                      selection_file=str(selection))
        tasks.write_status(task_dir, status)
        listing = self.client.get("/")
        self.assertIn(b"Resume Generated", listing.data)
        self.assertNotIn(b'aria-label="Resume generated"', listing.data)
        self.assertIn(b"Generate resume", self.client.get(f"/jobs/{key}").data)
        self.assertIn(b"Generate resume", self.client.get(f"/resume/{task_id}").data)
        token = job_web.confirmation_signer.dumps({"render_job": key})
        route = f"/resume/{task_id}/render"
        self.assertEqual(self.client.post(route).status_code, 400)
        with patch.object(render_resume, "PROJECT_DIR", self.root):
            response = self.client.post(route, data={"token": token})
            self.assertEqual(response.status_code, 200)
            self.assertIn("attachment;", response.headers["Content-Disposition"])
            filename = re.search(r'filename=([^;]+)', response.headers["Content-Disposition"]).group(1).strip('"')
            from job_tools.application_documents import outgoing_filename
            self.assertEqual(filename, outgoing_filename('resume'))
            saved_status = tasks.read_status(task_dir)
            filename = Path(saved_status['resume_file']).name
            self.assertRegex(filename, rf"^resume-\d{{8}}T\d{{12}}Z-{task_id}-[0-9a-f]{{32}}\.docx$")
            self.assertTrue((self.root / "generated_resumes" / filename).is_file())
            self.assertTrue(saved_status["resume_generated_at"])
            self.assertEqual(saved_status["resume_file"], str(self.root / "generated_resumes" / filename))
            self.assertIn(b'aria-label="Resume generated"', self.client.get("/").data)
            # Older renders have no status marker, but their filenames identify the request.
            with patch.object(tasks, "PROJECT_DIR", self.root):
                tasks.write_status(task_dir, status)
                self.assertIn(b'aria-label="Resume generated"', self.client.get("/").data)
                old_filename = self.root / "generated_resumes" / f"resume-{task_id}-{'a' * 32}.docx"
                (self.root / "generated_resumes" / filename).rename(old_filename)
                self.assertIn(b'aria-label="Resume generated"', self.client.get("/").data)
            document = Document(io.BytesIO(response.data))
            self.assertIn("Example Person", [p.text for p in document.paragraphs])
            response.close()
            selection.write_text("{}", encoding="utf-8")
            self.assertEqual(self.client.post(route, data={"token": token}).status_code, 422)
            selection.unlink()
            self.assertEqual(self.client.post(route, data={"token": token}).status_code, 422)
        status["state"] = "failed"
        tasks.write_status(task_dir, status)
        self.assertNotIn(b"Generate resume", self.client.get(f"/jobs/{key}").data)
        self.assertEqual(self.client.post(route, data={"token": token}).status_code, 409)
        self.assertEqual(self.client.post("/resume/invalid/render").status_code, 404)

    def test_installed_model_list_excludes_embedding_only_models(self):
        tags = Mock()
        tags.json.return_value = {"models": [{"name": "qwen2.5:7b"}, {"name": "nomic-embed-text:latest"}]}
        completion = Mock()
        completion.json.return_value = {"capabilities": ["completion"]}
        embedding = Mock()
        embedding.json.return_value = {"capabilities": ["embedding"]}
        with patch.object(job_web.requests, "get", return_value=tags), patch.object(
            job_web.requests, "post", side_effect=[completion, embedding]
        ):
            models, error = REAL_AVAILABLE_MODELS()
        self.assertIsNone(error)
        self.assertEqual(models, ["qwen2.5:7b"])

    def test_cancel_stops_the_matching_worker(self):
        task_id = str(uuid4())
        task_dir = tasks.TASK_ROOT / task_id
        task_dir.mkdir(parents=True)
        tasks.write_status(task_dir, {
            "task_id": task_id, "job_id": "greenhouse:123", "model": "qwen2.5:7b",
            "detail_url": "/", "state": "running", "created_at": tasks.now_utc(), "pid": 12345,
            "stage": "Generating selection — attempt 1 of up to 2",
            "stage_started_at": tasks.now_utc(),
        })
        running_page = self.client.get(f"/resume/{task_id}")
        self.assertIn(b"Current stage", running_page.data)
        self.assertIn(b"Generating selection", running_page.data)
        self.assertIn(b"Elapsed:", running_page.data)
        token = job_web.confirmation_signer.dumps({"cancel": task_id})
        process = Mock(returncode=0, stdout=f"python -m job_miner.workers.resume {task_dir}")
        with patch.object(job_web.subprocess, "run", return_value=process), patch.object(job_web.os, "kill") as kill:
            response = self.client.post(f"/resume/{task_id}/cancel", data={"token": token})
        self.assertEqual(response.status_code, 302)
        kill.assert_called_once()
        self.assertEqual(tasks.read_status(task_dir)["state"], "canceled")
        self.assertIn(b"Selection canceled", self.client.get(f"/resume/{task_id}").data)


if __name__ == "__main__":
    unittest.main()
