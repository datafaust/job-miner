# Qwen 14B opportunity-triage pilot

Use the same ten frozen jobs as the latest isolated comparison: five previous
possible fits and five weak fits. Make one fresh DeepSeek request and one local
Qwen 14B request per job, using the same revised rubric. No retries or repairs.

The rubric credits relevant prototypes, projects, comparable tools and
transferable exposure. It relaxes wishlist years and preferred qualifications,
but preserves explicit eligibility and central professional-function gaps.
Score 80+ means prioritize applying; 50–79 is a credible stretch; below 50 is
low priority. These decisions are separate from production fit tiers.

Prepare inputs only:

```sh
.venv/bin/python -m experiments.fit_triage.run
```

Prepare and execute a fresh experiment:

```sh
.venv/bin/python -u -m experiments.fit_triage.run --execute
```

Artifacts go to `generated_experiments/fit_triage/<timestamp>/`: frozen inputs,
raw responses, assessments, GPU logs, metrics and `comparison.md`. The report
compares old and new scores, priority decisions, false promotions/misses relative
to DeepSeek, and validation failures. DeepSeek is a comparator, not ground truth.
Review evidence support and shortlist usefulness before adopting anything.

Production grades are read through SQLite read-only mode and verified unchanged
using before/after row hashes. The persistent grader is never called. Only shared
grading coordination/cooldown state is updated. Model defaults remain unchanged.
Structural/evidence-ID validation is retained. The named-tool heuristic is
omitted for both models because it can incorrectly reject comparable tools and
OR alternatives; semantic review remains necessary.

Remote calls finish first, with three concurrent requests. Local requests run
sequentially with thinking enabled, temperature 0, 16K context, 8,192 output-token
limit and unloading after each response. Retain the shared grading lock,
five-minute work windows, ten-minute cooldown and read-only GPU monitoring.
Recent Qwen 14B request time was 4.4 minutes for all ten jobs; this is an estimate,
not a guarantee. The final cooldown can remain reserved after results are ready.

This is a development pilot, not held-out validation or model fine-tuning. The
sample contains no previous strong fits. If promising, verify the policy on a
small untouched set before changing production grading or thresholds.
