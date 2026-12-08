"""Read frozen fit-labeling samples and atomically update their existing labels."""
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from job_miner.paths import PROJECT_DIR

ROOT = PROJECT_DIR / 'generated_experiments/fit_labeled_review'
LABELS = ('worth_applying', 'credible_stretch', 'irrelevant')
LABEL_NAMES = ('Worth Applying', 'Credible Stretch', 'Irrelevant')


def directory(name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', name):
        raise ValueError('Invalid experiment identifier.')
    path = ROOT.resolve() / name
    if path.is_symlink() or path.resolve().parent != ROOT.resolve() or not path.is_dir():
        raise ValueError('Experiment directory is unavailable.')
    return path


def contained(path, parent):
    """Reject file references that escape their designated artifact directory."""
    if not path.resolve().is_relative_to(parent.resolve()) or path.is_symlink():
        raise ValueError('Experiment file is outside its designated directory.')
    return path


def load(name):
    path = directory(name)
    cohort = json.loads(contained(path / 'cohort.json', path).read_text())
    rows = json.loads(contained(path / 'labels.json', path).read_text())
    if not isinstance(cohort, list) or not cohort or not isinstance(rows, list):
        raise ValueError('Experiment needs a nonempty cohort and labels array.')
    jobs, keys = [], set()
    for item in cohort:
        if (not isinstance(item, dict) or not isinstance(item.get('job_key'), str) or
                not item['job_key'] or item['job_key'] in keys):
            raise ValueError('Cohort job keys must be nonempty and unique.')
        keys.add(item['job_key'])
        frozen = path / item['frozen_description']
        # Compare to the literal designated path, so even a symlinked frozen folder cannot escape.
        if not frozen.resolve().is_relative_to(path / 'frozen'):
            raise ValueError('Description is outside the frozen directory.')
        raw = frozen.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item['posting_sha256']:
            raise ValueError('Frozen description hash mismatch.')
        jobs.append(dict(item, posting_text=raw.decode('utf-8')))
    labels = {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'job_key', 'label'} or
                not isinstance(row['job_key'], str) or row['job_key'] not in keys or
                row['job_key'] in labels or row['label'] not in ('', *LABELS)):
            raise ValueError('Invalid experiment labels.')
        labels[row['job_key']] = row['label']
    if set(labels) != keys:
        raise ValueError('Labels must contain exactly the cohort job keys.')
    counts = Counter(labels.values())
    return dict(name=name, path=path, jobs=jobs, rows=rows, labels=labels,
                total=len(jobs), labeled=len(jobs) - counts[''], counts=counts)


def next_unlabeled(sample, after=-1):
    size = sample['total']
    for step in range(1, size + 1):
        index = (after + step) % size
        if not sample['labels'][sample['jobs'][index]['job_key']]:
            return index
    return None


def save_label(name, job_key, label, posting_hash):
    if label not in LABELS:
        raise ValueError('Choose a valid label.')
    path = directory(name)
    lock_path = contained(path / '.labels.lock', path)
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sample = load(name)  # Re-read under the lock to preserve other sessions' edits.
        job = next((j for j in sample['jobs'] if j['job_key'] == job_key), None)
        if job is None or job['posting_sha256'] != posting_hash:
            raise ValueError('Job or frozen description does not match the reviewed job.')
        for row in sample['rows']:
            if row['job_key'] == job_key:
                row['label'] = label
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path,
                                             prefix='.labels-', delete=False) as target:
                temporary = Path(target.name)
                target.write(json.dumps(sample['rows'], indent=2, ensure_ascii=False) + '\n')
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, path / 'labels.json')
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return load(name)
