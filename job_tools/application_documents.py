"""Shared version checks and rendering for selected application documents."""
import fcntl
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID

from job_tools import cover_letters as letters, resume_web_tasks as tasks


def document(kind, status):
    if kind == 'resume':
        path = Path(status['resume_file'])
        if not status.get('resume_generated_at') or not path.is_file():
            raise ValueError('Render the resume before using this document.')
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
