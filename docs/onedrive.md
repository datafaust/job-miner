# Personal OneDrive

Register a Microsoft app with personal Microsoft accounts enabled. Under
Authentication, set **Allow public client flows** to **Yes**. Add Microsoft Graph
delegated **Files.ReadWrite** permission. No client secret or redirect URI is needed
for this device-code sign-in. This permission covers your OneDrive files; the command
uses the existing root folder `resumes_2026` as its destination.

Install requirements and set `ONEDRIVE_CLIENT_ID` in `.env`, then run:

```sh
.venv/bin/python -m job_miner.cli.onedrive connect
```

Open the Microsoft URL displayed by the command and enter its code. Sign in using
the personal account that owns `resumes_2026`. This command only verifies access;
it creates no folders and uploads nothing. Tokens are cached locally in the ignored
`.onedrive_token.json`, with owner-only permissions (not encrypted). Remove that
file to clear the local login. Microsoft may require you to sign in again later.

After reviewing the resume and its matching cover letter:

```sh
.venv/bin/python -m job_miner.cli.onedrive upload \
  --company 'Acme' --position 'Senior Product Manager' \
  --resume /path/to/resume.docx \
  --cover-letter /path/to/cover-letter.docx --reviewed
```

The command creates or reuses `resumes_2026/Acme - Senior Product Manager`, uploads
both documents in a new timestamp/version subfolder, and prints that folder's link.
Filenames use `fausto-lopez-resume` and `fausto-lopez-cover-letter`, with the original
DOCX or PDF extension. `APPLICATION_FILENAME_PREFIX` in `.env` overrides the prefix.
It accepts existing DOCX or PDF files; it does not generate or convert documents.
Invalid folder-name characters are replaced with hyphens and long names shortened.
Use identical company/position names to reuse a folder. Repeated runs preserve prior
versions. Uploads are sequential: if the second upload fails, the first remains in
the folder and the command exits with an error.

## Manual save in the job browser

Click **Save to OneDrive** on the posting, rendered resume status, or cover letter
review page, or open it from the posting's document page. The save page lets you
select one generated or edited final resume, one cover letter, or both. Review the selected documents,
check the review box, and click **Save selected to OneDrive**. Opening the page
never uploads anything. Generation and downloads do not trigger uploads.

Folders use the saved job's company and title, falling back to explicit metadata
in document inputs and structured posting files. Missing company/title information
uses the available text plus a stable job identifier. Invalid filename characters
are replaced with hyphens. A short job reference distinguishes different postings
with the same company/title. The existing `resumes_2026` master folder must already exist.

The web save uses clean applicant filenames inside a selection-specific version
folder, matching the local application package used for browser attachments.
Generated originals remain unchanged. Import edits from Word or OneDrive through
the posting's **Documents · download or upload edited finals** link before selecting
them for export or applications; cloud edits are not automatically synchronized.
A signed confirmation pins the versions shown; changed versions
require a fresh confirmation. Local receipts in `generated_onedrive_exports/`
skip successful saves on repeated clicks or partial-failure retries. Existing
remote filenames are never overwritten. If a save succeeds remotely but the
local receipt cannot be recorded, the next attempt may report a filename conflict;
check the folder rather than deleting an existing document. Web requests use
cached sign-in only; reconnect with the terminal command if Microsoft requires it.

Uploads are sequential. Results list successful files and link to the folder,
including when a later upload fails. No live uploads are performed by tests.

Authentication uses MSAL with the `consumers` authority and Microsoft Graph v1.0:
[sign-in](https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens),
[folder creation](https://learn.microsoft.com/en-us/graph/api/driveitem-post-children),
[file upload](https://learn.microsoft.com/en-us/graph/api/driveitem-put-content).
