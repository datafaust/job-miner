# Fit grading: thinking on vs off

Run from the repository root. This is a five-job, ten-request exploratory
comparison. It never calls `grade_job()` or writes production grades. It uses the
same prompts, JSON schema, validators and named-tool checks as normal grading.
Only `think` changes between paired requests. Normal grading still defaults to
thinking enabled.

The default sample contains five visible postings that were open when selected,
spanning existing fit scores 5, 25, 35, 58 and 92 (accounting, sales, mobile,
platform engineering and data science). These existing grades only informed
sampling; they are not ground truth. Edit `sample_jobs.json` or pass `--sample`
with a JSON array of exactly five unique saved job IDs.

Prepare frozen inputs without contacting Ollama or running inference:

```sh
.venv/bin/python -m experiments.fit_thinking.run
```

The printed directory contains the candidate inventory, evidence map, five saved
postings, five exact prompts, and a manifest with hashes and condition order.
Generated artifacts are ignored by Git under
`generated_experiments/fit_thinking/<run-id>/`.

Inspect the frozen inputs, then execute that experiment:

```sh
.venv/bin/python -m experiments.fit_thinking.run --run-dir generated_experiments/fit_thinking/<run-id> --execute --monitor-gpu
```

Or prepare and execute together with `--execute`. The default model is
`qwen3.5-27b-16k:latest`; `--model` can select another installed thinking model
when preparing a new experiment. The preflight records the installed model digest
and metadata and requires its advertised `thinking` capability. A disabled run
that returns thinking text is marked failed. This checks the observable API
behavior, not the model's internal computation.

Requests run sequentially under the existing grading lock. They respect persisted
cooldown and reserve ten minutes after **each request**, including failures and
the final request. The final cooldown remains reserved in shared grading state;
the runner can exit without sleeping through it. Expect at least 90 minutes of
between-request cooldown, plus inference time and any initial cooldown. The
runner does not enable scheduled grading. GPU monitoring is optional and samples
request phases only, not cooldown; unavailable sensors are reported without
failing inference. Avoid other inference workloads during timing comparisons.

Both conditions keep temperature 0, 16,384 context, 8,192 output-token limit,
`keep_alive=0`, the same schema and the model's other defaults. Model runners
unload between requests just as in production. Enabled/disabled order alternates
between jobs; one run per condition is exploratory, not a statistical conclusion.
Length-limited outputs count as failures; no repairs or automatic retries occur.

Each condition folder contains raw Ollama responses (including any thinking
text), request metrics, raw parsed grades, validated grades and final grades.
Artifacts contain private candidate/posting data; keep them local. Invalid JSON
and length-limit responses are retained too. HTTP failures retain error details.
Ctrl+C preserves completed results and marks the experiment interrupted. Started
experiments cannot be resumed or overwritten: prepare a new directory to rerun.

`comparison.md` updates as requests finish and includes scores, deltas, elapsed
time, generated tokens, validation failures, complete assessments and optional
GPU summaries. Cite the frozen evidence map when reviewing requirement coverage,
domain gaps and citation correctness; higher scores alone are not evidence of
better grading. Regenerate the report without inference:

```sh
.venv/bin/python -m experiments.fit_thinking.compare generated_experiments/fit_thinking/<run-id>
```

The only shared grading API additions are keyword-only `think=True` and
`on_response=None` parameters on `request_grade()`. The callback captures the
response before parsing/validation and leaves ordinary callers unchanged. The
experiment updates the shared cooldown table only; it leaves grades, failure
retry queues, application status and other job facts untouched.
