"""Representative rubric inputs and hand-authored outputs; no model inference.

Prompt assertions protect semantic instructions. Validation assertions protect
the response contract, not the truth of a model's free-text reasoning.
"""

from copy import deepcopy
import json
import unittest

from job_miner.cli import grade


INVENTORY = {
    "experience": [{"accomplishments": [
        {"id": "GOV-API", "original_text":
         "Built and maintained Flask APIs and microservices for government health programs."},
        {"id": "HEALTH-TEST", "original_text":
         "Implemented integration tests and monitoring for government healthcare APIs."},
    ]}],
    "projects": [{"accomplishments": [
        {"id": "PROJECT-ETL", "original_text":
         "Independent personal project: built a Python ETL pipeline and API with automated tests; "
         "a local prototype, with no employer or production deployment."},
    ]}],
}


def requirement(text, status, ids, reason):
    return {"requirement": text, "status": status, "evidence_ids": ids, "reason": reason}


class ProductionGradingRegressionTests(unittest.TestCase):
    def setUp(self):
        self.inventory = deepcopy(INVENTORY)
        self.evidence = grade.inventory_evidence(self.inventory)

    def rubric_for(self, job):
        prompt = grade.build_prompt({"posting_text": job}, self.inventory, self.evidence)
        rubric, data = prompt.split("\n\nJOB POSTING:\n", 1)
        posting, data = data.split("\n\nCANDIDATE BACKGROUND:\n", 1)
        _, sources = data.split("\n\nACCOMPLISHMENT EVIDENCE:\n", 1)
        self.assertEqual(posting, job)
        self.assertEqual(json.loads(sources), self.evidence)
        return rubric

    def validate_example(self, *requirements, summary="Relevant capability with stated limitations."):
        example = {"score": 72, "summary": summary, "requirements": list(requirements)}
        original = deepcopy(example)
        result = grade.check_named_tools(grade.validate_grade(example, self.evidence), self.evidence)
        self.assertEqual(result, {**original, "tier": "possible"})
        return result

    def api_match(self):
        return requirement("Backend/API engineering", "match", ["GOV-API"],
                           "Flask APIs and microservices demonstrate comparable backend capability.")

    def integration_match(self):
        return requirement("Integration testing", "match", ["HEALTH-TEST"],
                           "Implemented integration tests for healthcare APIs.")

    def test_cross_industry_backend_credit_without_inventing_domain_experience(self):
        rubric = self.rubric_for(
            "Build backend APIs and microservices for an online retail marketplace. "
            "Integration testing is a core responsibility.")
        self.assertIn("Credit transferable capability across industries", rubric)
        self.assertIn("when the underlying work is genuinely comparable", rubric)
        self.assertIn("do not claim such experience without explicit evidence", rubric)
        self.assertIn("Do not add a separate domain gap", rubric)
        self.validate_example(self.api_match(), self.integration_match(), summary=
                              "Relevant government/health engineering transfers; retail experience is not evidenced.")

    def test_specialist_hipaa_ownership_is_not_inferred_from_healthcare_work(self):
        rubric = self.rubric_for(
            "Build healthcare APIs. Production HIPAA compliance ownership is required.")
        self.assertIn("specialized experience absent from the evidence, mark it partial or gap", rubric)
        self.assertIn("Every match reason must be supported by the cited source wording", rubric)
        self.assertNotIn("HIPAA", " ".join(self.evidence.values()))
        self.validate_example(self.api_match(), requirement(
            "Production HIPAA compliance ownership", "gap", [],
            "General healthcare API work does not establish production HIPAA compliance ownership."))

    def test_preferred_vendor_is_distinct_from_core_api_work(self):
        rubric = self.rubric_for(
            "Required: backend APIs and integration testing. BigQuery experience is preferred.")
        self.assertIn("Distinguish required/core qualifications from preferred qualifications", rubric)
        self.assertIn("less impact than missing central responsibilities", rubric)
        self.assertIn("do not treat preferred qualifications as mandatory", rubric)
        self.validate_example(self.api_match(), self.integration_match(), requirement(
            "Preferred BigQuery experience", "gap", [],
            "BigQuery is not evidenced; this is preferred rather than a core responsibility."))

    def test_unknown_work_authorization_can_remain_unresolved_in_summary(self):
        rubric = self.rubric_for(
            "Build backend APIs and integration tests. Must be authorized to work in the US.")
        self.assertIn("Do not assume unknown eligibility is failed eligibility", rubric)
        self.assertIn("Mention unresolved eligibility in the summary for verification", rubric)
        self.assertIn("without a failed requirement row or score penalty solely for missing information", rubric)
        self.assertNotIn("authorization", " ".join(self.evidence.values()))
        self.validate_example(self.api_match(), self.integration_match(), summary=
                              "Relevant API and testing experience. US work authorization is unknown; verify.")

    def test_independent_project_supports_capability_with_source_limits_preserved(self):
        rubric = self.rubric_for(
            "Develop Python ETL pipelines and APIs. Demonstrated project experience is accepted.")
        self.assertEqual(self.evidence["PROJECT-ETL"],
                         self.inventory["projects"][0]["accomplishments"][0]["original_text"])
        self.assertIn("Explain the capability supported by the cited evidence and its relevance", rubric)
        self.assertIn("Every match reason must be supported by the cited source wording", rubric)
        self.validate_example(requirement(
            "Python ETL pipeline development", "match", ["PROJECT-ETL"],
            "Independent prototype demonstrates Python ETL capability; no employer or production deployment."),
            self.api_match())

    def test_validation_rejects_invented_ids_and_unsupported_status_id_combinations(self):
        for status, ids in (("match", ["RETAIL-INVENTED"]), ("partial", ["HIPAA-INVENTED"]),
                            ("match", []), ("partial", []), ("gap", ["GOV-API"]),
                            ("unknown", [])):
            with self.subTest(status=status, ids=ids):
                example = {"score": 72, "summary": "Review required.", "requirements": [
                    self.api_match(), requirement("Specialist requirement", status, ids, "Review evidence.")]}
                with self.assertRaises(ValueError):
                    grade.validate_grade(example, self.evidence)

    def test_transferable_evidence_for_named_vendor_remains_partial(self):
        example = {"score": 72, "summary": "ETL capability transfers; vendor experience is unproven.",
                   "requirements": [self.api_match(), requirement(
                       "BigQuery ETL development", "match", ["PROJECT-ETL"],
                       "Independent ETL project demonstrates pipeline capability.")]}
        result = grade.check_named_tools(grade.validate_grade(example, self.evidence), self.evidence)
        self.assertEqual(result["requirements"][1]["status"], "partial")
        self.assertIn("do not explicitly mention BigQuery", result["requirements"][1]["reason"])
        self.assertEqual((result["score"], result["tier"]), (72, "possible"))


if __name__ == "__main__":
    unittest.main()
