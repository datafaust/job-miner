"""Own one visible application browser until the user closes or finishes it."""
import fcntl
import json
import sys
import time
from pathlib import Path
from uuid import UUID

from job_tools import application_forms as forms, cover_letters as letters
from job_tools import resume_web_tasks as tasks

SESSION_SECONDS = 2 * 60 * 60


def browser_failure_message(error):
    """Translate known startup errors without exposing browser logs or profile data."""
    detail = str(error).lower()
    if any(marker in detail for marker in (
        'missing x server or $display', 'without having a xserver running',
        'authorization required, but no authorization protocol specified',
        'cannot open display', 'could not connect to display',
    )):
        return ('Could not access the desktop display. Start Job Miner from a desktop terminal, '
                'or configure its service with your desktop DISPLAY and XAUTHORITY, then restart '
                'Job Miner and start a new application session. See docs/application-preparation.md.')
    if isinstance(error, ModuleNotFoundError) and error.name and error.name.startswith('playwright'):
        return ('Playwright is missing from the Python environment running Job Miner. '
                'Install requirements.txt with that environment, then start a new application session.')
    if "executable doesn't exist" in detail:
        return ('Playwright Chromium is missing. Run the Job Miner Python interpreter with '
                '-m playwright install chromium as the user running Job Miner, then start a new application session.')
    return ('Could not run the application browser. Install Playwright and Chromium, '
            'verify the desktop display, and check the local worker log.')


def take_command(directory):
    path = directory / 'command.json'
    if not path.exists():
        return None
    # Web writes are tiny; tolerate a command still being written and try next tick.
    try:
        action = json.loads(path.read_text())['action']
    except (ValueError, KeyError):
        return None
    path.unlink()
    return action


def prepare(page, profile, documents, status, directory):
    status.update(state='running', message='Filling Greenhouse fields and attaching documents.',
                  heartbeat=time.time(), filled=[], attached=[], attention=[])
    tasks.write_status(directory, status)
    try:
        frame = forms.application_frame(page, expected_url=status['target'])
        report = forms.fill_form(frame, profile, documents)
        status.update(report)
        status.update(state='needs_attention' if len(report['attention']) > 1 else 'ready_for_review',
                      message='Review the live browser. Finish any unanswered fields and submit manually.')
    except Exception:
        status.update(state='needs_attention', message='Preparation paused. Check the browser for login, CAPTCHA, a closed job, or an unsupported form. You may complete it manually or resume after resolving the issue.')
    status['heartbeat'] = time.time()
    tasks.write_status(directory, status)


def browser_session(directory, status):
    # Lazy import keeps the rest of Job Miner usable before Playwright is installed.
    from playwright.sync_api import sync_playwright
    data = json.loads((directory / 'input.json').read_text())
    profile = forms.validate_profile(data['profile'])
    documents = {}
    for kind, item in data['documents'].items():
        filename = item.get('filename', kind + '.docx')
        if (kind not in ('resume', 'cover_letter') or Path(filename).name != filename
                or Path(filename).suffix not in ('.docx', '.pdf')):
            raise ValueError('Invalid pinned document filename.')
        path = directory / filename
        if letters.digest(path) != item['sha256']:
            raise ValueError('Pinned document changed.')
        documents[kind] = path
    target = forms.greenhouse_url(status['target'])
    forms.BROWSER_PROFILE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(str(forms.BROWSER_PROFILE),
            headless=False, viewport=None, accept_downloads=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            # Remove old tabs so a previous job cannot be mistaken for this application.
            for other in list(context.pages):
                if other != page:
                    other.close()
            status.update(state='running', message='Opening the selected Greenhouse job.', heartbeat=time.time())
            tasks.write_status(directory, status)
            try:
                page.goto(target, wait_until='domcontentloaded', timeout=30000)
                if take_command(directory) in ('finish', 'cancel'):
                    status.update(state='cancelled', message='Preparation cancelled.')
                    return
                prepare(page, profile, documents, status, directory)
            except Exception:
                status.update(state='needs_attention', message='Could not load the form. Check the browser, then resume preparation or finish the session.')
            # Keep Playwright and the browser alive for human review and submission.
            deadline = time.monotonic() + SESSION_SECONDS
            while context.pages and not page.is_closed() and time.monotonic() < deadline:
                status['heartbeat'] = time.time()
                tasks.write_status(directory, status)
                action = take_command(directory)
                if action in ('finish', 'cancel'):
                    status.update(state='finished' if action == 'finish' else 'cancelled',
                        message='Browser session finished. Application submission is not tracked automatically.' if action == 'finish'
                        else 'Browser session cancelled. Previously uploaded documents or autosaved fields may remain with the employer.')
                    return
                if action == 'resume':
                    prepare(page, profile, documents, status, directory)
                # Pump Playwright events while the user interacts with the browser.
                try:
                    page.wait_for_timeout(1000)
                except Exception:
                    break
            status.update(state='closed', message='The browser closed or the two-hour session expired. Application submission is not tracked automatically.')
        finally:
            context.close()


def run(task_id):
    directory = forms.TASK_ROOT / str(UUID(task_id))
    with (directory / 'worker.lock').open('a') as worker_lock:
        try:
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        status = tasks.read_status(directory)
        if status['state'] != 'queued':
            return
        with (forms.TASK_ROOT / 'browser.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                status.update(state='failed', message='Another application browser is active. Finish that session or close its browser before starting again.')
                tasks.write_status(directory, status)
                return
            try:
                action = take_command(directory)
                if action in ('finish', 'cancel'):
                    status.update(state='cancelled', message='Preparation cancelled before opening the browser.')
                else:
                    browser_session(directory, status)
            except Exception as error:
                # Avoid logging profile values, browser exceptions, cookies, or credentials.
                print(f'Application browser failed: {type(error).__name__}', flush=True)
                status.update(state='failed', message=browser_failure_message(error))
            finally:
                status.update(finished_at=tasks.now_utc(), heartbeat=time.time())
                tasks.write_status(directory, status)


if __name__ == '__main__':
    run(sys.argv[1])
