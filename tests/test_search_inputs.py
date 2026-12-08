import unittest
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from job_miner.search.workflow import resolve_search_inputs


class SearchInputTests(unittest.TestCase):
    def test_blank_inputs_use_environment_defaults(self):
        with patch.dict("os.environ", {
            "JOB_SEARCH_KEYWORDS": "data analyst",
            "JOB_SEARCH_LOCATION": "nyc",
        }):
            self.assertEqual(resolve_search_inputs(" ", " "), ("data analyst", "nyc"))
            self.assertEqual(resolve_search_inputs("engineer", "remote"), ("engineer", "remote"))
            self.assertEqual(resolve_search_inputs("engineer", "New York"), ("engineer", "nyc"))

    def test_missing_keyword_or_location_errors(self):
        with patch.dict("os.environ", {
            "JOB_SEARCH_KEYWORDS": "",
            "JOB_SEARCH_LOCATION": "nyc",
        }):
            with self.assertRaisesRegex(ValueError, "Enter job keywords"):
                resolve_search_inputs("", "")
        with patch.dict("os.environ", {
            "JOB_SEARCH_KEYWORDS": "data analyst",
            "JOB_SEARCH_LOCATION": "",
        }):
            with self.assertRaisesRegex(ValueError, "Enter a location"):
                resolve_search_inputs("", "")
        with patch.dict("os.environ", {
            "JOB_SEARCH_KEYWORDS": "data analyst",
            "JOB_SEARCH_LOCATION": "Boston",
        }):
            with self.assertRaisesRegex(ValueError, "nyc.*remote"):
                resolve_search_inputs("", "")

    def test_cli_passes_contract_options_to_workflow(self):
        from job_miner.cli import search
        with patch.object(search, "JobCrew") as crew, patch.object(search, "snapshot"), patch.object(search, "format_run", return_value=""), patch("builtins.print"):
            search.main(["--keywords", "data analyst", "--location", "remote", "--no-summary",
                         "--idealist-sort", "newest", "--idealist-job-type", "contract", "--idealist-only"])
        crew.assert_called_once_with("data analyst", "remote", model="openhermes", summarize=False,
                                     idealist_sort="newest", idealist_job_type="contract", idealist_only=True)
        crew.return_value.run.assert_called_once_with()
        with patch.object(search, "JobCrew") as crew, patch("sys.stderr"):
            with self.assertRaises(SystemExit) as error:
                search.main(["--idealist-job-type", "invalid"])
        self.assertEqual(error.exception.code, 2)
        crew.assert_not_called()

    def test_noninteractive_cli_fails_without_inputs_instead_of_prompting(self):
        env = os.environ.copy()
        env["JOB_SEARCH_KEYWORDS"] = ""
        env["JOB_SEARCH_LOCATION"] = ""
        result = subprocess.run(
            [sys.executable, "-m", "job_miner.cli.search", "--keywords", "", "--location", ""],
            cwd=Path(__file__).resolve().parents[1], env=env, input="", text=True,
            capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Enter job keywords", result.stderr)
        self.assertNotIn("EOFError", result.stderr)


if __name__ == "__main__":
    unittest.main()
