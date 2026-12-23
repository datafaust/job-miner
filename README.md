<p align="center">
  <img src="assets/icon.png" alt="Job Miner icon" width="160">
</p>

# Job Miner

Search job boards, browse saved postings locally, and use local Ollama models to summarize jobs, grade fit, and tailor resumes. Jobs and results are saved in SQLite.

## Setup

Run from the repository root with Python 3.10 and Chrome installed (Idealist searches use Selenium):

```sh
python3.10 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` to set default keywords and location (`nyc` or `remote`). Adzuna credentials and Google Drive settings are optional.

For AI features, install [Ollama](https://ollama.com/), start it with `ollama serve` (or the desktop app), and pull a model:

```sh
ollama pull openhermes
```

## Gmail outcome capture

Capture application replies into SQLite with a read-only Gmail importer and nightly
systemd timer. Linked rejection events highlight saved-job rows red and appear in
the Application status → Rejected filter. No AI required. See [Gmail setup and usage](docs/gmail-import.md).

## Run

Activate the environment with `source .venv/bin/activate` and run commands from the repository root.

Start the web app, then open <http://127.0.0.1:5055> to search, browse jobs, and generate resumes:

```sh
python -m job_miner.web.app
```

On a job detail page, **Prepare application** can open a visible Greenhouse form,
fill approved profile details, and attach a selected resume and optional cover
letter for your review and manual submission. Install Chromium with
`.venv/bin/python -m playwright install chromium` first. The browser opens on the
computer running Job Miner and requires desktop access.
See [application preparation](docs/application-preparation.md) for setup, saved
answers, session controls, and limitations.

**Documents · download or upload edited finals** on each posting lets you download
cleanly named files or import a reviewed DOCX/PDF edited in Word or OneDrive.
Downloads and attachments use `fausto-lopez-resume` and `fausto-lopez-cover-letter`
(override `APPLICATION_FILENAME_PREFIX` in `.env`). OneDrive and browser preparation
share local packages under `generated_application_packages/Company - Title - Job/version/`;
previous versions and generated originals are preserved. See
[document versions](docs/application-preparation.md#document-names-and-edited-finals).

Search from the terminal without AI (no Ollama required):

```sh
python -m job_miner.cli.search --keywords "data analyst" --location nyc --no-summary
```

Search only Idealist for Contract/Freelance roles using its native job-type filter:

```sh
python -m job_miner.cli.search --keywords "data analyst" --location remote --no-summary --idealist-only --idealist-job-type contract --idealist-sort newest
```

The nightly batch keeps unrestricted searches and adds dedicated Idealist contract
passes for every configured role, location and sort order. See
[scheduled collection](docs/scheduled-search.md). The default employment type is
`all`; the filter does not change role-relevance checks or deduplication.

SmartRecruiters is the ninth source and runs in normal searches and nightly collection.
Public boards for Western Digital and Arista Networks are configured in
[`config/smartrecruiters_boards.json`](config/smartrecruiters_boards.json).
No API key is needed. See [SmartRecruiters configuration and validation](docs/smartrecruiters.md).

We Work Remotely RSS is included in remote searches and nightly collection.
For WWR-only collection without browsers or AI, run
`python -m job_miner.cli.collect_wwr`. See [WWR setup and validation](docs/wwr.md),
including commands that use a temporary database.

For an interactive search with AI summaries, run `python -m job_miner.cli.search`. Use `--model MODEL` to choose another installed Ollama model.

List configured job categories from `config/related_keys.json`, or include all unique primary and related job titles:

```sh
python -m job_miner.cli.list_jobs
python -m job_miner.cli.list_jobs --all-titles
```

Check whether saved jobs are still posted (no AI or paid APIs):

```sh
python -m job_miner.cli.check_jobs
```

Checks reuse one feed per Greenhouse, Lever, Ashby, or SmartRecruiters board, then check individual
pages for other sources. Use `--boards-only` to skip individual pages. Checks less
than 24 hours old are skipped; `--force` bypasses that cache. Run this command daily
with your scheduler to maintain availability even when you aren't searching.
Regular searches also update saved jobs using the board feeds they already fetch.
The app shows availability and offers an availability filter, including Hide closed.
After each audit, confirmed closed jobs are archived automatically, preserving
favorites, applied jobs, and explicitly restored jobs. Use **Clean up closed jobs**
for immediate cleanup, and **Show archived** to review or restore postings. Saved
files and search history are retained.
A missing job is marked Possibly closed until another successful observation at
least six hours later. Failed or ambiguous checks show Unknown; a reachable page
alone does not establish that a job is open. Last checked and last seen open appear
on each job's detail page. These observations cannot establish an exact closure date.

Grade saved jobs:

```sh
python -m job_miner.cli.grade --all --model openhermes
```

To create a standing résumé or tailor one from your own directions, click **Resume from prompt**
on the saved-jobs page. Enter a title and prompt, then save and continue to choose a model.
The record appears under **Manual** and uses the same selection review and DOCX rendering flow.
Bullet mode defaults to **none**, preserving original accomplishment wording. Brief directions
control audience and emphasis; candidate facts still come only from the accomplishment inventory.

Generate a resume selection using the Job ID from a saved posting's detail page, review the output, then render it:

```sh
python -m job_miner.cli.resume --job-id <JOB_ID> --model openhermes --rewrite-mode none
python -m job_miner.cli.render --selection <SELECTION_JSON> --template templates/resume-template.docx --output generated_resumes/resume.docx
```

See [the reference](docs/REFERENCE.md) for configuration, exports, storage, troubleshooting, and workflow details.

## Code layout

`job_miner/` contains command entry points (`cli/`), search and resume workflows
(`search/`, `resumes/`), the Flask app (`web/`), and background workers (`workers/`).
`job_tools/` holds the existing board integrations, storage, and validation helpers;
`examples/` holds standalone examples. Shared repository paths live in
`job_miner/paths.py`. Templates, static assets, configuration, and generated data
remain in the repository root.

The former root Python scripts have moved. Use the `python -m` commands above
from the repository root; update any saved shell commands or scheduled jobs.

Run the automated tests without live job-board or Ollama calls:

```sh
python -m unittest discover -s tests
```

### OpenRouter resume models

To use hosted models for resume generation, add your key to the project-root `.env`:

```dotenv
OPENROUTER_API_KEY=your-key-here
```

Restart the web server after changing configuration. An exported environment variable takes precedence over `.env`. The key stays on the server; `.env` is ignored by Git.

On a saved job, choose **OpenRouter…** in the resume model dropdown, search the model catalog, and choose a model. The picker shows published token prices and context lengths. OpenRouter generation works even when Ollama is stopped. The confirmation page identifies the model before starting a paid request. The job posting and accomplishment inventory are sent through OpenRouter to the selected model provider. The existing validation, one repair attempt (which may incur another charge), review, and DOCX rendering steps still apply.

The CLI also accepts `--model openrouter/<vendor>/<model>`. Local model names and defaults continue to work. If a remote run fails, check your key, credits, model availability, and connection before retrying. Selecting a model from the catalog does not guarantee your account can use it.

### Cover letters from a rendered resume

After generating a tailored resume on a saved posting, use **Create cover letter** on
that posting. The latest successfully rendered resume for that same job supplies the
saved selection, inventory and full posting snapshot. Confirm the source version and
model, then wait for background generation. On the review page, inspect the draft,
paragraph-level original evidence, selected overrides and review notes. Check the
review confirmation and download an editable DOCX. Downloads render the saved draft
locally and make no model calls. Previous letter requests remain available from the
posting, including failures; regenerating creates a separate version.

Models use the existing Ollama/OpenRouter provider setup. Selection precedence is:
explicit UI selection, `COVER_LETTER_MODEL` in the environment or `.env`, source resume
model, `DEFAULT_MODEL`, then the existing `openhermes` application fallback. A selected
model must be available; provider errors never silently switch models. OpenRouter
requires `OPENROUTER_API_KEY`. Remote confirmation explains transmission and possible
charges. Only selected evidence/context, summary/provenance, skills, credentials and
the saved posting are sent. Candidate name/contact metadata is withheld and added
locally with the generation date, salutation and signature.

`COVER_LETTER_PROMPT.md` controls writing and the paragraph JSON contract;
`templates/cover-letter-base.md` is a style reference, never evidence. Each request
snapshots both files and its model input under `generated_cover_letter_requests/`.
The worker enforces exact JSON fields, 3–5 nonempty paragraphs, 200–400 body words,
selected accomplishment IDs, placeholder/header restrictions and common unsupported
current-employment wording. It permits one repair after an invalid output. See
[cover letter implementation notes](docs/cover-letters.md) for validation limits and
compatibility details. Install updated dependencies with `pip install -r requirements.txt`.
