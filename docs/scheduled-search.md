# Scheduled job collection

Run `.venv/bin/python -m job_miner.cli.search_batch` from the repository root.
Use `--dry-run` to print commands without searching. The script reads the top-level
titles in `config/related_keys.json` each time it starts. Each title is searched
for `remote` and `nyc`, with Idealist sorted by both relevance and newest.
These four unrestricted searches per title still visit all enabled sources,
including SmartRecruiters boards in `config/smartrecruiters_boards.json`.
SmartRecruiters uses the same no-summary collection, relevance, history, request
pacing, and failure handling; no scheduler change is required. See
[SmartRecruiters configuration and validation](smartrecruiters.md).
The batch then adds four **Idealist-only Contract/Freelance** searches per title,
using the same two locations and sort orders. These additional passes do not
repeat other job boards. There are eight searches per title: 112 with the current
14 configured role profiles. Batches take longer because of the additional browser
searches; existing locks, timeouts and failure handling apply to both kinds of pass.

The contract passes set Idealist's native `jobType=CONTRACT` filter, verified against
the website's Contract/Freelance checkbox. `related_keys.json` continues to define
roles and relevance signals, not employment types. Existing history deduplicates
postings across unrestricted/contract searches, locations, sort orders and later
batches. The filter does not bypass role-relevance checks. Idealist still reads only
the loaded first results page; these focused passes improve contract discovery but
do not guarantee complete coverage.

To run a focused search manually:

```sh
.venv/bin/python -m job_miner.cli.search --keywords "data analyst" --location remote --no-summary --idealist-only --idealist-job-type contract --idealist-sort newest
```

`--idealist-job-type` accepts `all` (the unrestricted default) or `contract`.
Without `--idealist-only`, it affects Idealist while other boards retain their
normal searches. The browser's **New job search** continues to use unrestricted
searches; employment-type selection is currently available through the CLI and
automatically in the nightly batch. Saved-job employment-type filtering is outside
this change; there is no database migration.

Scheduled collection uses `--no-summary`. Each search has a 900-second timeout,
configurable with `--timeout`. Failures are logged and the batch continues; its
exit status is nonzero if any searches failed. Previously processed postings are
handled by the existing search history.

`generated_search_requests/batch.lock` prevents overlapping batches, and the web
worker's `search.lock` serializes individual searches with web requests.
Logs are saved in `generated_search_requests/batch_logs/`. Remove old logs
periodically if disk usage grows.

Each batch records its start/end timestamps, status, saved-job counts, newly added
job IDs count, attempted/failed searches, and log path in the `search_runs` table
of `job_history.sqlite3`. The landing page shows the latest finished batch and
whether another is running. Counts include jobs saved by web searches during the
batch window. Interrupted batches are marked when the next batch starts; their
added-job count is unavailable. Existing logs are not backfilled into the table.

The installed user crontab runs once daily at 22:00 (10 p.m.), in the host's
America/New_York timezone (including daylight saving changes):

```cron
0 22 * * * cd /home/fausto/apps/job-miner && /home/fausto/apps/job-miner/.venv/bin/python -u -m job_miner.cli.search_batch >> /home/fausto/apps/job-miner/generated_search_requests/batch-cron.log 2>&1
```

No crontab change or web service restart is required for the additional contract
passes: each new batch loads the updated code. Cron must be running and the host
awake at that time. Inspect the schedule with
`crontab -l`; edit it with `crontab -e`. The CLI loads the repository's `.env`.

## Nightly availability audit

The installed user crontab also checks saved postings daily at 23:00 (11 p.m.)
in America/New_York, including daylight saving changes:

```cron
0 23 * * * cd /home/fausto/apps/job-miner && /usr/bin/flock -n /home/fausto/apps/job-miner/generated_search_requests/availability.lock /home/fausto/apps/job-miner/.venv/bin/python -u -m job_miner.cli.check_jobs --force >> /home/fausto/apps/job-miner/generated_search_requests/availability-cron.log 2>&1
```

