"""Generate one saved cover letter request outside the web request lifecycle."""
import fcntl
import sys
from pathlib import Path
from job_tools import cover_letters as letters
from job_tools.resume_web_tasks import read_status, write_status, now_utc


def run(task_dir):
    task_dir = Path(task_dir)
    with (task_dir / 'worker.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        status = read_status(task_dir)
        if status['state'] != 'queued':
            return
        status.update(state='running', started_at=now_utc())
        write_status(task_dir, status)
        try:
            letters.generate(task_dir)
            status = read_status(task_dir)
            status.update(state='ready_for_review', stage='Ready for human review', finished_at=now_utc())
        except Exception:
            # Provider exceptions may contain request details or credentials; keep public errors generic.
            status = read_status(task_dir)
            status.update(state='failed', finished_at=now_utc(),
                          message='Cover letter generation failed. Check validation diagnostics, provider availability and credentials before retrying.')
        write_status(task_dir, status)


if __name__ == '__main__':
    run(sys.argv[1])
