"""Conservative employment tags from saved source fields and explicit wording."""
import json
import re
from functools import lru_cache
from pathlib import Path

from job_miner.paths import PROJECT_DIR
from job_tools.resume_inputs import load_posting

LABELS = {'contract': 'Contract/Freelance', 'full_time': 'Full-time',
          'part_time': 'Part-time', 'unknown': 'Unknown'}
PATTERNS = {
    'contract': r'\b(?:contract|contractor|freelance)\b',
    'full_time': r'\bfull[ _-]?time\b',
    'part_time': r'\bpart[ _-]?time\b',
}
LABELLED = re.compile(
    r'^(?:employment type|job type|position type|employment status|schedule):[ \t]*'
    r'(?:\n[ \t]*)?([^\n]+)', re.I | re.M)
TITLE_CONTRACT = re.compile(
    r'(?:\bfreelance\b|\bcontractor\b|[\[(–—|]\s*contract\b|\s-\s*contract\b|\bcontract\s*$)', re.I)
DURATION = re.compile(r'\b(?:\d+|three|six|twelve)[ -]+(?:month|week|year)s?[ -]+contract\b', re.I)


def classify(*, metadata=(), title='', text=''):
    """Metadata takes precedence within each dimension; contract and hours may coexist."""
    source = ' '.join(value for value in metadata if isinstance(value, str))
    labelled = ' '.join(LABELLED.findall(text))
    tags = {key for key, pattern in PATTERNS.items() if re.search(pattern, source, re.I)}
    if 'contract' not in tags and (re.search(PATTERNS['contract'], labelled, re.I)
                                 or TITLE_CONTRACT.search(title) or DURATION.search(text)):
        tags.add('contract')
    if not tags.intersection({'full_time', 'part_time'}):
        tags.update(key for key in ('full_time', 'part_time')
                    if re.search(PATTERNS[key], labelled + ' ' + title, re.I))
    return tuple(key for key in LABELS if key in tags) or ('unknown',)


def employment_tags(detail_file, title):
    try:
        path = Path(detail_file)
        if not path.is_absolute():
            path = PROJECT_DIR / path
        stat = path.stat()
        return _saved_tags(str(path), stat.st_mtime_ns, stat.st_size, title)
    except (OSError, TypeError, ValueError):
        return classify(title=title)


@lru_cache(maxsize=4096)
def _saved_tags(path, modified, size, title):
    metadata = []
    try:
        if Path(path).suffix == '.json':
            job = json.loads(Path(path).read_text(encoding='utf-8'))
            if not isinstance(job, dict):
                raise ValueError('Posting must be an object')
            for key in ('employment_type', 'job_type', 'employmentType', 'contract_type', 'contract_time'):
                metadata.append(job.get(key))
            for field in job.get('metadata') or []:
                if isinstance(field, dict) and str(field.get('name', '')).casefold() in {
                        'employment type', 'job type', 'employment status'}:
                    metadata.append(field.get('value'))
            categories = job.get('categories')
            if isinstance(categories, dict):
                metadata.append(categories.get('commitment'))
        text = load_posting(path)['posting_text']
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        text = ''
    return classify(metadata=metadata, title=title, text=text)
