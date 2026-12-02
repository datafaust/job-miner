"""Run a bounded fit-grading batch, with GPU pacing for local models only."""
import argparse
import fcntl
import hashlib
import json
import sqlite3
import sys
import time


from job_miner.cli import grade
from job_miner.paths import PROJECT_DIR
from job_tools import job_history
from job_tools.fit_queue import DEFAULT_MODEL, inspect_queue
from job_tools.fit_pacing import provider_deadline, record_provider_error
from job_tools.workflow_config import LIMITS
from job_tools.grade_monitor import CURRENT_MONITOR, GradeMonitor
from job_tools.resume_inputs import load_saved_posting

BATCH_SIZE = LIMITS.fit_grading_batch_size
ACTIVE_SECONDS = 300
COOLDOWN_SECONDS = 600
FAILURE_RETRY_SECONDS = 86400


def initialize_state():
    with job_history._database() as connection:
        connection.execute('''CREATE TABLE IF NOT EXISTS fit_batch_state (
            id INTEGER PRIMARY KEY CHECK (id = 1), next_allowed REAL NOT NULL)''')
        connection.execute('''CREATE TABLE IF NOT EXISTS fit_batch_failures (
            job_key TEXT PRIMARY KEY, retry_after REAL NOT NULL)''')


def run_batch(model=DEFAULT_MODEL, monitor_gpu=False, *, limit=None, force=False, ungraded_only=False):
    limit = BATCH_SIZE if limit is None else limit
    if type(limit) is not int or limit < 1:
        raise ValueError("Batch limit must be a positive integer")
    if force and ungraded_only:
        raise ValueError("Ungraded-only batches cannot force regrading")
    remote = grade.resume_models.is_remote(model)
    initialize_state()
    with job_history._database() as connection:
        row = connection.execute('SELECT next_allowed FROM fit_batch_state WHERE id = 1').fetchone()
        if not remote and row and time.time() < row[0]:
            print('Fit grading cooldown active; skipping.', flush=True)
            return 0
        if provider_deadline(connection, model) > time.time():
            print('OpenRouter Retry-After backoff active; skipping.', flush=True)
            return 0
    inventory_bytes = grade.INVENTORY_PATH.read_bytes()
    inventory = grade.yaml.safe_load(inventory_bytes)
    inventory_hash = hashlib.sha256(inventory_bytes).hexdigest()
    with job_history._database() as connection:
        queue, report = inspect_queue(connection, model=model, inventory_hash=inventory_hash,
                                      prompt_version=grade.PROMPT_VERSION, force=force,
                                      ungraded_only=ungraded_only)
    print(json.dumps(report, sort_keys=True), flush=True)
    jobs = [(entry['job_key'],) for entry in queue]
    evidence = grade.inventory_evidence(inventory)
    attempted = failed = 0
    started = None
    monitor = token = None
    completed = False
    try:
        for (job_id,) in jobs:
            if attempted >= limit or (not remote and started is not None and time.monotonic() - started >= ACTIVE_SECONDS):
                break
            try:
                # Filter unchanged jobs before spending an attempt.
                posting = load_saved_posting(job_id)
                with job_history._database() as connection:
                    previous = connection.execute('''SELECT model, posting_sha256,
                        inventory_sha256, prompt_version FROM job_fit_grades WHERE job_key = ?''',
                        (job_id,)).fetchone()
                if ungraded_only and previous is not None:
                    continue
                if not force and previous == (model, posting['posting_sha256'], inventory_hash, grade.PROMPT_VERSION):
                    continue
            except (OSError, ValueError) as error:
                print(f'{job_id}: cannot load posting: {error}', file=sys.stderr)
                with job_history._database() as connection:
                    connection.execute('INSERT OR REPLACE INTO fit_batch_failures VALUES (?, ?)',
                                       (job_id, time.time() + FAILURE_RETRY_SECONDS))
                failed += 1
                continue
            if started is None:
                if monitor_gpu and not remote:
                    monitor = GradeMonitor(model)
                    monitor.start()
                    monitor.event('batch_policy', batch_size=limit, active_seconds=ACTIVE_SECONDS,
                                  cooldown_seconds=COOLDOWN_SECONDS, prompt_version=grade.PROMPT_VERSION,
                                  inventory_sha256=inventory_hash)
                    token = CURRENT_MONITOR.set(monitor)
                    # Keep the baseline outside the five-minute grading budget.
                    monitor.stop.wait(5)
                started = time.monotonic()
            attempted += 1
            # Reserve cooldown before inference too, so a killed worker cannot immediately restart.
            if not remote:
                with job_history._database() as connection:
                    connection.execute('INSERT OR REPLACE INTO fit_batch_state VALUES (1, ?)',
                                       (time.time() + 1200 + COOLDOWN_SECONDS,))
            if monitor:
                monitor.begin_job(job_id)
            try:
                status, result = grade.grade_job(job_id, model=model, inventory=inventory,
                    inventory_hash=inventory_hash, evidence=evidence, force=force)
                if monitor:
                    monitor.end_job(status)
                print(f'{job_id}: {status}' + (f" {result['score']} {result['tier']}" if result else ''), flush=True)
                with job_history._database() as connection:
                    connection.execute('DELETE FROM fit_batch_failures WHERE job_key = ?', (job_id,))
            except (OSError, ValueError, grade.requests.RequestException, grade.yaml.YAMLError) as error:
                if monitor:
                    monitor.end_job('failed', error=str(error))
                failed += 1
                print(f'{job_id}: failed: {error}', file=sys.stderr, flush=True)
                with job_history._database() as connection:
                    stop_batch = record_provider_error(connection, model, error)
                    if not stop_batch:
                        connection.execute('INSERT OR REPLACE INTO fit_batch_failures VALUES (?, ?)',
                                           (job_id, time.time() + FAILURE_RETRY_SECONDS))
                if stop_batch:
                    print('OpenRouter rejected the request; stopping batch. Honor any Retry-After before rerunning.', flush=True)
                    break
        completed = True
    finally:
        try:
            if started is not None and not remote:
                with job_history._database() as connection:
                    connection.execute('INSERT OR REPLACE INTO fit_batch_state VALUES (1, ?)',
                                       (time.time() + COOLDOWN_SECONDS,))
        finally:
            if monitor:
                monitoring_completed = False
                try:
                    if completed:
                        monitor.cooldown(COOLDOWN_SECONDS)
                        monitoring_completed = True
                finally:
                    CURRENT_MONITOR.reset(token)
                    monitor.finish(monitoring_completed)
    print(f'Fit batch: {attempted} attempted; {failed} failed.', flush=True)
    return int(bool(failed))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default=DEFAULT_MODEL)
    parser.add_argument('--limit', type=int, help='Maximum attempts (defaults to workflow limits)')
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument('--ungraded-only', action='store_true',
                        help='Only attempt eligible jobs with no saved fit grade')
    policy.add_argument('--force', action='store_true', help='Explicit bounded regrading, including unchanged grades')
    parser.add_argument('--dry-run', action='store_true', help='Inspect queue read-only, without grading')
    parser.add_argument('--monitor-gpu', action='store_true',
                        help='Log GPU samples and job timings through grading and cooldown')
    args = parser.parse_args(argv)
    if not args.model.strip():
        parser.error('--model cannot be blank')
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    if args.dry_run:
        inventory_hash = hashlib.sha256(grade.INVENTORY_PATH.read_bytes()).hexdigest()
        with sqlite3.connect(f'{job_history.HISTORY_DB_PATH.resolve().as_uri()}?mode=ro', uri=True) as connection:
            queue, report = inspect_queue(connection, model=args.model.strip(),
                inventory_hash=inventory_hash, prompt_version=grade.PROMPT_VERSION, force=args.force,
                ungraded_only=args.ungraded_only)
        report['batch_limit'] = args.limit or BATCH_SIZE
        report['next_batch_count'] = 0 if report['batch_cooldown_active'] or report['provider_backoff_active'] else min(len(queue), report['batch_limit'])
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    directory = PROJECT_DIR / 'generated_search_requests'
    directory.mkdir(exist_ok=True)
    with (directory / 'grading.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another grading batch is active; skipping.')
            return 0
        try:
            return run_batch(args.model.strip(), monitor_gpu=args.monitor_gpu, **({'limit': args.limit} if args.limit is not None else {}), **({'force': True} if args.force else {}), **({'ungraded_only': True} if args.ungraded_only else {}))
        except (OSError, ValueError, RuntimeError) as error:
            print(f'Fit batch stopped: {error}', file=sys.stderr)
            return 1


if __name__ == '__main__':
    sys.exit(main())
