"""Explicit, signed saves of selected application documents to OneDrive."""
import fcntl
import hashlib

import requests
from flask import abort, render_template, request, url_for
from itsdangerous import BadSignature

from job_tools.application_documents import available, package, folder_for_job, read_document
from job_miner.paths import PROJECT_DIR
from job_tools import onedrive, resume_web_tasks as tasks

EXPORT_ROOT = PROJECT_DIR / 'generated_onedrive_exports'


def register(app, web):
    @app.get('/jobs/<path:job_id>/onedrive')
    def onedrive_confirm(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        documents = available(job_id)
        candidates = [(item['kind'], read_document(item, job_id)) for item in documents]
        folder = folder_for_job(job, candidates) + ' - ' + hashlib.sha256(job_id.encode()).hexdigest()[:8]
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
            package_dir, manifest = package(job, selected, folder=data['folder'])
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
                    parent = onedrive.ensure_folder(session, onedrive.parent_folder(session), manifest['job_folder'])
                    folder = onedrive.ensure_folder(session, parent, manifest['version'])
                    folder_url = folder['webUrl']
                    for item in manifest['documents'].values():
                        body = (package_dir / item['filename']).read_bytes()
                        key = hashlib.sha256((folder['id'] + item['filename']).encode()).hexdigest()
                        if receipts.get(key) == item['sha256']:
                            saved.append(item['filename'] + ' (already saved)')
                            continue
                        onedrive.upload_document(session, folder, item['filename'], body)
                        receipts[key] = item['sha256']
                        tasks.write_status(directory, receipts)
                        saved.append(item['filename'])
            except (ValueError, OSError, requests.RequestException):
                error = ('Could not finish saving. Any documents listed below were saved. '
                         'You can retry; saved versions will be skipped. If sign-in expired, run '
                         'python -m job_miner.cli.onedrive connect from the terminal first.')
        return render_template('onedrive_result.html', job=job, folder_url=folder_url,
                               saved=saved, error=error), 502 if error else 200
