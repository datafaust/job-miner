"""Explicit, signed saves of selected application documents to OneDrive."""
import fcntl
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID

import requests
from flask import abort, render_template, request, url_for
from itsdangerous import BadSignature

from job_miner.paths import PROJECT_DIR
from job_tools import cover_letters as letters, onedrive, resume_web_tasks as tasks

EXPORT_ROOT = PROJECT_DIR / 'generated_onedrive_exports'


def folder_for_job(job, candidates):
    """Prefer current job metadata, then explicit metadata saved with its documents."""
    company = job.get('company')
    title = job.get('title')
    if title == 'Untitled posting':
        title = None
    for kind, status in candidates:
        company = company or status.get('company')
        try:
            if kind == 'resume':
                metadata = json.loads((Path(status['run_dir']) / 'manifest.json').read_text())
            else:
                directory = letters.TASK_ROOT / str(UUID(status['task_id']))
                metadata = json.loads((directory / 'input.json').read_text()).get('job', {})
            company = company or metadata.get('company')
            title = title or metadata.get('title')
        except (ValueError, OSError, KeyError):
            pass
    # Some postings have structured company metadata before facts are extracted.
    if not company and job.get('detail_file'):
        try:
            raw = json.loads(Path(job['detail_file']).read_text())
            value = raw.get('company_name') or raw.get('_job_miner_company') or raw.get('company')
            if isinstance(value, dict):
                value = value.get('display_name') or value.get('name')
            if isinstance(value, str):
                company = value
        except (ValueError, OSError, AttributeError):
            pass
    return onedrive.job_folder_name(company, title, job['job_key'])


def document(kind, status):
    if kind == 'resume':
        path = Path(status['resume_file'])
        if not status.get('resume_generated_at') or not path.is_file():
            raise ValueError('Render the resume before saving it to OneDrive.')
        digest = letters.digest(path)
        expected = status.get('render_snapshot', {}).get('resume_sha256')
        if expected and expected != digest:
            raise ValueError('The rendered resume has changed. Render it again before saving.')
        filename = path.name
    else:
        if status.get('state') != 'ready_for_review':
            raise ValueError('The cover letter is not ready for review.')
        directory = letters.TASK_ROOT / str(UUID(status['task_id']))
        # Pin all renderer inputs, including identity and evidence, at confirmation.
        digest = hashlib.sha256(b''.join(
            (directory / name).read_bytes()
            for name in ('draft.json', 'input.json', 'identity.json')
        )).hexdigest()
        filename = f'cover-letter-{status["task_id"]}-{digest[:12]}.docx'
    return {'kind': kind, 'task_id': status['task_id'], 'digest': digest,
            'filename': filename, 'created_at': status.get('resume_generated_at') if kind == 'resume' else status.get('created_at')}


def read_document(item, job_id):
    task_id = str(UUID(item['task_id']))
    root = tasks.TASK_ROOT if item['kind'] == 'resume' else letters.TASK_ROOT
    status = tasks.read_status(root / task_id)
    if status.get('job_id') != job_id:
        raise ValueError('This document belongs to a different job.')
    current = document(item['kind'], status)
    if current['digest'] != item['digest'] or current['filename'] != item['filename']:
        raise ValueError('The document changed. Return to the posting and choose the new version.')
    return status


def content(item, status):
    if item['kind'] == 'resume':
        data = Path(status['resume_file']).read_bytes()
        if hashlib.sha256(data).hexdigest() != item['digest']:
            raise ValueError('The resume changed. Reload and try again.')
        return data
    directory = letters.TASK_ROOT / str(UUID(item['task_id']))
    # Shares the existing download lock; keep the same reviewed rendering checks.
    with (directory / 'download.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if document('cover_letter', status)['digest'] != item['digest']:
            raise ValueError('The cover letter changed. Reload and try again.')
        draft = json.loads((directory / 'draft.json').read_text())
        evidence = json.loads((directory / 'input.json').read_text())['selected_evidence']
        identity = json.loads((directory / 'identity.json').read_text())
        output = directory / 'cover-letter.docx'
        letters.render_docx(draft, evidence, identity,
                           datetime.fromisoformat(status['created_at']).strftime('%B %d, %Y'), output)
        return output.read_bytes()


def register(app, web):
    @app.get('/jobs/<path:job_id>/onedrive')
    def onedrive_confirm(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        candidates = []
        resume = tasks.latest_generated_for_job(job_id)
        if resume:
            candidates.append(('resume', resume))
        candidates.extend(('cover_letter', status) for status in
                          tasks.recent_for_job(job_id, root=letters.TASK_ROOT, limit=100)
                          if status.get('state') == 'ready_for_review')
        documents = []
        for kind, status in candidates:
            try:
                documents.append(document(kind, status))
            except (OSError, ValueError, KeyError):
                continue
        folder = folder_for_job(job, candidates)
        token = web.confirmation_signer.dumps({'action': 'onedrive_upload', 'job_id': job_id,
                                               'folder': folder, 'documents': documents})
        return render_template('onedrive_confirm.html', job=job, documents=documents,
                               folder=folder, token=token)

    @app.post('/jobs/<path:job_id>/onedrive')
    def onedrive_save(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        try:
            data = web.confirmation_signer.loads(request.form.get('token', ''), max_age=3600)
            if data.get('action') != 'onedrive_upload' or data.get('job_id') != job_id:
                abort(400)
            indexes = request.form.getlist('documents')
            if not indexes or len(indexes) != len(set(indexes)) or any(
                not index.isdecimal() or int(index) >= len(data['documents']) for index in indexes
            ):
                abort(400, 'Select at least one available document.')
            if request.form.get('reviewed') != 'yes':
                abort(409, 'Review the selected documents before saving.')
            selected = [data['documents'][int(index)] for index in indexes]
            # Validate every selected version before any external write.
            payloads = [(item, content(item, read_document(item, job_id))) for item in selected]
        except BadSignature:
            abort(400, 'Confirmation expired. Reload and try again.')
        except (ValueError, KeyError, OSError) as error:
            abort(409, str(error))
        saved, folder_url, error = [], None, None
        directory = EXPORT_ROOT / hashlib.sha256(job_id.encode()).hexdigest()
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / 'upload.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                receipts = tasks.read_status(directory) if (directory / 'status.json').exists() else {}
                with requests.Session() as session:
                    # A web request must never wait for a device-code prompt.
                    session.headers['Authorization'] = 'Bearer ' + onedrive.access_token(interactive=False)
                    folder = onedrive.ensure_folder(session, onedrive.parent_folder(session), data['folder'])
                    folder_url = folder['webUrl']
                    for item, body in payloads:
                        key = hashlib.sha256((folder['id'] + item['filename']).encode()).hexdigest()
                        if receipts.get(key) == item['digest']:
                            saved.append(item['filename'] + ' (already saved)')
                            continue
                        onedrive.upload_document(session, folder, item['filename'], body)
                        receipts[key] = item['digest']
                        tasks.write_status(directory, receipts)
                        saved.append(item['filename'])
            except (ValueError, OSError, requests.RequestException):
                error = ('Could not finish saving. Any documents listed below were saved. '
                         'You can retry; saved versions will be skipped. If sign-in expired, run '
                         'python -m job_miner.cli.onedrive connect from the terminal first.')
        return render_template('onedrive_result.html', job=job, folder_url=folder_url,
                               saved=saved, error=error), 502 if error else 200
