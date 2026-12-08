"""Explicit application preparation requests and controls for a live browser."""
import json
import subprocess
import sys
import time
from uuid import UUID, uuid4

from flask import abort, redirect, render_template, request, url_for
from itsdangerous import BadSignature

from job_miner.paths import PROJECT_DIR
from job_tools import application_documents as documents
from job_tools import application_forms as forms
from job_tools import cover_letters as letters, resume_web_tasks as tasks

ACTIVE_STATES = {'queued', 'running', 'ready_for_review', 'needs_attention'}


def register(app, web):
    def read(task_id):
        try:
            directory = forms.TASK_ROOT / str(UUID(task_id))
            return directory, tasks.read_status(directory)
        except (ValueError, OSError):
            abort(404)

    @app.get('/jobs/<path:job_id>/prepare-application')
    def application_prepare(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        candidates = [('resume', status) for status in tasks.recent_for_job(job_id, limit=100)
                      if status.get('resume_generated_at') and status.get('resume_file')]
        candidates.sort(key=lambda item: item[1]['resume_generated_at'], reverse=True)
        candidates += [('cover_letter', status) for status in tasks.recent_for_job(
            job_id, root=letters.TASK_ROOT, limit=100) if status.get('state') == 'ready_for_review']
        available = []
        for kind, status in candidates:
            try:
                available.append(documents.document(kind, status))
            except (OSError, ValueError, KeyError):
                continue
        try:
            target = forms.greenhouse_url(job.get('url', ''))
        except ValueError:
            target = ''
        error = None
        try:
            profile = forms.load_profile()
        except (OSError, ValueError):
            profile = forms.validate_profile({})
            error = 'Could not read applicant_profile.json. Enter your details below or correct the file.'
        token = web.confirmation_signer.dumps({'action': 'prepare_application',
            'task_id': str(uuid4()), 'job_id': job_id, 'documents': available})
        return render_template('application_prepare.html', job=job, documents=available,
            target=target, profile=profile, fields=forms.PROFILE_FIELDS, error=error,
            answers=json.dumps(profile['answers'], indent=2), token=token)

    @app.post('/jobs/<path:job_id>/prepare-application')
    def application_start(job_id):
        job = web._job(job_id)
        if job is None:
            abort(404)
        try:
            data = web.confirmation_signer.loads(request.form.get('token', ''), max_age=3600)
            if data.get('action') != 'prepare_application' or data.get('job_id') != job_id:
                abort(400)
            task_id = str(UUID(data['task_id']))
            directory = forms.TASK_ROOT / task_id
            if directory.exists():
                return redirect(url_for('application_session', task_id=task_id))
            if request.form.get('reviewed') != 'yes':
                abort(409, 'Review the documents, destination, and profile before starting.')
            target = forms.greenhouse_url(request.form.get('target', ''))
            profile = forms.validate_profile({**{key: request.form.get(key, '') for key in forms.PROFILE_FIELDS},
                'answers': json.loads(request.form.get('answers', '{}'))})
            if not all(profile[key] for key in ('first_name', 'last_name', 'email')):
                raise ValueError('First name, last name, and email are required.')
            selected = []
            for kind in ('resume', 'cover_letter'):
                index = request.form.get(kind, '')
                if not index and kind == 'cover_letter':
                    continue
                if not index.isdecimal() or int(index) >= len(data['documents']):
                    raise ValueError('Select a rendered resume and optionally a cover letter.')
                item = data['documents'][int(index)]
                if item['kind'] != kind:
                    raise ValueError('Document selection does not match its type.')
                selected.append(item)
            # Resolve all versions before starting any browser or writing profile preferences.
            payloads = [(item, documents.content(item, documents.read_document(item, job_id)))
                        for item in selected]
        except BadSignature:
            abort(400, 'Confirmation expired. Return to the posting and try again.')
        except (ValueError, OSError, KeyError, TypeError) as error:
            abort(409, str(error))
        forms.TASK_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            return redirect(url_for('application_session', task_id=task_id))
        status = dict(task_id=task_id, job_id=job_id, target=target, state='queued',
            created_at=tasks.now_utc(), heartbeat=time.time(), filled=[], attached=[], attention=[],
            message='Waiting for the application browser to start.')
        try:
            pinned = {}
            for item, body in payloads:
                # Use fixed local names; request data cannot choose filesystem paths.
                name = item['kind'] + '.docx'
                (directory / name).write_bytes(body)
                pinned[item['kind']] = dict(filename=name, sha256=letters.digest(directory / name),
                                            source=item)
            (directory / 'input.json').write_text(json.dumps({'profile': profile, 'documents': pinned}))
            tasks.write_status(directory, status)
            if request.form.get('remember') == 'yes':
                forms.save_profile(profile)
            with (directory / 'worker.log').open('w') as log:
                subprocess.Popen([sys.executable, '-m', 'job_miner.workers.application', task_id],
                    cwd=PROJECT_DIR, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        except Exception:
            status.update(state='failed', message='Could not prepare or start the browser. Check the local worker log.',
                          finished_at=tasks.now_utc())
            tasks.write_status(directory, status)
        return redirect(url_for('application_session', task_id=task_id))

    @app.get('/application-session/<task_id>')
    def application_session(task_id):
        directory, status = read(task_id)
        active = status['state'] in ACTIVE_STATES
        stale = active and time.time() - status.get('heartbeat', 0) > 90
        return render_template('application_session.html', task=status, active=active,
            stale=stale, token=web.confirmation_signer.dumps({'application_control': status['task_id']}))

    @app.post('/application-session/<task_id>/control')
    def application_control(task_id):
        directory, status = read(task_id)
        try:
            data = web.confirmation_signer.loads(request.form.get('token', ''), max_age=3600)
            if data.get('application_control') != status['task_id']:
                abort(400)
        except BadSignature:
            abort(400, 'Reload this session before trying again.')
        action = request.form.get('action')
        if action not in ('resume', 'finish', 'cancel'):
            abort(400)
        if action == 'resume' and status['state'] not in ('ready_for_review', 'needs_attention'):
            abort(409, 'Wait for preparation to finish before resuming.')
        if status['state'] in ACTIVE_STATES:
            # Exclusive creation prevents concurrent controls overwriting each other.
            try:
                with (directory / 'command.json').open('x') as stream:
                    json.dump({'action': action}, stream)
            except FileExistsError:
                abort(409, 'A browser command is pending. Wait for it to finish.')
        return redirect(url_for('application_session', task_id=status['task_id']))
