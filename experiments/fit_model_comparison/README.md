# Saved DeepSeek vs local Qwen

This isolated experiment selects exactly the ten saved grades from
`openrouter/deepseek/deepseek-v4.1-flash-1017` and makes one request each to
`qwen3.8-27b-16k:latest`. It refuses changed posting hashes, inventory hashes, or
prompt versions. It uses the production prompt builder, local request settings,
validators, named-tool checks, shared grading lock, and GPU monitoring. Normal
pacing starts requests for up to five minutes, then respects a ten-minute cooldown.
`--pacing per-job` instead cools down after every request. There are no retries or repairs.

Prepare frozen inputs and baseline grades without inference:

```sh
.venv/bin/python -m experiments.fit_model_comparison.run
```

Prepare and execute a fresh run:

```sh
.venv/bin/python -m experiments.fit_model_comparison.run --execute
```

For a smaller sample, pass `--limit 5`. This selects the first five in original
grading order, without filtering by scores or local results.

Artifacts are private and Git-ignored under
`generated_experiments/fit_model_comparison/<timestamp>/`. The manifest records
model digest and settings; `comparison.md` retains both assessments;
`metrics.json` summarizes validity, scores, tiers, and timing. Raw responses,
thinking text, and GPU measurements remain available for review. Each run must use
a fresh output directory. A failed local assessment remains failed in the report.

The runner never calls the persistent grader. Baselines are read through SQLite
read-only mode, and before/after hashes verify saved-grade integrity. Only shared
cooldown state is updated by the existing experiment request helper. The final
cooldown stays reserved after the runner exits.

Interpret this as a comparison of the existing deployed grading paths: local
schema-constrained output versus remote JSON-object mode. Exact historical
request bytes, provider routing, timing, and usage were not retained. Matching
input hashes and prompt version establish reproducible reconstructed prompts,
not proof of identical historical request bytes. DeepSeek is a comparator, not
ground truth; semantic review must inspect original postings and frozen cited
evidence. This sample has no baseline strong-fit cases.