`--force` ensures the evening audit runs even if earlier searches checked
those boards within the normal 24-hour cache window. `flock` prevents overlapping
scheduled audits. Results and request output append to
`generated_search_requests/availability-cron.log`. Missing postings still require
successful observations at least six hours apart before being marked closed.
After the audit, confirmed Closed jobs are automatically archived, except
favorites, applied jobs, and jobs explicitly restored from the archive. The CLI
prints availability counts and the number archived. Review or restore these jobs
through **Show archived** in the frontend; **Clean up closed jobs** runs the same
cleanup immediately using the stored availability status. Files and processed
history are retained. A restored job becomes eligible for cleanup again only
after a source check observes it open and it subsequently closes.

## Paced fit grading

Automatic fit grading runs every ten minutes from midnight through 06:50 in the
host's America/New_York timezone. Each invocation attempts up to ten eligible,
never-graded jobs using the same DeepSeek model and rubric as manual grading:

```cron
*/10 0-6 * * * cd /home/fausto/apps/job-miner && /home/fausto/apps/job-miner/.venv/bin/python -u -m job_miner.cli.grade_batch --ungraded-only >> /home/fausto/apps/job-miner/generated_search_requests/grading-cron.log 2>&1
```

`--ungraded-only` excludes every existing grade, even when its posting, inventory,
model, or rubric has changed. It cannot be combined with `--force`. Jobs still in
the failure retry window wait until that expires. Repeated bounded runs work
through the remaining queue; a busy grading lock skips that invocation. Running
requests may finish after the overnight window. Cron must be running and the
host awake. Inspect the remaining overnight queue without inference using:

```sh
.venv/bin/python -m job_miner.cli.grade_batch --ungraded-only --dry-run
```

Remove `--dry-run` only when grading is intended. `--model` still selects another
Ollama or OpenRouter model. The default is
`openrouter/deepseek/deepseek-v4.1-flash-1017` with `fit-grader-v5`, reusing the
completed human-labeled evaluation's production transport (temperature 0,
JSON object response, 8192 output tokens) and existing 50/75 tier thresholds.

The worker takes `generated_search_requests/grading.lock` internally; do not wrap
it in another flock on that path. `config/workflow_limits.json` controls
`fit_grading_batch_size`, retaining the existing default of 10. `--limit N`
overrides it for one run. OpenRouter batches process up to that limit without a
five-minute time window, fixed delay between requests, or post-batch cooldown.
They ignore existing local GPU cooldown reservations and never modify them.
`--monitor-gpu` has no effect on OpenRouter batches.

Local Ollama batches retain the 300-second window, 600-second GPU cooldown, and
crash reservation of the 1,200-second request timeout plus cooldown. Both kinds
retain the per-job 24-hour failure retry guard for invalid grades and other job
failures; this prevents repeated spending on broken inputs rather than pacing
successful requests.

