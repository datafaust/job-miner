"""Download exact document versions and import reviewed edits without regeneration."""
import io
from pathlib import Path
from uuid import uuid4

from docx import Document
from flask import abort, redirect, render_template, request, send_file, url_for
from itsdangerous import BadSignature
from werkzeug.utils import secure_filename

from job_tools import application_documents as documents, cover_letters as letters
from job_tools import resume_web_tasks as tasks

MAX_UPLOAD = 10 * 1024 * 1024


def register(app, web):
    def download_url(job_id, item):
        return url_for('application_document_download', job_id=job_id,
            token=web.confirmation_signer.dumps({'action': 'document_download', 'job_id': job_id, 'item': item}))
    app.jinja_env.globals['document_download_url'] = download_url

    @app.get('/jobs/<path:job_id>/documents')
    def application_documents(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        return render_template('application_documents.html', job=job,
            documents=documents.available(job_id), uploaded=request.args.get('uploaded') == '1',
            token=web.confirmation_signer.dumps({'action': 'final_upload', 'job_id': job_id}))

    @app.post('/jobs/<path:job_id>/documents')
    def application_document_upload(job_id):
        request.max_content_length = MAX_UPLOAD + 64 * 1024
        if web._job(job_id) is None:
            abort(404)
        try:
            data = web.confirmation_signer.loads(request.form.get('token', ''), max_age=3600)
            if data.get('action') != 'final_upload' or data.get('job_id') != job_id:
                abort(400)
        except BadSignature:
            abort(400, 'Reload the documents page before uploading.')
        kind = request.form.get('kind')
        upload = request.files.get('document')
        if kind not in ('resume', 'cover_letter') or upload is None or not upload.filename:
            abort(400, 'Select a resume or cover letter file.')
        if request.form.get('reviewed') != 'yes':
            abort(409, 'Review the edited document before importing it.')
        suffix = Path(upload.filename).suffix.lower()
        body = upload.read(MAX_UPLOAD + 1)
        if len(body) > MAX_UPLOAD:
            abort(413, 'Documents must be at most 10 MB.')
        try:
            if suffix == '.docx':
                Document(io.BytesIO(body))
            elif suffix != '.pdf' or not body.startswith(b'%PDF-') or b'%%EOF' not in body[-1024:]:
                raise ValueError('Unsupported document')
        except Exception:
            abort(400, 'Upload a valid DOCX or PDF document, at most 10 MB.')
        task_id = str(uuid4())
        documents.UPLOAD_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = documents.UPLOAD_ROOT / task_id
        directory.mkdir(mode=0o700)
        path = directory / ('document' + suffix)
        path.write_bytes(body)
        tasks.write_status(directory, dict(task_id=task_id, job_id=job_id, kind=kind,
            source='uploaded', state='ready_for_review', created_at=tasks.now_utc(), suffix=suffix,
            original_filename=secure_filename(upload.filename), sha256=letters.digest(path)))
        return redirect(url_for('application_documents', job_id=job_id, uploaded='1'))

    @app.get('/jobs/<path:job_id>/documents/download')
    def application_document_download(job_id):
        if web._job(job_id) is None:
            abort(404)
        try:
            data = web.confirmation_signer.loads(request.args.get('token', ''), max_age=3600)
            if data.get('action') != 'document_download' or data.get('job_id') != job_id:
                abort(400)
            item = data['item']
            body = documents.content(item, documents.read_document(item, job_id))
        except BadSignature:
            abort(400, 'Reload the documents page before downloading.')
        except (OSError, ValueError, KeyError):
            abort(409, 'This document version changed or is unavailable. Choose it again from the posting.')
        return send_file(io.BytesIO(body), as_attachment=True, download_name=item['outgoing_name'])
