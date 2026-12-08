# Fixed-checklist Qwen 14B pilot

Reuse the ten frozen jobs from the isolated comparison. `checklists.json` fixes
five core responsibilities per job before inference; neither model chooses its
own requirements or overall score. Both Qwen 14B and a fresh DeepSeek baseline
assess the same tasks against the same frozen candidate evidence.

Each task is demonstrated (1 point), specifically transferable (0.75), or not
evidenced (0). Relevant hands-on projects count; broad summaries cannot be cited.
Quotes must be exact 20–200-character source passages. Coverage is computed in
Python. Prioritize at >=80%, unless an essential task is unevidenced or a known
explicit eligibility requirement needs confirmation. These weights and gates are
experimental, not fitted or validated. A supported quotation does not itself
prove that the claimed inference follows; inspect task-level assessments.

```sh
# Prepare only; no inference.
.venv/bin/python -m experiments.fit_checklist.run

# Prepare and execute a fresh run.
.venv/bin/python -u -m experiments.fit_checklist.run --execute
```

Outputs stay in `generated_experiments/fit_checklist/<timestamp>/`: frozen
checklists/prompts, source evidence, model digest/settings, raw responses,
validated assessments, coverage/priority decisions, GPU measurements, metrics,
and comparison. No retries or repairs. Invalid responses remain failures.

Remote calls finish first (three concurrent requests). Local calls are
sequential: thinking on, temperature zero, 16K context, 8,192 output-token ceiling,
and unloading per request. Retain the existing shared lock, five-minute work
window and ten-minute cooldown. The final cooldown stays reserved after exit.

No persistent grader is called. Production grade rows are read-only and hashed
before/after; only the shared grading coordination/cooldown state is updated.
No production thresholds, defaults, score rows or GPU limits are changed.

After a completed run, inspect a separately labelled source-ID diagnostic:

```sh
.venv/bin/python -m experiments.fit_checklist.audit_sources generated_experiments/fit_checklist/<timestamp>
```

This preserves all strict quotation failures and unchanged raw model labels and
reasons. It validates source IDs and attaches the original source text in code,
recording quotation problems as warnings. It does not establish semantic support
or count as a new inference test of a simpler source-ID-only prompt.

## Compare Ling using the saved baselines

```sh
.venv/bin/python -m experiments.fit_checklist.compare_remote
.venv/bin/python -u -m experiments.fit_checklist.compare_remote --execute
```

The first command prepares only; the second prepares and executes a fresh run.
Both reuse the frozen checklist run `20261201T014056687075Z`. Ling receives the
exact same prompts and JSON-object settings as DeepSeek, retaining quote requests
for comparability. Source-ID decisions and exact-quotation validity are reported
separately. Qwen/DeepSeek source-ID diagnostics are reused without new baseline
requests. Local Qwen used schema constraints; that transport difference remains.

Ling is `openrouter/inclusionai/ling-3.0-flash`, restricted to Ant Digital to
measure the advertised discounted endpoint. Three requests run concurrently;
there are no retries. Artifacts go to `generated_experiments/fit_checklist_ling/`.
Raw responses retain actual provider, usage, billed cost and timings. The report
compares task labels, coverage, priority decisions and exact-quote validity.
Costs reflect actual generated token counts and serving providers, rather than a
controlled equal-token unit-price comparison. The shared lock protects the grade
integrity audit, but this remote-only extension does not use the GPU or update
the local cooldown. All production grade rows must remain unchanged.

The tested working Ling configuration explicitly disables reasoning and enforces
the response with native JSON schema:

```sh
.venv/bin/python -u -m experiments.fit_checklist.compare_remote --execute --reasoning-off --structured
```

The initial default-reasoning JSON-object run and the reasoning-off JSON-object
run are separate preserved trials; neither was reliable enough operationally.
The final configuration is a deployment-profile test, since prior DeepSeek
reasoning and response-format settings differ. Do not silently change defaults or
pool successful cases across configurations. Exact-quote fidelity still requires
separate review; attach original source text by ID rather than relying on model
quotations. Billed cost includes caching, reasoning lengths and endpoint pricing.

Compare priority agreement, per-task statuses, unsupported quotations/inferences,
coverage differences, validation success and duration. DeepSeek is a comparator,
not ground truth. Checklists were authored non-blind after earlier experiments;
this is a development sample, not held-out validation. There are no prior strong
fits in the sample. Do not deploy based on agreement alone.
