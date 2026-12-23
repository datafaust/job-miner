"""Capture application correspondence from Gmail into SQLite."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import sqlite3
import sys

from dotenv import load_dotenv
from job_miner.paths import PROJECT_DIR
from job_tools.gmail_import import gmail_service, import_messages
from job_tools.job_history import HISTORY_DB_PATH, _database


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--authorize', action='store_true', help='Authorize read-only Gmail access in your browser; then exit')
    parser.add_argument('--since', type=lambda s: datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=timezone.utc), help='Backfill from YYYY-MM-DD (UTC); default: last success minus 3 days, initially 90 days')
    parser.add_argument('--dry-run', action='store_true', help='Read Gmail and report counts without database changes')
    args = parser.parse_args(argv)
    load_dotenv(PROJECT_DIR / '.env')
    # One lock for manual and scheduled invocations, also protecting OAuth refresh.
    with (PROJECT_DIR / '.gmail_import.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Gmail import already running.')
            return 0
        try:
            service = gmail_service(authorize=args.authorize)
            if args.authorize:
                service.users().getProfile(userId='me').execute()
                print('Gmail read-only authorization saved. Run without --authorize to import.')
                return 0
            if args.dry_run:
                with sqlite3.connect(HISTORY_DB_PATH.as_uri() + '?mode=ro', uri=True) as db:
                    result = import_messages(service, db, since=args.since, dry_run=True)
            else:
                with _database() as db:
                    result = import_messages(service, db, since=args.since)
            print(json.dumps(result, indent=2))
            return 0
        except Exception as error:
            print(f'Gmail import failed: {error}', file=sys.stderr)
            return 1


if __name__ == '__main__':
    sys.exit(main())
