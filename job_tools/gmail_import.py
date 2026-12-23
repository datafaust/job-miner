"""Small, read-only Gmail importer. No AI and no job-status mutations."""
import base64
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import json
import os
import random
import sqlite3
import sys
import time
from pathlib import Path
import re

from job_miner.paths import PROJECT_DIR

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']
TOKEN_PATH = PROJECT_DIR / '.gmail_token.json'
RULES = (
    ('rejected', r"not (?:be )?(?:moving|proceeding|going) forward|(?:decided|chosen) (?:not to|to pursue other)|(?:will not|won.t) (?:be )?(?:move|moving|proceed|proceeding|progressing)|unfortunately|regret to inform|other candidates|position has been filled|unable to offer"),
    ('offer', r'(?:pleased|delighted|excited) to offer you|offer of employment|formal (?:job |employment )?offer'),
    ('interview', r'(?:schedule|arrange|invite|inviting|availability|available).{0,100}(?:interview|conversation|call)|(?:interview|conversation|call).{0,100}(?:schedule|availability|available)|next (?:step|round).{0,60}interview'),
    ('acknowledgment', r'(?:received|receiving|submitted).{0,60}(?:application|resume)|thank you for (?:applying|your (?:application|interest))'),
)
CONTEXT = re.compile(r'\b(application|applying|interview|recruiter|recruiting|candidacy|candidate|employment|hiring|position|resume|résumé)\b', re.I)


class GmailRequests:
    """Pace full-body downloads and retry only temporary API failures."""

    def __init__(self):
        self.last_attempt = None

    def __call__(self, request):
        from googleapiclient.errors import HttpError

        for attempt in range(8):
            if self.last_attempt is not None:
                time.sleep(max(0, 1.0 - (time.monotonic() - self.last_attempt)))
            self.last_attempt = time.monotonic()
            try:
                return request.execute()
            except HttpError as error:
                try:
                    details = json.loads(error.content).get('error', {})
                    reasons = {item.get('reason') for item in details.get('errors', [])}
                except (ValueError, TypeError, AttributeError):
                    reasons = set()
                status = error.resp.status
                retryable = status in (429, 500, 502, 503, 504) or (
                    status == 403 and bool(reasons & {'rateLimitExceeded', 'userRateLimitExceeded'})
                )
                if not retryable or attempt == 7:
                    raise
                delay = min(60, 2 ** (attempt + 1)) + random.uniform(0, 1)
                hint = error.resp.get('retry-after')
                if hint:
                    try:
                        delay = max(delay, float(hint))
                    except ValueError:
                        try:
                            delay = max(delay, (parsedate_to_datetime(hint) - datetime.now(timezone.utc)).total_seconds())
                        except (ValueError, TypeError, OverflowError):
                            pass
                print(f'Gmail temporary error ({status}); retry {attempt + 1}/7 in {delay:.1f}s.', file=sys.stderr, flush=True)
                time.sleep(delay)


class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        if tag == 'a':
            href = dict(attrs).get('href') or ''
            if href.startswith(('https://', 'http://')):
                self.chunks.append(' ' + href + ' ')
        if tag in ('br', 'p', 'div', 'tr', 'li', 'blockquote'):
            self.chunks.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
        if tag in ('p', 'div', 'tr', 'li'):
            self.chunks.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.chunks.append(data)


def newest_text(body):
    """Remove common quoted-history formats before applying outcome rules."""
    lines = []
    for line in body.splitlines():
        if re.match(r'^\s*(On .+wrote:|From:\s|[-_]{3,}\s*(Original|Forwarded) message|Begin forwarded message:)', line, re.I):
            break
        if not line.lstrip().startswith('>'):
            lines.append(line)
    return '\n'.join(lines).strip()


