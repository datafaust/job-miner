# Greenhouse application preparation

Open a saved job, click **Prepare application**, select a rendered resume and an
optional ready cover letter, and enter your contact details. The latest rendered
resume is selected first. Review the documents and destination, check the start
confirmation, and click **Open browser and prepare application**.

The worker opens a separate visible Chromium window on the computer running Job
Miner, fills supported fields, attaches the selected documents, and keeps the
browser open for review. Uploads and form autosave may send information to the
employer before final submission. Review every field and attachment, finish any
unanswered questions, and click Submit on the employer's page yourself. Then use
the existing application status control in Job Miner to mark the job applied.

## Install and desktop requirements

```sh
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m playwright install chromium
```

On a Linux desktop that lacks browser system libraries, use Playwright's documented
system-dependency installation (`python -m playwright install --with-deps chromium`).
The web process must inherit access to your desktop display (for example, `DISPLAY`
and its authentication on Linux). A server or SSH service without desktop access
cannot provide a visible browser. Accessing Job Miner remotely does not open a
browser on your laptop; a local companion or remote desktop would be needed.

### Troubleshooting a systemd service

An installed browser can still fail with `TargetClosedError` when the service has
no desktop environment. Check the running web process's display settings, rather
than only those in your terminal. From a terminal on the logged-in desktop, run:

```sh
printenv DISPLAY XAUTHORITY
systemctl cat job-miner.service
```

For a system service, run `sudo systemctl edit job-miner.service` and add a
drop-in using the values printed by your desktop terminal. For example:

```ini
[Service]
Environment=DISPLAY=:1
Environment=XAUTHORITY=/run/user/1000/gdm/Xauthority
```

Then run `sudo systemctl restart job-miner.service`. The service must run as the
same user who owns that desktop session and be able to read its authority file.
Display numbers and authority paths can change after logout or reboot; update the
drop-in if necessary. A service started before desktop login cannot open a visible
window until that desktop is available. Do not disable X authentication.

Return to the posting and start a **new** application session after fixing startup;
failed sessions are retained for history and do not restart automatically. Reopening
the destination link does not recover a prepared form.

There is no browser extension, external agent service, model call, or paid API
involved in this first version. Existing Selenium search remains unchanged.

## Supported forms and answers

Hosted Greenhouse URLs on `job-boards.greenhouse.io`, `boards.greenhouse.io`, and
their EU equivalents are supported, including `/embed/job_app?for=...&token=...`.
For postings from other sources, the preparation page also checks saved jobs for
one Greenhouse posting with exactly the same company and title (ignoring case and
extra whitespace). It prefills that URL and links to the matched posting for
review. Confirm the location and role before starting; matching saved records do
not guarantee that the employer is still accepting applications. Known closed
postings are excluded. Multiple matching job IDs require a manual URL selection.

If no unique match exists, paste the matching hosted Greenhouse URL. The preparation
link is available for every saved job and does not mean Greenhouse was detected.
Discovery does not visit aggregator pages, bypass logins, search live employer
boards, or follow custom company career pages.

Contact details use explicit field labels: first/last/preferred name, email,
phone, country, location, LinkedIn, and website. Country and location must match
one visible dropdown option exactly; typing without selecting does not count as
a successful fill. Optional approved answers use exact question wording (ignoring
case, punctuation, and extra whitespace), with text values or exact option labels.
No facts are inferred from the resume. Unknown questions remain for manual review.

Work authorization, sponsorship, citizenship/residency, and voluntary demographic
questions can use explicitly saved answers; no personal characteristics are inferred.
Single policy checkboxes can use an explicitly saved `"Acknowledge"`, `"Yes"`, or
`"true"` answer to check them, or `"No"` / `"false"` to uncheck them. Use the entire
question as the key, including the policy wording, rather than just `Acknowledge`.
Read each policy before saving your acceptance. A missing answer leaves the control
untouched. Certifications, attestations, signatures, radio groups, and multiple-choice
checkbox groups stay manual. Unsupported custom widgets and additional application
steps need manual completion. CAPTCHA, MFA, and account creation are not automated.
The adapter never clicks Submit, Apply, Continue, or other navigation buttons.

