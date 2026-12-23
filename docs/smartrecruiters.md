# SmartRecruiters

SmartRecruiters is the ninth job source, alongside Greenhouse, Lever, Ashby,
Adzuna, Remote OK, Remotive, We Work Remotely, and Idealist. Normal CLI/web
searches and unrestricted nightly batch passes collect it automatically.
Idealist-only passes retain their existing scope.

Add companies to [`config/smartrecruiters_boards.json`](../config/smartrecruiters_boards.json):

```json
{"company": "Arista Networks", "board": "AristaNetworks"}
```

`board` is the company identifier from `jobs.smartrecruiters.com/<company>/...`,
not a display name. Identifiers may contain letters, digits, `_`, and `-`.
The registry accepts whole-line `//` comments and a trailing list comma.
Duplicate identifiers are rejected without regard to case. Empty boards alone
are insufficient evidence that a company currently uses SmartRecruiters.

The adapter requests these public endpoints without credentials:

- `GET https://api.smartrecruiters.com/v1/companies/{company}/postings`
- `GET https://api.smartrecruiters.com/v1/companies/{company}/postings/{posting_id}`

Lists use `limit=100` and advance `offset` by the returned page length until
`totalFound` is reached. Invalid pages, failed pages, and pagination without
progress fail that board; collection continues with other boards and sources.
The shared HTTP helper supplies request pacing, retries, and `Retry-After`
handling. `JOB_BOARD_REQUEST_INTERVAL_SECONDS` defaults to 0.25 seconds.

Only public, active records qualify. NYC uses the existing location matcher;
remote requires `location.remote: true` and excludes `location.hybrid: true`.
Explicit non-US countries are excluded from both choices. Descriptions are
requested only for postings that pass the requested location check. All supplied
job-ad sections, including company description, qualifications and additional
information, are converted from HTML to text. Role relevance, title-first
ranking, processed-job filtering and selection across companies follow the
other board adapters. `smartrecruiters_jobs_per_run` in
[`config/workflow_limits.json`](../config/workflow_limits.json) caps saved jobs
and summaries independently; it defaults to 1000 like the other API boards.

Saved files are `jobs/JOB_smartrecruiters_<board>_<id>.json`. They retain the
full detail response with `_job_miner_company` and a stable canonical
`postingUrl` (`https://jobs.smartrecruiters.com/<board>/<id>`). The API's
`applyUrl` remains available. History keys are
`smartrecruiters:<lowercase-company>:<posting-id>`; title slugs, tracking parameters,
and application links identify the same job. Existing prospect and resume
loaders consume the saved data. Prospect facts include company, title, location,
released date, explicit remote/hybrid status, and an unambiguous salary range
when one appears in the description. Missing facts remain unknown.

Availability checks reuse the complete list, before location filtering. A
failed/incomplete list cannot mark missing jobs closed. The nightly audit fetches
lists without requesting descriptions and retains the existing closure
confirmation policy.

## Validation

Unauthenticated list and detail access was checked **2026-12-23**, before
implementation. Both seeded employers returned HTTP 200 for public US postings:

| Company identifier | Full board | US postings | Example US posting ID |
| --- | ---: | ---: | --- |
| `WesternDigital` | 355 | 91 | `744000168625309` |
| `AristaNetworks` | 190 | 76 | `744000168610169` |

Live adapter validation then traversed all pages on both boards and retrieved
full descriptions for 1 Western Digital and 5 Arista US remote postings. One
posting per employer was saved, extracted to prospect facts, reloaded for resume
input, and checked for deduplication in a temporary directory/database. The saved
postings were `744000148618930` (Western Digital) and `744000167027179` (Arista),
with 4,752 and 4,516 description characters respectively. Production history was
not changed. Board counts and postings can change or disappear.

Run focused offline tests:

```sh
.venv/bin/python -m unittest tests.test_smartrecruiters tests.test_job_workflow
```

Repeat live pagination and full-description checks with an isolated database:

```sh
.venv/bin/python - <<'PY'
import tempfile
from pathlib import Path
from unittest.mock import patch
from job_tools import job_history
from job_tools.smartrecruiters import fetch_smartrecruiters_jobs, load_smartrecruiters_boards, _description

with tempfile.TemporaryDirectory() as directory:
    with patch.object(job_history, "HISTORY_DB_PATH", Path(directory) / "history.sqlite3"):
        for entry in load_smartrecruiters_boards():
            jobs = fetch_smartrecruiters_jobs(entry["board"], location="remote")
            assert all(_description(job) for job in jobs)
            print(entry["company"], len(jobs), "public US remote postings with descriptions")
PY
```

The [Posting API overview](https://developers.smartrecruiters.com/docs/posting-api)
describes public posting access. This integration supplies no credentials and
uses only public responses; it does not request internal postings.
