"""Exercise fit grading without requiring a live Ollama model."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import job_miner.cli.grade as fit_grader
from job_miner.cli import grade_batch
from job_tools import job_history
from job_miner.web.app import app


class FitGraderPromptTests(unittest.TestCase):
    def setUp(self):
        self.posting = {"posting_text": "Build healthcare APIs; clinical expertise preferred."}
        self.inventory = {
            "skills": [{"original_text": "Python and SQL"}],
            "certifications": [{"original_text": "Cloud certification"}],
            "education": [{"degree": "Computer Science"}],
            "experience": [{"accomplishments": [{
                "id": "API-001", "original_text": "Built retail APIs and ETL pipelines.",
                "tags": ["unverified healthcare expertise"],
            }]}],
        }
        self.evidence = fit_grader.inventory_evidence(self.inventory)
        self.prompt = fit_grader.build_prompt(self.posting, self.inventory, self.evidence)
        self.rubric = self.prompt.split("\n\nJOB POSTING:\n", 1)[0]

    def test_transferable_credit_keeps_exact_experience_and_specialist_limits(self):
        for instruction in (
            "Credit transferable capability across industries",
            "APIs, ETL/data pipelines, backend systems, architecture, testing, analytics platforms, cloud systems",
            "Explain the capability supported by the cited evidence and its relevance",
            "industry, product, customer environment, or technology; do not claim such experience without explicit evidence",
            "specialized experience absent from the evidence, mark it partial or gap",
            "Do not add a separate domain gap or penalize a different industry merely because the employer names its domain",
        ):
            with self.subTest(instruction=instruction):
                self.assertIn(instruction, self.rubric)
        self.assertNotIn("A missing role-specific domain is a meaningful gap", self.rubric)

    def test_preferred_qualifications_unknown_eligibility_and_stretch_roles(self):
        for instruction in (
            "Distinguish required/core qualifications from preferred qualifications in the reasons and score",
            "should normally have less impact than missing central responsibilities",
            "location, work authorization, graduation date, clearance status",
            "Mention unresolved eligibility in the summary for verification, without a failed requirement row or score penalty solely for missing information",
            "substantial relevant capability can coexist with clearly stated gaps",
            "Weigh gaps by their importance to the core work",
        ):
            with self.subTest(instruction=instruction):
                self.assertIn(instruction, self.rubric)

    def test_prompt_preserves_source_data_and_response_contract(self):
        rubric, data = self.prompt.split("\n\nJOB POSTING:\n", 1)
        posting, data = data.split("\n\nCANDIDATE BACKGROUND:\n", 1)
        background, evidence = data.split("\n\nACCOMPLISHMENT EVIDENCE:\n", 1)
        self.assertEqual(posting, self.posting["posting_text"])
        self.assertEqual(json.loads(background), {
            "skills": ["Python and SQL"], "certifications": ["Cloud certification"],
            "education": self.inventory["education"],
        })
        self.assertEqual(json.loads(evidence), self.evidence)
        self.assertNotIn("unverified healthcare expertise", self.prompt)
        self.assertIn("Use only accomplishment IDs in the evidence map", rubric)
        self.assertIn("mark it gap and use an empty evidence_ids list", rubric)
        shape = rubric.split("Return JSON only, with this shape: ", 1)[1].split(". Include", 1)[0]
        contract = json.loads(shape.replace('integer', '0'))
        self.assertEqual(set(contract), {"score", "summary", "requirements"})
        self.assertEqual(set(contract["requirements"][0]),
                         {"requirement", "status", "evidence_ids", "reason"})


class FitGraderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        database_patch = patch.object(job_history, "HISTORY_DB_PATH", self.root / "history.sqlite3")
        database_patch.start()
        self.addCleanup(database_patch.stop)
        batch_directory_patch = patch.object(grade_batch, "PROJECT_DIR", self.root)
        batch_directory_patch.start()
        self.addCleanup(batch_directory_patch.stop)
        self.client = app.test_client()

    def save(self, name):
        url = f"https://example.org/jobs/{name}"
        path = self.root / f"{name}.txt"
        path.write_text(f"{name}\nBuild scalable data platforms with Python.", encoding="utf-8")
        job_history.record_processed(url, str(path))
        return job_history.job_key(url), path

    @staticmethod
    def model_grade(source_id="BAO-001"):
        return {"score": 82, "summary": "Strong platform engineering experience.",
                "requirements": [
                    {"requirement": "Scalable data platforms", "status": "match",
                     "evidence_ids": [source_id], "reason": "Built a scalable analytics platform."},
                    {"requirement": "Python", "status": "gap", "evidence_ids": [],
                     "reason": "The cited accomplishment does not prove this requirement."},
                ]}

    def test_single_job_persists_evidence_and_skips_unchanged_inputs(self):
        key, path = self.save("platform-engineer")
        with patch.object(fit_grader, "request_grade", side_effect=lambda *args: self.model_grade()) as model:
            self.assertEqual(fit_grader.main(["--job", key, "--model", "local-model"]), 0)
            self.assertEqual(fit_grader.main(["--job", key, "--model", "local-model"]), 0)
            self.assertEqual(model.call_count, 1)
            path.write_text("Platform engineer\nBuild Python APIs and pipelines.", encoding="utf-8")
            self.assertEqual(fit_grader.main(["--job", key, "--model", "local-model"]), 0)
            self.assertEqual(model.call_count, 2)
            self.assertEqual(fit_grader.main(["--job", key, "--model", "local-model", "--force"]), 0)
            self.assertEqual(model.call_count, 3)
        with job_history._database() as connection:
            self.assertEqual(connection.execute(
                "SELECT score, tier, model FROM job_fit_grades WHERE job_key = ?", (key,)
            ).fetchone(), (82, "strong", "local-model"))
        listing = self.client.get("/?sort=fit")
        self.assertIn(b"Strong", listing.data)
        self.assertIn(b"82", listing.data)
        detail = self.client.get(f"/jobs/{key}")
        self.assertIn(b"BAO-001", detail.data)
        self.assertIn(b"Built a scalable analytics platform", detail.data)

    def test_all_skips_hidden_and_invalid_citation_does_not_replace_grade(self):
        visible, _ = self.save("visible")
        hidden, _ = self.save("hidden")
        with job_history._database() as connection:
            connection.execute("UPDATE processed_jobs SET hidden_at = CURRENT_TIMESTAMP WHERE job_key = ?", (hidden,))
        with patch.object(fit_grader, "request_grade", return_value=self.model_grade()) as model:
            self.assertEqual(fit_grader.main(["--all", "--model", "local-model"]), 0)
            model.assert_called_once()
        with patch.object(fit_grader, "request_grade", return_value=self.model_grade("MADE-UP")):
            self.assertEqual(fit_grader.main(["--job", visible, "--model", "another-model"]), 1)
        with job_history._database() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM job_fit_grades").fetchone()[0], 1)
            self.assertEqual(connection.execute(
                "SELECT model FROM job_fit_grades WHERE job_key = ?", (visible,)
            ).fetchone()[0], "local-model")

    def test_model_schema_only_allows_inventory_ids(self):
        schema = fit_grader.grade_schema({"BAO-001": "Built a platform"})
        allowed = schema["properties"]["requirements"]["items"]["properties"]["evidence_ids"]["items"]["enum"]
        self.assertEqual(allowed, ["BAO-001"])

    def test_prompt_version_change_regrades_cached_job(self):
        key, _ = self.save("cached")
        with patch.object(fit_grader, "request_grade", side_effect=lambda *args: self.model_grade()) as model:
            with patch.object(fit_grader, "PROMPT_VERSION", "fit-grader-v4"):
                self.assertEqual(fit_grader.main(["--job", key, "--model", "local-model"]), 0)
            self.assertEqual(fit_grader.main(["--job", key, "--model", "local-model"]), 0)
            self.assertEqual(model.call_count, 2)

    def test_score_tier_boundaries_are_preserved(self):
        for score, tier in ((0, "weak"), (49, "weak"), (50, "possible"),
                            (74, "possible"), (75, "strong"), (100, "strong")):
            with self.subTest(score=score):
                grade = self.model_grade()
                grade["score"] = score
                self.assertEqual(fit_grader.validate_grade(grade, {"BAO-001": "Built a platform"})["tier"], tier)

    def test_openrouter_request_and_invalid_responses(self):
        expected = self.model_grade()
        with patch.object(fit_grader.resume_models, 'openrouter_key', return_value='test-key'), patch.object(
            fit_grader.requests, 'post'
        ) as post:
            post.return_value.json.return_value = {'choices': [
                {'finish_reason': 'stop', 'message': {'content': json.dumps(expected)}}]}
            self.assertEqual(fit_grader.request_grade('posting', 'openrouter/vendor/model', {}), expected)
            self.assertEqual(post.call_args.args[0], 'https://openrouter.ai/api/v1/chat/completions')
            self.assertEqual(post.call_args.kwargs['json']['model'], 'vendor/model')
            self.assertEqual(post.call_args.kwargs['json']['messages'][0]['content'], 'posting')
            self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer test-key')
            for result in ({'choices': []}, {'choices': [{'finish_reason': 'length'}]},
                           {'choices': [{'message': {'content': ''}}]}):
                post.return_value.json.return_value = result
                with self.assertRaises(ValueError):
                    fit_grader.request_grade('posting', 'openrouter/vendor/model', {})
        with patch.object(fit_grader.resume_models, 'openrouter_key', return_value=''), patch.object(
            fit_grader.requests, 'post'
        ) as post:
            with self.assertRaisesRegex(ValueError, 'OPENROUTER_API_KEY'):
                fit_grader.request_grade('posting', 'openrouter/vendor/model', {})
            post.assert_not_called()

    def test_request_unloads_model_even_when_grade_is_invalid(self):
        # Ollama must receive the unload policy before local parsing/validation:
        # a malformed grade must not leave the runner's cache accumulating.
        with patch.object(fit_grader.requests, "post") as post:
            post.return_value.json.return_value = {"response": "invalid JSON"}
            with self.assertRaises(json.JSONDecodeError):
                fit_grader.request_grade("posting", "local-model", {"BAO-001": "Evidence"})
            self.assertEqual(post.call_args.kwargs["json"]["keep_alive"], 0)
            self.assertFalse(post.call_args.kwargs["json"]["stream"])

    def test_full_match_requires_named_tool_in_cited_evidence(self):
        grade = self.model_grade()
        grade["requirements"][0]["requirement"] = "Use SQL and BigQuery"
        grade = fit_grader.validate_grade(grade, {"BAO-001": "Built SQL pipelines"})
        fit_grader.check_named_tools(grade, {"BAO-001": "Built SQL pipelines"})
        self.assertEqual(grade["requirements"][0]["status"], "partial")
        self.assertIn("BigQuery", grade["requirements"][0]["reason"])

    def test_fit_sort_puts_highest_score_first_and_ungraded_last(self):
        high, _ = self.save("high-fit")
        low, _ = self.save("low-fit")
        self.save("ungraded")
        inventory_bytes = fit_grader.INVENTORY_PATH.read_bytes()
        inventory = fit_grader.yaml.safe_load(inventory_bytes)
        evidence = fit_grader.inventory_evidence(inventory)
        inventory_hash = hashlib.sha256(inventory_bytes).hexdigest()
        with patch.object(fit_grader, "request_grade", side_effect=lambda *args: self.model_grade()):
            fit_grader.grade_job(high, model="model", inventory=inventory,
                                 inventory_hash=inventory_hash, evidence=evidence)
        low_grade = self.model_grade()
        low_grade["score"] = 32
        with patch.object(fit_grader, "request_grade", return_value=low_grade):
            fit_grader.grade_job(low, model="model", inventory=inventory,
                                 inventory_hash=inventory_hash, evidence=evidence)
        page = self.client.get("/?sort=fit")
        self.assertEqual(page.status_code, 200)
        self.assertLess(page.data.index(b"high-fit"), page.data.index(b"low-fit"))
        self.assertLess(page.data.index(b"low-fit"), page.data.index(b"ungraded"))
        default_page = self.client.get("/")
        self.assertLess(default_page.data.index(b"high-fit"), default_page.data.index(b"low-fit"))


if __name__ == "__main__":
    unittest.main()