OpenRouter does not impose a fixed platform request cap on paid models; upstream
providers and free models can still impose limits. See the official
[limits](https://openrouter.ai/docs/api_reference/limits) and
[error handling](https://openrouter.ai/docs/api_reference/errors-and-debugging)
documentation. When OpenRouter responds with 429, 503, or 402 and `Retry-After`,
the worker persists that provider-directed deadline per model, stops the batch,
and honors it on subsequent attempts (including manual single-job requests).
Authentication/credit/rate/availability errors stop the batch instead of issuing
more requests for other jobs. No automatic inference retry or invented fixed
backoff is added; these provider failures do not receive the per-job 24-hour guard.
The shared lock still prevents overlapping workers and duplicate spending.

Automatic batches and `grade --all` exclude hidden, archived, already-applied,
and confirmed closed jobs. Unknown and unchecked availability remain eligible.

Automatic batches also apply the saved-job list's conservative New York location
filter. A recognized incompatible remote/hybrid location is excluded with reason
`incompatible_location`, including the expanded Kuala Lumpur administrative
address. Unknown, US-wide, worldwide and mixed locations remain eligible. The
filter uses location metadata, not country mentions in the description; saved
grades and manual single-job overrides are retained.

Never-graded jobs precede reassessments. Within each group, possibly closed jobs
come after other availability states and are flagged for verification first;
then posting ages 0–14, 15–30, 31–60, and over 60 days receive highest, high,
normal, and low priority. Unknown dates receive normal priority. There is no age
cutoff. Saved time and job ID break ties deterministically.

Posting, inventory, and rubric fingerprints still trigger reassessment; changing
only the model does not queue historical grades. Explicit `--force` permits
bounded regrading while retaining lifecycle exclusions and retry cooldowns.
Single-job CLI and browser requests retain manual overrides. Invalid or failed
grades never overwrite a saved grade or hide a job; failures remain in manual
request status and the retry queue, and invalid posting inputs are reported for
manual review.

`--dry-run` opens SQLite read-only before creating any lock or state tables,
loads local posting files, and reports eligible/excluded counts by reason and
priority, reassessments, verification recommendations, and the next batch bound.
It performs no grading or network requests. For local models, Ollama must be
running when executing grades; requests retain `keep_alive: 0` to unload afterward.

The worker does not change GPU power or temperature limits and requires no sudo
permission.

Manual `job_miner.cli.grade --job` bypasses lifecycle eligibility and local GPU
pacing. `--all` uses the same bounded batch policy as `grade_batch`. Browser
single-job requests bypass lifecycle gating, share the batch lock, and apply only
the selected model's pacing policy.

### Optional GPU monitoring

For local models, `--monitor-gpu` enables a background thread using the
read-only NVIDIA NVML API (`nvidia-ml-py`, included in `requirements.txt`). Remove
that flag from the cron command to disable monitoring; no service or `.env`
change is required. Power and temperature settings are never modified.

A monitor starts only when the batch finds a job needing inference. It records a
five-second baseline before starting the grading time budget, samples GPU 0 about
once per second, and continues through the full ten-minute cooldown. The process
holds `grading.lock` throughout, so cron polls during that period exit immediately.
Without the flag, the worker exits after grading and SQLite still enforces the
same cooldown. Manual `job_miner.cli.grade` commands do not enable monitoring.

Each monitored batch creates a UTC timestamp/unique-ID directory under
`generated_search_requests/grading_logs/`, containing:

- `gpu.csv`: UTC timestamps, monotonic elapsed seconds, batch/job IDs, phase,
  power draw/limit, core temperature, utilization, VRAM used/total, fan percentage,
  SM/memory clocks, thermal/power throttling flags, and sensor errors.
- `events.jsonl`: batch policy and GPU identity/driver, job start/end and status,
  errors, Ollama load/prompt/generation durations (nanoseconds), token counts and
  generation tokens/second, and cooldown boundaries. Prompts, generated grades,
  and thinking text are not logged.
- `summary.json`: overall, grading-only, cooldown, and per-job statistics, estimated
  GPU watt-hours and measurement coverage, thermal throttling time, job durations,
  and temperatures near 1, 5, and 10 minutes of cooldown.

Raw CSV/events older than 30 days are removed when a new monitored batch starts;
summaries are retained. Logs flush after each record so interrupted runs preserve
samples/events; a forcibly killed process may leave no summary. Graceful Python
exceptions produce an incomplete summary and preserve the cooldown deadline.

Unavailable sensors are null/blank with errors rather than zero. Missing NVML or
log I/O errors are reported without preventing grading. Measurements describe the
whole GPU, including other applications, and one-second sampling misses brief
spikes. Watt-hours use trapezoidal integration over observed intervals up to five
seconds; missing samples and interval boundaries limit per-job estimates. Energy
per successful grade includes energy spent on failed attempts in the same batch.

## We Work Remotely

Unrestricted remote passes also collect the general WWR RSS feed. They reuse a
six-hour file cache and the existing role checks/history, prioritizing explicit
contract, freelance, consulting, fractional and part-time type/title labels. WWR
uses no browser or individual-page requests. Idealist-only passes remain scoped to
Idealist. See [WWR usage, validation and limitations](wwr.md).
