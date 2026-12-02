"""Provider-directed backoff, separate from local GPU cooldowns."""
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import time

from job_tools import resume_models


def provider_deadline(connection, model):
    if not resume_models.is_remote(model):
        return 0
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='fit_provider_backoff' AND type='table'").fetchone():
        return 0
    row = connection.execute('SELECT retry_after FROM fit_provider_backoff WHERE model=?', (model,)).fetchone()
    return row[0] if row else 0


def record_provider_error(connection, model, error, *, now=None):
    """Honor documented Retry-After on 429/503/402, without retrying inference.

    Return True to stop a batch on rate/availability/credit/authentication errors.
    No fixed remote pacing or invented backoff when the provider gives no hint.
    """
    response = getattr(error, 'response', None)
    if not resume_models.is_remote(model) or response is None:
        return False
    code = response.status_code
    if code not in {401, 402, 403, 429, 503}:
        return False
    if code not in {402, 429, 503}:
        return True
    hint = response.headers.get('Retry-After')
    if not hint:
        return True
    now = time.time() if now is None else now
    try:
        seconds = float(hint)
        deadline = now + max(0, seconds)
    except (TypeError, ValueError):
        try:
            stamp = parsedate_to_datetime(hint)
            deadline = stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).timestamp()
        except (TypeError, ValueError, OverflowError):
            return True
    if not math.isfinite(deadline) or deadline <= now:
        return True
    connection.execute('''CREATE TABLE IF NOT EXISTS fit_provider_backoff (
        model TEXT PRIMARY KEY, retry_after REAL NOT NULL)''')
    connection.execute('''INSERT INTO fit_provider_backoff VALUES (?,?)
        ON CONFLICT(model) DO UPDATE SET retry_after=MAX(retry_after, excluded.retry_after)''',
        (model, deadline))
    return True