def decode_message(message):
    raw = message['raw']
    mail = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
    part = mail.get_body(preferencelist=('plain', 'html'))
    body = ''
    if part is not None:
        body = part.get_content()
        if part.get_content_type() == 'text/html':
            parser = HTMLText()
            parser.feed(body)
            body = ''.join(parser.chunks)
    return {
        'message_id': message['id'], 'thread_id': message.get('threadId', ''),
        'received_at': datetime.fromtimestamp(int(message['internalDate']) / 1000, timezone.utc).isoformat(),
        'sender': str(mail.get('From', '')), 'subject': str(mail.get('Subject', '')),
        'body_text': newest_text(body),
    }


def normalize(value):
    return ' '.join(re.findall(r'\w+', value.casefold()))


def contains(text, phrase):
    phrase = normalize(phrase or '')
    return bool(phrase) and f' {phrase} ' in f' {normalize(text)} '


def match_job(event, jobs, thread_keys=()):
    text = event['subject'] + '\n' + event['body_text']
    exact = {j['job_key'] for j in jobs if j['url'] and re.search(re.escape(j['url']) + r'(?=$|[\s?&#<>\"\')\].,])', text)}
    if exact:
        return (next(iter(exact)), 'url') if len(exact) == 1 else (None, 'ambiguous')
    linked = set(thread_keys)
    if linked:
        return (next(iter(linked)), 'thread') if len(linked) == 1 else (None, 'ambiguous')
    matches = {j['job_key'] for j in jobs if j['applied_on'] and contains(text + '\n' + event['sender'], j['company']) and contains(text, j['job_title'])}
    return (next(iter(matches)), 'company_title') if len(matches) == 1 else (None, 'ambiguous' if matches else 'unmatched')


def classify(event):
    text = event['subject'] + '\n' + event['body_text']
    hits = [(kind, match.group(0)) for kind, pattern in RULES if (match := re.search(pattern, text, re.I | re.S))]
    # Generic regret language and mixed outcomes need a human check.
    decisions = [h for h in hits if h[0] != 'acknowledgment']
    if len(decisions) > 1:
        return 'unknown', '; '.join(e for _, e in decisions), True
    if hits:
        kind, evidence = (decisions or hits)[0]
        return kind, evidence, evidence.lower() == 'unfortunately'
    return 'unknown', '', True


