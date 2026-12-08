"""Signed, file-backed cover letter routes using the existing web helpers."""
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from flask import abort, redirect, render_template, request, send_file, url_for
from itsdangerous import BadSignature, SignatureExpired

from job_miner.paths import PROJECT_DIR
from job_tools import cover_letters as letters, resume_models
from job_tools import resume_web_tasks as tasks
from job_tools.application_documents import outgoing_filename


def register(app, web):
    def read(task_id):
        try:
            directory = letters.TASK_ROOT / str(UUID(task_id))
            return directory, tasks.read_status(directory)
        except (ValueError, OSError):
            abort(404)

    @app.post('/jobs/<path:job_id>/cover-letter/confirm')
    def cover_letter_confirm(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        source = letters.source_for_job(job_id)
        if source is None:
            abort(409, 'Render a tailored resume for this job before generating a cover letter.')
        model = resume_models.cover_letter_model(request.form.get('model'), source.get('model'))
        try:
            web._validate_resume_model(model)
        except ValueError as error:
            abort(400, str(error))
        token = web.confirmation_signer.dumps({
            'action': 'cover_letter', 'task_id': str(uuid4()), 'job_id': job_id,
            'source_task_id': source['task_id'], 'source_version': source['resume_generated_at'],
            'model': model, 'company': job.get('company'),
        })
        return render_template('cover_letter_confirm.html', job=job, source=source, model=model,
                               remote_model=resume_models.is_remote(model), token=token)

    @app.post('/cover-letter/start')
    def cover_letter_start():
        try:
            data = web.confirmation_signer.loads(request.form.get('token', ''), max_age=900)
            if data.get('action') != 'cover_letter':
                abort(400)
            task_id = str(UUID(data['task_id']))
            source_id = str(UUID(data['source_task_id']))
        except (BadSignature, SignatureExpired, KeyError, ValueError, TypeError):
            abort(400, 'Confirmation expired. Return to the posting and try again.')
        if web._job(data['job_id']) is None:
            abort(404)
        directory = letters.TASK_ROOT / task_id
        if directory.exists():
            return redirect(url_for('cover_letter_status', task_id=task_id))
        try:
            source_status = tasks.read_status(tasks.TASK_ROOT / source_id)
            if source_status.get('resume_generated_at') != data['source_version']:
                abort(409, 'Source resume changed. Confirm again from the posting.')
            source = letters.load_source(source_status, data['job_id'])
            web._validate_resume_model(data['model'])
        except (OSError, ValueError, KeyError) as error:
            abort(409, str(error))
        try:
            directory.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            return redirect(url_for('cover_letter_status', task_id=task_id))
        status = dict(data, state='queued', created_at=tasks.now_utc(),
                      contract_version=1, provider='openrouter' if resume_models.is_remote(data['model']) else 'ollama',
                      generation_config=resume_models.generation_config(data['model']),
                      source_resume_file=Path(source_status['resume_file']).name,
                      detail_url=url_for('job_detail', job_id=data['job_id']), source_notes=[])
        try:
            if source['legacy_snapshot']:
                status['source_notes'].append({'type': 'source_conflict', 'message':
                    'This older resume has no immutable render snapshot. Evidence uses its saved run and selection; compare with the rendered resume.'})
            if any('present' in e['context'].get('dates_as_written', '').lower() for e in source['evidence']):
                status['source_notes'].append({'type': 'source_conflict', 'message':
                    'Saved employment dates include Present; current employment is unverified. Use neutral historical wording.'})
            if len(source['evidence']) < 2:
                status['source_notes'].append({'type': 'evidence_limit', 'message': 'Fewer than two selected accomplishments are available.'})
            for key in ('title', 'company'):
                if not (source.get(key) if key == 'title' else data.get(key)):
                    status['source_notes'].append({'type': 'missing_job_metadata', 'message': f'Job {key} is unavailable.'})
            (directory / 'input.json').write_text(json.dumps(letters.model_payload(source, company=data.get('company')), ensure_ascii=False, indent=2))
            # Private renderer-only metadata is never passed to the model.
            (directory / 'identity.json').write_text(json.dumps(source['inventory']['identity']))
            (directory / 'policy.md').write_bytes((PROJECT_DIR / 'COVER_LETTER_PROMPT.md').read_bytes())
            (directory / 'reference.md').write_bytes((PROJECT_DIR / 'templates/cover-letter-base.md').read_bytes())
            status['input_sha256'] = letters.digest(directory / 'input.json')
            status['policy_sha256'] = letters.digest(directory / 'policy.md')
            status['reference_sha256'] = letters.digest(directory / 'reference.md')
            tasks.write_status(directory, status)
            with (directory / 'worker.log').open('w') as log:
                subprocess.Popen([sys.executable, '-m', 'job_miner.workers.cover_letter', str(directory)],
                                 cwd=PROJECT_DIR, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        except Exception:
            status.update(state='failed', finished_at=tasks.now_utc(), message='Could not prepare or start the cover letter worker.')
            tasks.write_status(directory, status)
        return redirect(url_for('cover_letter_status', task_id=task_id))

    @app.get('/cover-letter/<task_id>')
    def cover_letter_status(task_id):
        directory, status = read(task_id)
        draft, evidence, diagnostics = None, {}, []
        if status['state'] == 'ready_for_review':
            draft = json.loads((directory / 'draft.json').read_text())
            evidence = {e['id']: e for e in json.loads((directory / 'input.json').read_text())['selected_evidence']}
        if status['state'] == 'failed':
            for path in sorted(directory.glob('validation_attempt_*.json')):
                diagnostics.extend(json.loads(path.read_text()).get('errors', []))
        return render_template('cover_letter_status.html', task=status, draft=draft, evidence=evidence,
                               diagnostics=diagnostics,
                               token=web.confirmation_signer.dumps({'cover_letter_download': task_id}))

    @app.post('/cover-letter/<task_id>/download')
    def cover_letter_download(task_id):
        directory, status = read(task_id)
        try:
            data = web.confirmation_signer.loads(request.form.get('token', ''), max_age=3600)
            if data.get('cover_letter_download') != task_id:
                abort(400)
        except (BadSignature, SignatureExpired):
            abort(400)
        if status['state'] != 'ready_for_review' or request.form.get('reviewed') != 'yes':
            abort(409, 'Review the draft and confirm before downloading.')
        # Lock so concurrent downloads cannot corrupt a shared DOCX or status update.
        import fcntl
        with (directory / 'download.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            output = directory / 'cover-letter.docx'
            draft = json.loads((directory / 'draft.json').read_text())
            evidence = json.loads((directory / 'input.json').read_text())['selected_evidence']
            identity = json.loads((directory / 'identity.json').read_text())
            generation_date = datetime.fromisoformat(status['created_at']).strftime('%B %d, %Y')
            letters.render_docx(draft, evidence, identity, generation_date, output)
            status.update(reviewed_at=tasks.now_utc())
            tasks.write_status(directory, status)
        return send_file(output, as_attachment=True, download_name=outgoing_filename('cover_letter'),
                         mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
