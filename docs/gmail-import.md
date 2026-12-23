# Gmail application email capture

One Python importer reads Gmail using `gmail.readonly`, classifies application
correspondence with phrase rules, and inserts events into the existing
`job_history.sqlite3`. No LLM, email mutation, attachment download,
or automatic job-status update is involved.

## One-time authorization

The existing Google desktop OAuth client in `credentials.json` can be reused.
Enable the Gmail API in that client's Google Cloud project, and allow your Google
account on its OAuth consent screen if the project is in testing. The credentials
path also accepts the existing `GOOGLE_OAUTH_CLIENT_SECRETS_FILE` setting in `.env`.

Run from the repository root on this computer:

```sh
.venv/bin/python -m job_miner.cli.import_gmail --authorize
```

Complete Google's browser consent for read-only Gmail access. This command only
authorizes and checks the account; it does not import. The separate ignored
`.gmail_token.json` is saved with owner-only permissions and refreshed as needed.
Scheduled runs never open an authorization browser. If authorization is revoked
or expires, re-run `--authorize`. Google issues refresh tokens that expire after
seven days for external OAuth apps in Testing; change the consent-screen publishing
status for ongoing personal use as appropriate for your project. See
[Google's Gmail quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python)
and [refresh-token expiration](https://developers.google.com/identity/protocols/oauth2#expiration).

## Import and inspect

```sh
.venv/bin/python -m job_miner.cli.import_gmail --dry-run
.venv/bin/python -m job_miner.cli.import_gmail
.venv/bin/python -m job_miner.cli.import_gmail --since 2026-01-01
```

The first run searches the last 90 days. Subsequent runs start three days before
the last successful run. `--since YYYY-MM-DD` overrides the lower bound for a
backfill (UTC). Backfills also advance the sync cursor after successful completion.
The script follows every Gmail result page, including archived mail, excluding
sent messages and drafts. Search terms include application/interview/recruiting
language and company names for jobs marked applied. Local filtering then checks
job-related language or a known job/company. This is a heuristic, not exhaustive
mailbox coverage; unusual messages can be missed, and job alerts can be captured.

Events deduplicate on `(mailbox, message_id)`. Partial runs retain captured events
but do not advance the sync cursor, so the next run retries safely. A process lock
prevents overlapping manual/scheduled imports. JSON output reports fetched,
duplicate, ignored, captured, and review-needed counts without printing email
content. `--dry-run` reads Gmail but makes no database writes; it may refresh the
OAuth token and creates the local process lock.

API requests are paced at one per second, including retries. Gmail currently
charges 60 quota units for each full/raw message read against a 6,000-unit
per-user per-minute limit. Rate-limit errors (403 `rateLimitExceeded` or
`userRateLimitExceeded`, and 429) and temporary server errors are retried up to
seven times with exponential backoff and jitter, honoring `Retry-After` when
present. Waits are reported on stderr. Authorization and permission errors fail
immediately. Previously saved events are skipped on reruns, so a quota failure
does not require deleting data or reauthorizing. Large backfills take longer;
routine nightly imports use the same pacing. See
[Gmail quotas](https://developers.google.com/workspace/gmail/api/guides/quotas)
and [error handling](https://developers.google.com/workspace/gmail/api/guides/handle-errors).

`application_events` stores:

- Mailbox, Gmail message/thread IDs, sender, subject, received/imported times.
- New-message body text, without common quoted-history blocks. Attachments and
  raw MIME are not retained; the original remains in Gmail.
- `event_type`: `rejected`, `interview`, `offer`, `acknowledgment`, or `unknown`.
- Matched phrase in `evidence_text`, and `classification_method=rule-v1`.
- Nullable `job_key`, `match_method`, and `needs_review`.

Matching prefers a saved posting URL, then a previously confirmed thread link,
then an exact normalized company + role match against applied jobs. Company alone
never establishes a job match. Multiple possible jobs stay unlinked. Unknown or
mixed outcomes, generic "unfortunately" language, and unlinked events are flagged
for review. These are captured observations, not verified application decisions.
Existing `applied_on`, posting availability, and other job data are unchanged.
Rules and quote stripping are intentionally basic and English-only. Dry-run
thread matching can differ from a real run because it doesn't retain new links.

Saved jobs with any linked `rejected` event appear in light red with a Rejected
badge in the job list. Select **Application status → Rejected** to show only
those jobs. This includes linked events flagged for review; unlinked emails do
not highlight any posting. The Applied filter continues to use `applied_on`.

Example read-only inspection (if the `sqlite3` command is installed):

```sh
sqlite3 -header -column job_history.sqlite3 \
  'SELECT received_at, event_type, job_key, needs_review, subject FROM application_events ORDER BY received_at DESC LIMIT 30;'
sqlite3 -header -column job_history.sqlite3 \
  'SELECT event_type, needs_review, COUNT(*) AS total FROM application_events GROUP BY event_type, needs_review;'
```

## Nightly timer

The supplied systemd user units target this checkout at `~/apps/job-miner` and run
at 23:30 in the host timezone (America/New_York here). `Persistent=true` catches up
missed runs when the timer becomes active. A missing Gmail token skips the service;
a present but invalid token produces a visible failed service. No Gmail data can
be captured until one-time authorization succeeds.

To install or reinstall:

```sh
mkdir -p ~/.config/systemd/user
cp config/systemd/job-miner-gmail.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now job-miner-gmail.timer
```

To run immediately and inspect logs:

```sh
systemctl --user start job-miner-gmail.service
systemctl --user list-timers job-miner-gmail.timer
journalctl --user -u job-miner-gmail.service -n 50 --no-pager
```

The machine must be awake and the user service manager running. For execution
while logged out, user lingering must be enabled (`loginctl show-user "$USER" -p
Linger` shows the current setting). Disabling the timer leaves captured data intact:

```sh
systemctl --user disable --now job-miner-gmail.timer
```