def ensure_tables(db):
    db.execute('''CREATE TABLE IF NOT EXISTS application_events (
        id INTEGER PRIMARY KEY,
        job_key TEXT REFERENCES processed_jobs(job_key),
        mailbox TEXT NOT NULL, message_id TEXT NOT NULL, thread_id TEXT NOT NULL,
        received_at TEXT NOT NULL, sender TEXT NOT NULL, subject TEXT NOT NULL,
        body_text TEXT NOT NULL, event_type TEXT NOT NULL,
        evidence_text TEXT NOT NULL, classification_method TEXT NOT NULL DEFAULT 'rule-v1',
        match_method TEXT NOT NULL, needs_review INTEGER NOT NULL,
        imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(mailbox, message_id)
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS application_events_job ON application_events(job_key, received_at)')
    db.execute('CREATE INDEX IF NOT EXISTS application_events_thread ON application_events(mailbox, thread_id)')
    db.execute('''CREATE TABLE IF NOT EXISTS gmail_import_state (
        mailbox TEXT PRIMARY KEY, last_success_at TEXT NOT NULL
    )''')


def load_jobs(db):
    db.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute('''SELECT p.job_key, p.url, p.applied_on,
        j.company, j.job_title FROM processed_jobs p
        LEFT JOIN prospective_jobs j ON j.job_key = p.job_key''')]


def search_query(since, jobs):
    # Search archived mail too; never depend on unread state.
    companies = sorted({j['company'] for j in jobs if j['applied_on'] and j['company']})
    terms = ['application', 'applying', 'interview', 'recruiter', 'recruiting', 'candidacy', '"your interest"', '"other candidates"', '"offer of employment"', '"not moving forward"', '"not be moving forward"', '"position has been filled"']
    terms += ['"' + c.replace('"', ' ').replace('\\', ' ') + '"' for c in companies]
    return f'after:{int(since.timestamp())} -in:sent -in:drafts ' + '{' + ' '.join(terms) + '}'


def import_messages(service, db, *, since=None, dry_run=False, now=None):
    now = now or datetime.now(timezone.utc)
    execute = GmailRequests()
    mailbox = execute(service.users().getProfile(userId='me'))['emailAddress'].casefold()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not dry_run:
        ensure_tables(db)
        db.commit()
        tables.update(('application_events', 'gmail_import_state'))
    if since is None:
        state = db.execute('SELECT last_success_at FROM gmail_import_state WHERE mailbox=?', (mailbox,)).fetchone() if 'gmail_import_state' in tables else None
        since = datetime.fromisoformat(state[0]) - timedelta(days=3) if state else now - timedelta(days=90)
    jobs = load_jobs(db)
    counts = dict(fetched=0, duplicates=0, ignored=0, captured=0, needs_review=0)
    token = None
    # Commit events as we go; only advance the cursor after every page succeeds.
    while True:
        page = execute(service.users().messages().list(userId='me', q=search_query(since, jobs), maxResults=100, pageToken=token))
        for item in page.get('messages', []):
            if 'application_events' in tables and db.execute('SELECT 1 FROM application_events WHERE mailbox=? AND message_id=?', (mailbox, item['id'])).fetchone():
                counts['duplicates'] += 1
                continue
            message = execute(service.users().messages().get(userId='me', id=item['id'], format='raw'))
            counts['fetched'] += 1
            if set(message.get('labelIds', [])) & {'SENT', 'DRAFT'}:
                counts['ignored'] += 1
                continue
            event = decode_message(message)
            linked = [r[0] for r in db.execute('SELECT DISTINCT job_key FROM application_events WHERE mailbox=? AND thread_id=? AND job_key IS NOT NULL AND needs_review=0', (mailbox, event['thread_id']))] if 'application_events' in tables else []
            key, method = match_job(event, jobs, linked)
            text = event['subject'] + '\n' + event['body_text']
            kind, evidence, uncertain = classify(event)
            known_company = any(j['applied_on'] and contains(text + '\n' + event['sender'], j['company']) for j in jobs)
            if not key and not CONTEXT.search(text) and not (known_company and kind != 'unknown'):
                counts['ignored'] += 1
                continue
            review = uncertain or key is None
            counts['captured'] += 1
            counts['needs_review'] += int(review)
            if not dry_run:
                with db:
                    db.execute('''INSERT INTO application_events
                        (job_key, mailbox, message_id, thread_id, received_at, sender, subject,
                         body_text, event_type, evidence_text, match_method, needs_review)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                        (key, mailbox, event['message_id'], event['thread_id'], event['received_at'], event['sender'], event['subject'], event['body_text'], kind, evidence, method, int(review)))
        token = page.get('nextPageToken')
        print(f"Gmail import: fetched={counts['fetched']}, duplicates={counts['duplicates']}, captured={counts['captured']}, needs_review={counts['needs_review']}.", file=sys.stderr, flush=True)
        if not token:
            break
    if not dry_run:
        with db:
            db.execute('''INSERT INTO gmail_import_state VALUES (?, ?)
                ON CONFLICT(mailbox) DO UPDATE SET last_success_at=excluded.last_success_at''', (mailbox, now.isoformat()))
    return dict(counts, dry_run=dry_run, since=since.isoformat())


def gmail_service(authorize=False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    token = TOKEN_PATH
    credentials = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if authorize:
        client = Path(os.getenv('GOOGLE_OAUTH_CLIENT_SECRETS_FILE', str(PROJECT_DIR / 'credentials.json'))).expanduser()
        flow = InstalledAppFlow.from_client_secrets_file(str(client), SCOPES)
        credentials = flow.run_local_server(port=0, timeout_seconds=180, prompt='consent', access_type='offline')
    elif credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    if not credentials or not credentials.valid:
        raise RuntimeError('Gmail authorization required: run .venv/bin/python -m job_miner.cli.import_gmail --authorize')
    # Create private from the outset, including refreshed credentials.
    fd = os.open(token, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(credentials.to_json())
    return build('gmail', 'v1', credentials=credentials, cache_discovery=False)
