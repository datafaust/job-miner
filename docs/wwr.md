# We Work Remotely RSS integration

WWR is enabled for unrestricted `remote` searches, including the existing nightly
batch. Idealist-only contract passes and NYC searches keep their existing behavior.
The source uses the [official general feed](https://weworkremotely.com/remote-jobs.rss),
including categories outside programming. [Published feed usage conditions](https://weworkremotely.com/remote-job-rss-feed)
require attribution and links back to We Work Remotely; saved postings and rendered
posting text retain both.

## Running

From the repository root, collect only WWR without browsers or AI, using all
configured role profiles:

```sh
.venv/bin/python -m job_miner.cli.collect_wwr
```

For a bounded, isolated live collection (does not touch the operational database):

```sh
wwr_run=$(mktemp -d /tmp/job-miner-wwr-XXXXXX)
.venv/bin/python -m job_miner.cli.collect_wwr --db "$wwr_run/history.sqlite3" --output-dir "$wwr_run/jobs"
```

Limit collection to particular roles with repeatable `--keywords` options:

```sh
.venv/bin/python -m job_miner.cli.collect_wwr --keywords "software engineer" --keywords "data engineer" --keywords "ai engineer"
```

Existing entry points also include WWR:

```sh
.venv/bin/python -m job_miner.cli.search --keywords "software engineer" --location remote --no-summary
.venv/bin/python -m job_miner.cli.search_batch
```

Those two commands also visit the other enabled sources, including Idealist.
The source cap is `wwr_jobs_per_run` in `config/workflow_limits.json`.

## Implementation and files

- `job_tools/wwr.py`: standard-library HTTP/XML parsing, a 25-second socket timeout,
  a 5 MB response limit, and a six-hour file cache shared by normal remote searches
  at `generated_search_requests/wwr.rss`. Standalone collection caches in its output
  directory. Invalid HTTP/XML propagates to the existing workflow failure handler;
  failed fetches leave the previous cache intact but do not serve stale listings.
- `job_miner/search/workflow.py`: adds WWR to remote searches using the existing
  save/report/optional-summary path. Adds no AI assessment functionality.
- `job_tools/job_history.py`: source attribution. Existing canonical URL keys
  already remove tracking parameters and trailing slashes; no key/schema change.
- `job_tools/prospects.py`: reuses the Remotive-shaped fact extractor for WWR JSON.
- `job_tools/resume_inputs.py`: loads saved WWR JSON through the existing posting
  interface, including source attribution, employment type, location and pay.
- `job_tools/workflow_config.py` and `config/workflow_limits.json`: source cap.
- `job_tools/availability.py`: prevents individual-page requests for WWR. An audit
  reports availability as unknown; absence from the rolling feed cannot prove closure.
- `job_miner/cli/collect_wwr.py`: standalone collection and count/metadata report,
  with explicit database/output paths for isolated validation.
- `tests/fixtures/wwr.rss`, `tests/test_wwr.py`, `tests/test_job_workflow.py`: fixture
  parsing, metadata gaps, IDs, duplicate ingestion, explicit engagement ranking,
  relevance compatibility, bounded requests, cache behavior, HTTP/XML failures,
  attribution, posting consumers, workflow isolation and failure recovery.
- `README.md`, `docs/scheduled-search.md`, and this file: usage and validation.

Normalized JSON contains the RSS GUID (or canonical URL fallback), company/title,
HTML description, ISO publication date, categories, stated region (or state/country),
explicit employment type, conservatively extracted compensation, and original WWR
posting URL. `_rss_item` retains all original item values, including media,
expiration, skills and empty fields, as reserialized XML. HTML conversion, salary
extraction, configured relevance profiles, candidate deduplication, JSON snapshots,
processed history, prospective facts, frontend source labels, and existing reporting
are reused. Canonical posting URLs are the history keys even for opaque GUIDs.

Relevant items with explicit contract, freelance, consulting, fractional or part-time
labels in their type/title rank first before the source cap. Description mentions
of contractors do not classify an engagement. Missing facts stay unknown; there is
no inference of weekly hours, geographic eligibility, pay or employment type.

## Live validation — November 30, 2026

One bounded feed fetch was ingested into a fresh temporary SQLite database:

| Measure | Count |
| --- | ---: |
| RSS postings retrieved | 100 |
| Successfully normalized | 100 |
| Matches across all 14 existing role profiles, saved | 40 |
| Technical matches across software engineer, data engineer and AI engineer profiles | 29 |
| Explicit Contract/Freelance types in the feed | 1 |
| Relevant preferred engagements | 0 |
| Additional jobs on repeat ingestion | 0 |
| Missing/unextractable compensation | 58 |
| Missing company, date, category, region or employment type | 0 each |

The technical subset was evaluated against the same captured live feed and a
separate temporary database. The sole contract posting was **Senior Production
Designer – Advertising**, and did not pass the configured role checks. Repeating
standalone collection reused its cache and left the database at 40 processed jobs.

Five representative technical matches (all explicitly Full-Time):

| Company | Original WWR posting |
| --- | --- |
| BeyondTrust | [Staff Software Development Engineer – Windows Endpoint](https://weworkremotely.com/remote-jobs/beyondtrust-staff-software-development-engineer-windows-endpoint) |
| BeyondTrust | [Staff Software Development Engineer](https://weworkremotely.com/remote-jobs/beyondtrust-staff-software-development-engineer) |
| Maven Clinic | [Staff Software Engineer, AI/ML](https://weworkremotely.com/remote-jobs/maven-clinic-staff-software-engineer-ai-ml) |
| Fivetran | [Staff Software Engineer](https://weworkremotely.com/remote-jobs/fivetran-staff-software-engineer) |
| Vercel | [Security Software Engineer, Detection & Response](https://weworkremotely.com/remote-jobs/vercel-security-software-engineer-detection-response) |

The feed has no dedicated compensation or weekly-hours fields, nor a numeric
posting-ID field. Company names come from its `Company: Title` convention; GUIDs
currently contain posting URLs. Location labels are preserved verbatim and do not
establish eligibility. Salary extraction uses the existing conservative parser;
missing salary does not establish that a position is unpaid.

The full existing suite, including WWR coverage, passed: **252 tests**. It ran in
an isolated copy of the working tree using the existing virtualenv interpreter,
so development and testing did not write the operational database. Suite command:

```sh
.venv/bin/python -m unittest discover -s tests
```

## Limits and scope

This is a rolling feed of 100 recent postings in the observed response; there is no
pagination or historical completeness guarantee. Existing role filters can admit
broad related roles, so 40 configured-role matches should not be read as 40 verified
technical contracts. No new geographic or contract-only filtering was introduced;
full-time matches remain discoverable. Cache requests have no retry/backoff or
persistent failure gate, and refresh after six hours. Individual WWR pages are
never fetched by this integration or the availability audit.

The only additions beyond the source adapter and wiring are its small file cache
and standalone validation/collection command. No dependencies, tables, migrations,
generic RSS framework, Procurement Guru changes, or unrelated refactoring were
introduced. Pre-existing uncommitted work was preserved; no commit was made.
