# Ling screening pilot

A separate, manual screening pilot using `openrouter/inclusionai/ling-3.0-flash`
through Ant Digital, with reasoning off and native JSON schema. It does not change
production fit grades, defaults, schedules, application records or GPU settings.

Prepare a new 20-job sample without inference:

```sh
.venv/bin/python -m experiments.ling_pilot.run
```

Prepare and screen it:

```sh
.venv/bin/python -u -m experiments.ling_pilot.run --execute --limit 20
```

`--seed 43` is the default; `--limit` accepts 1–100. Each executed run excludes job
IDs present in previous executed/interrupted experiment and pilot manifests.
Visible, unapplied, unarchived jobs are sampled equally from existing DeepSeek
possible/weak tiers where available, with remaining slots drawn from other
eligible jobs. Existing grade tiers guide sampling only; they are not truth labels.
Preparation-only runs do not consume jobs. The sample is not a prevalence estimate
of all collected jobs, and distinct source IDs can refer to similar postings.

Each job uses two calls:

1. Extract and freeze five core tasks plus explicit eligibility conditions from
   the posting **without candidate data**. Mark only 1–2 central tasks essential.
2. Assess those fixed tasks against frozen candidate evidence. Relevant hands-on
   projects/prototypes count fully; concrete transferable exposure earns 0.75;
   unsupported work earns 0. Exact tools, years and preferred qualifications are
   flexible. Source IDs are validated, and original evidence text is attached by
   code. The model does not generate quotations or an overall score.

Python computes coverage. At >=80%, with no unsupported essential task, a job is
`priority`. Unconfirmed degree/licence/graduation conditions or explicitly unmet
restrictions instead make it `eligibility_review`. Unknown geography, work rights
and travel remain visible flags and do not automatically disqualify skills fit.
Other jobs are `low_priority`. These are pilot decisions, not production tiers.
Absence placeholders such as "not specified" and "no license required" are
removed from eligibility; their removal is logged. A condition category absent
from the posting is not accepted as a new restriction. The current profile does
not verify current residence, work rights or travel preferences, so these are
always unconfirmed even if a model tries to infer them from past employment.

Reports are saved under `generated_experiments/ling_pilot/<timestamp>/`:

- `report.md`: ranked results, review flags, cost and grade-integrity check.
- `shortlist.csv`: all results, with priorities first and failures visible.
- `jobs/<index>/review.md`: fixed tasks, reasons and original evidence passages.
- `manifest.json`, frozen inputs, raw requests/responses, results and metrics.

Three jobs run concurrently, sequential extraction/assessment within each job.
There is at most one bounded retry per stage for malformed/incomplete output;
all original responses are retained. No JSON text or evidence repair is performed.
Unrecovered failures stay visible. Cost includes both stages and
failed requests with returned usage. No local inference or GPU cooldown is used.
The shared grading lock protects a read-only before/after grade-row integrity
check. Selected posting and inventory snapshots are retained for review.

Both task extraction and assessment use Ling. Valid IDs do not prove that the
cited text supports a label; check task quality, important omissions, eligibility
classification and generous/conservative inferences. Coverage is an experimental
measure, not hiring probability. This pilot does not establish held-out accuracy
or automatically switch the production model. Inspect the shortlist before
considering adoption.

Focused offline checks:

```sh
.venv/bin/python -m unittest discover -s tests -p test_ling_pilot.py
```

## GPT-OSS comparison on the same pilot jobs

```sh
.venv/bin/python -m experiments.ling_pilot.compare_gpt_oss
.venv/bin/python -u -m experiments.ling_pilot.compare_gpt_oss --execute
```

This separate experiment reuses the completed pilot
`20261201T020758494893Z`, its saved cleaned checklists and candidate snapshots.
It runs only assessment with `openrouter/openai/gpt-oss-120b`, Near AI, low
reasoning, temperature zero and native JSON schema. There are 20 requests, three
concurrent, with no automatic retries, repairs, extraction or GPU inference.

Artifacts are saved under `generated_experiments/gpt_oss_pilot/<timestamp>/`.
`comparison.md` shows Ling/GPT-OSS coverage and decisions; per-job evidence,
raw requests/responses, actual cost and provider settings remain available.
Current eligibility policy is applied consistently; the original Ling prompts
included some placeholders that were subsequently removed, so the normalized
eligibility lists differ from those old raw prompts. The five core tasks and
candidate evidence are unchanged. No production grade or default changes occur.

The comparison tests assessment on Ling-extracted tasks, not the full GPT-OSS
extraction-plus-assessment pipeline. Independent checklist errors can remain.
Cost comparisons must separate assessment-only charges from the full Ling pilot,
which also paid for extraction and four failed extraction responses.

## Full GPT-OSS workflow on fresh jobs

```sh
.venv/bin/python -m experiments.ling_pilot.gpt_oss_end_to_end
.venv/bin/python -u -m experiments.ling_pilot.gpt_oss_end_to_end --execute --limit 20
```

The first command prepares only. The second selects 20 previously unused job IDs
using the same reproducible balanced sampling policy and runs GPT-OSS 120B for
**both** candidate-independent task extraction and candidate assessment. Near AI,
low reasoning, temperature zero and native JSON schema are used for both calls.
No Ling calls/checklists are used. There are no retries, repairs, production grade
writes, default changes or GPU work. All failed responses remain visible.

Artifacts are saved in `generated_experiments/gpt_oss_full_pilot/<timestamp>/`,
including `report.md`, `shortlist.csv`, per-job reviews, raw requests/responses,
usage, frozen input hashes and before/after grade integrity. Inspect every
priority/eligibility-review case and several rejected technical jobs for omitted
core skills, invented experience, overly strict preferences and missed prospects.
This small balanced development sample does not measure population accuracy.

## Solar on the frozen full GPT-OSS sample

```sh
.venv/bin/python -u -m experiments.ling_pilot.solar --execute
```

Reuses `gpt_oss_full_pilot/20261201T032508775648Z` postings and candidate inputs.
Solar performs both stages with one portable-capability prompt correction, pinned
Upstage routing, native JSON schema, temperature zero, disabled reasoning, three
concurrent jobs and no retries. Live endpoint/control/price checks precede paid
calls. Production scoring/defaults are untouched; the existing read-only grade
integrity check runs under the shared lock. Source artifact hashes verify preservation.
New artifacts are under `generated_experiments/solar_pilot/<timestamp>/`.
`comparison.md` compares configurations (model plus prompt), with saved DeepSeek
v4 results labeled as a different rubric; `stage_costs.json` separates actual
extraction and assessment charges. Manual findings live in `review_notes.json`.
Focused adapter check: `python -m unittest discover -s tests -p test_solar_pilot.py`.

Targeted assessment follow-up on the first Solar run's **identical frozen tasks**:

```sh
.venv/bin/python -u -m experiments.ling_pilot.solar_assessment --execute
```

This makes 20 assessment calls and zero extraction calls. The single clarification
matches portable functions before specific gaps, credits concrete adjacent work,
and reserves demonstrated for support of the core function. Original Solar and
GPT-OSS artifacts remain untouched. Compare new assessment-only charges with the
previous assessment stage, not with a new full-pipeline bill. No automatic
expansion or production switch follows the result.
