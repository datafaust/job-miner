"""Shared version checks and rendering for selected application documents."""
import fcntl
import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from dotenv import load_dotenv
from job_miner.paths import PROJECT_DIR

from job_tools import cover_letters as letters, resume_web_tasks as tasks

UPLOAD_ROOT = PROJECT_DIR / 'generated_final_documents'
PACKAGE_ROOT = PROJECT_DIR / 'generated_application_packages'


def outgoing_filename(kind, suffix='.docx'):
    load_dotenv(PROJECT_DIR / '.env', override=False)
    prefix = re.sub(r'[^a-z0-9]+', '-', os.environ.get('APPLICATION_FILENAME_PREFIX', 'fausto-lopez').lower()).strip('-')[:80]
    if not prefix or kind not in ('resume', 'cover_letter') or suffix not in ('.docx', '.pdf'):
        raise ValueError('Use an applicant filename prefix and a DOCX or PDF document.')
    return f'{prefix}-{kind.replace("_", "-")}{suffix}'


def document(kind, status):
    if status.get('source') == 'uploaded':
        path = UPLOAD_ROOT / str(UUID(status['task_id'])) / ('document' + status['suffix'])
        if not path.is_file() or letters.digest(path) != status['sha256']:
            raise ValueError('The edited final document changed. Upload it again.')
        return dict(kind=kind, task_id=status['task_id'], digest=status['sha256'],
            filename=status['original_filename'], created_at=status['created_at'], source='uploaded',
            outgoing_name=outgoing_filename(kind, status['suffix']))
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
            'filename': filename, 'created_at': status.get('resume_generated_at') if kind == 'resume' else status.get('created_at'),
            'outgoing_name': outgoing_filename(kind)}


def read_document(item, job_id):
    task_id = str(UUID(item['task_id']))
    root = UPLOAD_ROOT if item.get('source') == 'uploaded' else (tasks.TASK_ROOT if item['kind'] == 'resume' else letters.TASK_ROOT)
    status = tasks.read_status(root / task_id)
    if status.get('job_id') != job_id or (item.get('source') == 'uploaded' and status.get('kind') != item['kind']):
        raise ValueError('This document belongs to a different job.')
    current = document(item['kind'], status)
    if current['digest'] != item['digest'] or current['filename'] != item['filename']:
        raise ValueError('The document changed. Return to the posting and choose the new version.')
    return status


def content(item, status):
    if item.get('source') == 'uploaded':
        path = UPLOAD_ROOT / str(UUID(item['task_id'])) / ('document' + status['suffix'])
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != item['digest']:
            raise ValueError('The edited final document changed. Upload it again.')
        return data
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


def available(job_id):
    """Edited finals first within each kind; keep generated versions selectable."""
    result = []
    uploads = tasks.recent_for_job(job_id, root=UPLOAD_ROOT, limit=100)
    for kind, root in (('resume', tasks.TASK_ROOT), ('cover_letter', letters.TASK_ROOT)):
        statuses = [s for s in uploads if s.get('kind') == kind]
        generated = tasks.recent_for_job(job_id, root=root, limit=100)
        if kind == 'resume':
            generated = [s for s in generated if s.get('resume_generated_at') and s.get('resume_file')]
            generated.sort(key=lambda s: s['resume_generated_at'], reverse=True)
        else:
            generated = [s for s in generated if s.get('state') == 'ready_for_review']
        for status in statuses + generated:
            try:
                result.append(document(kind, status))
            except (ValueError, OSError, KeyError):
                continue
    return result


def package(job, items, folder=None):
    """Create or reuse one immutable set of outward-facing application files."""
    if not items or len({item['kind'] for item in items}) != len(items):
        raise ValueError('Select at most one resume and one cover letter.')
    statuses = [(item, read_document(item, job['job_key'])) for item in items]
    selection = sorted(items, key=lambda item: item['kind'])
    version = 'version-' + hashlib.sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()[:16]
    if folder is None:
        folder = folder_for_job(job, [(item['kind'], status) for item, status in statuses])
        folder += ' - ' + hashlib.sha256(job['job_key'].encode()).hexdigest()[:8]
    PACKAGE_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (PACKAGE_ROOT / 'package.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        parent = PACKAGE_ROOT / folder
        parent.mkdir(mode=0o700, exist_ok=True)
        directory = parent / version
        if directory.exists():
            manifest = json.loads((directory / 'manifest.json').read_text())
            if any(letters.digest(directory / item['filename']) != item['sha256']
                   for item in manifest['documents'].values()):
                raise ValueError('An application package was edited. Upload the edited file as a new final version.')
            return directory, manifest
        temporary = parent / ('.tmp-' + uuid4().hex)
        temporary.mkdir(mode=0o700)
        try:
            manifest = dict(job_id=job['job_key'], job_folder=folder, version=version, documents={})
            for item, status in statuses:
                filename = item['outgoing_name']
                body = content(item, status)
                (temporary / filename).write_bytes(body)
                manifest['documents'][item['kind']] = dict(filename=filename,
                    sha256=hashlib.sha256(body).hexdigest(), source=item)
            (temporary / 'manifest.json').write_text(json.dumps(manifest, indent=2))
            temporary.rename(directory)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return directory, manifest


def folder_for_job(job, candidates=()):
    """Prefer current job metadata, then explicit metadata saved with its documents."""
    from job_tools import onedrive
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
