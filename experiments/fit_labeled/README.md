# User-labeled production fit evaluation

An isolated DeepSeek experiment using the current production `build_prompt`,
`request_grade`, `validate_grade`, and `check_named_tools` functions. It reuses the
existing experiment JSON writer and read-only saved-grade lookup. It never calls
`grade_job`, saves production grades, changes defaults, or modifies cooldown state.

Select approximately 30 fresh saved jobs and label them **before inspecting model
results**. Use the user's judgment as the reference; no other model is ground
truth. Preparation rejects jobs with existing production grades. Also avoid jobs
already reviewed in prior experiments: that history is not automatically tracked.
No fixed sample size or acceptance threshold is imposed.

Create a private JSON file, for example
`generated_experiments/fit_labeled_labels.json` (replace these IDs with saved job IDs):

```json
[
  {"job_key": "greenhouse:example-1", "label": "worth_applying"},
  {"job_key": "lever:example-2", "label": "credible_stretch"},
  {"job_key": "ashby:example-3", "label": "irrelevant"}
]
```

These are the only accepted label categories. Each job key must be distinct.
Labels are stored in the manifest and reports, never sent to the grader.

For an existing human-review sample, open **Experiments** in the Flask app at
`/experiments`. Its `labels.json` uses empty strings for unlabeled jobs. The page
saves each choice immediately and resumes at the next unlabeled job. Use 1, 2,
and 3 for the three labels, or the arrow keys to review adjacent jobs. No model
assessment is shown or executed by these pages.

Once labeling is complete, prepare the existing evaluator with the reviewed
snapshots rather than reloading current saved postings:

```sh
.venv/bin/python -m experiments.fit_labeled.run \
  --sample-dir generated_experiments/fit_labeled_review/20261201T142804Z \
  --labels generated_experiments/fit_labeled_review/20261201T142804Z/labels.json \
  --output generated_experiments/fit_labeled/20261201T142804Z-evaluation

.venv/bin/python -m experiments.fit_labeled.run \
  --run-dir generated_experiments/fit_labeled/20261201T142804Z-evaluation --execute
```

`--sample-dir` reads the same `cohort.json`, `labels.json`, and hash-checked
`frozen/*.txt` files as the browser. It requires every job to be labeled and the
labels file to belong to that sample. It never reloads descriptions from the
production database or websites. The evaluator freezes those exact descriptions
and records the source review directory in its manifest. Evidence is frozen from
the current accomplishment inventory at evaluation preparation, as before.

Future review samples use the same artifacts under a directly contained directory
in `generated_experiments/fit_labeled_review/`: a nonempty `cohort.json` with unique
`job_key` values, display metadata (`title`, `company`, `location`, optional
`salary`), `frozen_description` paths within `frozen/`, and `posting_sha256`
hashes; plus matching `{job_key, label}` rows in `labels.json`. They are discovered
without registration. Signed forms bind saves to the experiment, job and frozen
description hash. A file lock and atomic replacement preserve edits across tabs
and interrupted sessions. The original review document and ZIP remain unchanged;
the live labeling record is `labels.json`.

Freeze postings, evidence, inventory, and the revised production prompts without
making API calls:

```sh
.venv/bin/python -m experiments.fit_labeled.run \
  --labels generated_experiments/fit_labeled_labels.json \
  --output generated_experiments/fit_labeled/run-01
```

Review the frozen inputs, then execute with `OPENROUTER_API_KEY` configured through
the existing application environment. This makes one paid request per job:

```sh
.venv/bin/python -m experiments.fit_labeled.run \
  --run-dir generated_experiments/fit_labeled/run-01 --execute
```

Alternatively add `--execute` to the preparation command. The experiment defaults
to the existing comparison experiment's DeepSeek model,
`openrouter/deepseek/deepseek-v4.1-flash-1017`. Override it during preparation with
`--model openrouter/deepseek/MODEL_ID` if needed; this never changes production
configuration. Execution uses the frozen model and production transport settings.
Frozen inventory/evidence and prompt hashes are checked before requests. Runs
cannot be executed twice; failed requests stay failed, with zero retries/repairs.
Prepare a separate directory for a deliberate rerun.

Artifacts (under the existing Git-ignored `generated_experiments/` directory):

- `summary.md`: compact label-versus-tier distribution, missed worthwhile jobs,
  serious false positives, claim findings, failures/retries, and cost availability.
- `metrics.json`: the same metrics with affected job IDs and detailed findings.
- `records.json`: each user label, model/provider, production score/tier, selected
  requirements, match/partial/gap statuses, evidence IDs, errors, usage and raw grade.
- `results/`: individual results and raw provider responses, including responses
  that fail JSON parsing or validation when the production callback receives them.
- `inputs/` and `manifest.json`: frozen sources, prompts, hashes and run metadata.

Worthwhile misses mean `worth_applying` or `credible_stretch` graded **weak**.
Serious false positives mean `irrelevant` graded **strong**. Failed/not-run jobs
are separate columns, not silently counted as weak or omitted. Production tiers
remain weak 0–49, possible 50–74, strong 75–100.

Automatic claim diagnostics cover invalid evidence IDs and production named-tool
match downgrades. These are review findings, not a complete semantic audit. Valid
IDs do not establish support for exact domain experience, compliance ownership,
or employer/production claims. Review the raw grade, frozen posting and evidence
manually. Record unsupported claims in a private JSON object, keyed by cohort job
ID, with a list of specific notes per job:

```json
{
  "greenhouse:example-1": [
    "The cited personal prototype does not support the claimed production ownership."
  ]
}
```

Regenerate the report without inference, including these findings:

```sh
.venv/bin/python -m experiments.fit_labeled.run \
  --run-dir generated_experiments/fit_labeled/run-01 \
  --review generated_experiments/fit_labeled_review.json
```

Pass the review file each time you regenerate a report to retain its notes.
Without `--review`, reporting includes automatic findings only. No findings does
not mean the claims were verified. Cost sums available `usage.cost` metadata,
including invalid responses, and reports how many responses have cost data;
missing cost is unknown, not free. Network/HTTP failures may have no response or
cost metadata. This runner adds no pricing lookup or extra evaluation model calls.

Tests use synthetic labels and mocked responses, with no paid requests:

```sh
.venv/bin/python -m unittest tests.test_fit_labeled
.venv/bin/python -m unittest discover -s tests
```