Use **Remember these details** to save an ignored `applicant_profile.json` at the
project root, or copy `config/applicant_profile.example.json` there and edit it.
The confirmation page lets you override saved values for each run. Approved
answers are edited as JSON under the expandable section. Demographic answers and policy acknowledgments are optional and saved only when
you enter them explicitly. Use the exact option text shown in the employer's form;
for example, different forms may use different wording for declining disclosure.
To configure the Twilio questions, add entries using the full wording shown on the
application for work authorization, visa sponsorship, the listed countries, gender,
race/ethnicity, veteran status, and sexual orientation. Each of the two policies
needs a separate full-question entry with `"Acknowledge"` if you accept it.
Changing a question or policy's wording prevents an older saved answer from matching.

## Review and session lifecycle

The status page reports filled fields, selected attachments, and required fields
needing attention. A file appearing in the browser's file input does not prove the
employer accepted or finished processing it. Resume parsers can overwrite values
after upload, so verify the final form yourself. A short settling delay reduces
this race but cannot guarantee parser completion on every employer's form.

**Resume preparation** retries after you resolve a login, CAPTCHA, or unsupported
page state. It reapplies known answers and attachments and may replace your edits.
**Finish and close browser** closes the browser without marking the application
submitted. **Cancel and close browser** also closes it; it cannot undo uploads or
autosaved values. Closing the browser manually ends the session. Sessions expire
after two hours. Job detail pages link to the three most recent sessions.

Only one application browser can run at once. A second request fails with an
explanation instead of opening a competing session. Replaying the same start form
returns the existing task. A stopped worker is reported after its heartbeat expires;
it cannot restore an unsaved application. Close an orphaned application browser
before starting again if Chromium reports its dedicated profile is in use.

## Document names and edited finals

Downloads, browser attachments, and OneDrive saves use `fausto-lopez-resume.docx`
and `fausto-lopez-cover-letter.docx`. Set `APPLICATION_FILENAME_PREFIX` in `.env` to
change the prefix. PDF finals keep the `.pdf` extension. Internal generated filenames
remain unchanged so existing status records and source snapshots keep working.

Click **Documents · download or upload edited finals** on the posting to import a
reviewed DOCX or PDF (up to 10 MB). Uploaded files become separate versions for that
job. Edited finals are listed first in the application picker; generated versions
remain selectable. Each kind can be selected separately. Importing a resume does
not update the accomplishment inventory or regenerate its cover letter. Review that
the selected letter still matches your edited resume.

Application preparation and OneDrive save create or reuse an immutable local package:

```text
generated_application_packages/
  Acme - Engineer - <job-reference>/
    version-<selection-reference>/
      fausto-lopez-resume.docx
      fausto-lopez-cover-letter.docx
      manifest.json
```

The manifest records the selected source versions and file hashes. A new selection
gets another version folder, so clean filenames never overwrite a previous version.
OneDrive mirrors the job/version folders and uploads only the selected documents.
An unchanged selection reuses the existing package, including already rendered
cover letter bytes. The manifest stays local. Edited finals are stored under
ignored `generated_final_documents/`; packages and finals have private parent
directories and contain personal data. Import edits through the documents page
rather than changing package files in place.

## Local data and implementation

Requests live in ignored `generated_application_requests/<uuid>/` directories,
created with owner-only directory permissions. Each stores the profile snapshot,
selected document copies and hashes, source versions, status, and a worker log.
Browser cookies and local storage live in ignored `.application_browser/`, separate
from your normal browser profile. The saved profile uses owner-only file permissions.
These files are not encrypted and may contain personal information. Screenshots,
browser traces, and raw page snapshots are not recorded by default.

Start and session-control routes require action-bound signed tokens. The worker
validates pinned document hashes and only fills a hosted Greenhouse frame matching
the requested board and job ID. It does not submit via employer APIs or automatically
update the applied date. Document version checks and cover letter rendering are
shared with OneDrive export in `job_tools/application_documents.py`.

Finish all sessions before removing request data or browser profiles. Remove old
request directories when no longer needed. Delete `applicant_profile.json` to forget
saved answers, and remove `.application_browser/` while the browser is closed to
clear the application browser's login state.

## Tests

```sh
.venv/bin/python -m unittest tests.test_application_preparation
.venv/bin/python -m unittest discover -s tests
```

Browser tests use locally fulfilled Greenhouse-style pages, including uploads,
delayed parser changes, dropdowns, manual fields, and a submit counter. They never
contact an employer or submit an application. They skip if Playwright or its
Chromium binary is missing; install both to run the complete checks.
