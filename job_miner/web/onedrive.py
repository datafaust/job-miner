"""Explicit, signed saves of selected application documents to OneDrive."""
import fcntl
import hashlib
import json
from pathlib import Path
from uuid import UUID

import requests
from flask import abort, render_template, request, url_for
from itsdangerous import BadSignature

from job_tools.application_documents import document, read_document, content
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
