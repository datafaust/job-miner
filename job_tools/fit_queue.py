"""Deterministic, read-only eligibility and ordering for automatic/bulk fit grading.

Manual single-job grading deliberately bypasses this policy. Reasons are exclusive,
in lifecycle order, so totals reconcile even when several exclusions apply.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from job_miner.paths import PROJECT_DIR
from job_tools.resume_inputs import load_posting
from job_tools import resume_models
from job_tools.fit_pacing import provider_deadline
from job_tools.frontend_location import excludes_new_york_location

DEFAULT_MODEL = 'openrouter/deepseek/deepseek-v4.1-flash-1017'
PRIORITIES = ('highest', 'high', 'normal', 'low')


def posting_priority(posted_at, today):
    try:
        posted = datetime.fromisoformat(posted_at.replace('Z', '+00:00'))
        if posted.tzinfo:
            posted = posted.astimezone(timezone.utc)
        age = max(0, (today - posted.date()).days)
    except (ValueError, TypeError, AttributeError):
        return 'normal'
    return 'highest' if age <= 14 else 'high' if age <= 30 else 'normal' if age <= 60 else 'low'


def inspect_queue(connection, *, model, inventory_hash, prompt_version, now=None, force=False, ungraded_only=False):
    """No writes, network calls, schema creation, or grading, including missing state tables."""
    now = now or datetime.now(timezone.utc)
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    failures = dict(connection.execute('SELECT job_key, retry_after FROM fit_batch_failures')) if 'fit_batch_failures' in tables else {}
    cooldown = connection.execute('SELECT next_allowed FROM fit_batch_state WHERE id=1').fetchone() if 'fit_batch_state' in tables else None
    cursor = connection.execute('''SELECT p.job_key, p.url, p.detail_file, p.processed_at,
        p.hidden_at, p.closed_archived_at, p.applied_on, a.availability, j.posted_at,
        j.location, j.remote_status,
        g.model, g.posting_sha256, g.inventory_sha256, g.prompt_version
        FROM processed_jobs p LEFT JOIN job_availability a USING (job_key)
        LEFT JOIN prospective_jobs j USING (job_key)
        LEFT JOIN job_fit_grades g USING (job_key)''')
    columns = [c[0] for c in cursor.description]
    entries = []
    for values in cursor.fetchall():
        row = dict(zip(columns, values))
        priority = posting_priority(row['posted_at'], now.date())
        reason = next((label for field, label in (
            ('hidden_at', 'hidden'), ('closed_archived_at', 'archived'),
            ('applied_on', 'already_applied')) if row[field]), None)
        if reason is None and row['availability'] == 'closed':
            reason = 'confirmed_closed'
        if reason is None and excludes_new_york_location(row):
            reason = 'incompatible_location'
        if reason is None and ungraded_only and row['model'] is not None:
            reason = 'already_graded'
        if reason is None and failures.get(row['job_key'], 0) > now.timestamp():
            reason = 'failure_cooldown'
        if reason is None:
            try:
                path = Path(row['detail_file'])
                if not path.is_absolute() and not path.exists():
                    path = PROJECT_DIR / path
                posting = load_posting(path, source_url=row['url'])
                if posting['job_id'] != row['job_key']:
                    raise ValueError('Saved posting ID does not match source URL')
                if row['model'] is not None and not force and (
                    row['posting_sha256'], row['inventory_sha256'], row['prompt_version']
                ) == (posting['posting_sha256'], inventory_hash, prompt_version):
                    reason = 'unchanged' if row['model'] == model else 'model_change_only'
            except (OSError, ValueError, KeyError, UnicodeError):
                reason = 'invalid_posting'
        entries.append(dict(job_key=row['job_key'], priority=priority,
                            never_graded=row['model'] is None,
                            verify_availability_first=row['availability'] == 'possibly_closed',
                            reason=reason or 'eligible', saved_at=row['processed_at']))
    eligible = sorted((e for e in entries if e['reason'] == 'eligible'), key=lambda e: (
        not e['never_graded'], e['verify_availability_first'],
        PRIORITIES.index(e['priority']), e['saved_at'], e['job_key']))
    by_reason = Counter(e['reason'] for e in entries)
    breakdown = defaultdict(Counter)
    for entry in entries:
        breakdown[entry['reason']][entry['priority']] += 1
    report = dict(total=len(entries), eligible=len(eligible), excluded=len(entries)-len(eligible),
                  by_reason=dict(sorted(by_reason.items())),
                  by_reason_and_priority={r: dict(c) for r, c in sorted(breakdown.items())},
                  eligible_by_priority={p: sum(e['priority'] == p for e in eligible) for p in PRIORITIES},
                  never_graded=sum(e['never_graded'] for e in eligible),
                  reassessment=sum(not e['never_graded'] for e in eligible),
                  verify_availability_first=sum(e['verify_availability_first'] for e in eligible),
                  batch_cooldown_active=bool(not resume_models.is_remote(model) and cooldown and cooldown[0] > now.timestamp()),
                  provider_backoff_active=provider_deadline(connection, model) > now.timestamp())
    return eligible, report
