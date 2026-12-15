"""Conservative Greenhouse autofill. Browser actions never click submit or continue."""
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlunsplit

from job_miner.paths import PROJECT_DIR

TASK_ROOT = PROJECT_DIR / 'generated_application_requests'
PROFILE_PATH = PROJECT_DIR / 'applicant_profile.json'
BROWSER_PROFILE = PROJECT_DIR / '.application_browser'
PROFILE_FIELDS = {
    'first_name': 'First name', 'last_name': 'Last name',
    'preferred_name': 'Preferred first name', 'email': 'Email', 'phone': 'Phone',
    'country': 'Country (exact option label)', 'location': 'Location (exact option label)',
    'linkedin': 'LinkedIn profile URL', 'website': 'Website',
}
HOSTS = {'job-boards.greenhouse.io', 'boards.greenhouse.io',
         'job-boards.eu.greenhouse.io', 'boards.eu.greenhouse.io'}
MANUAL_ONLY = re.compile(r'certif|attest|signature', re.I)
ALIASES = {
    'first name': 'first_name', 'last name': 'last_name',
    'preferred first name': 'preferred_name', 'email': 'email',
    'email address': 'email', 'phone': 'phone', 'phone number': 'phone',
    'country': 'country', 'location': 'location', 'location city': 'location',
    'linkedin': 'linkedin', 'linkedin profile': 'linkedin',
    'linkedin profile url': 'linkedin', 'website': 'website', 'personal website': 'website',
}


def greenhouse_url(value):
    """Accept only explicit hosted job URLs; never navigate arbitrary local URLs."""
    try:
        url = urlsplit(value.strip())
        if (url.scheme != 'https' or url.hostname not in HOSTS or url.username
                or url.password or url.port not in (None, 443)):
            raise ValueError
        if re.fullmatch(r'/[A-Za-z0-9_-]+/jobs/\d+/?', url.path):
            return urlunsplit(('https', url.hostname, url.path, url.query, 'application'))
        query = parse_qs(url.query)
        if (url.path == '/embed/job_app' and len(query.get('for', [])) == 1
                and re.fullmatch(r'[A-Za-z0-9_-]+', query['for'][0])
                and len(query.get('token', [])) == 1 and query['token'][0].isdigit()):
            return urlunsplit(('https', url.hostname, url.path, url.query, 'application'))
    except (ValueError, AttributeError, TypeError):
        pass
    raise ValueError('Use a hosted Greenhouse job URL (board/company/jobs/job-number).')


def job_identity(value):
    url = urlsplit(greenhouse_url(value))
    region = 'eu' if '.eu.' in url.hostname else 'global'
    if url.path == '/embed/job_app':
        query = parse_qs(url.query)
        return region, query['for'][0], query['token'][0]
    parts = url.path.strip('/').split('/')
    return region, parts[0], parts[2]


def validate_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError('Applicant profile must be a JSON object.')
    result = {}
    for key in PROFILE_FIELDS:
        value = profile.get(key, '')
        if not isinstance(value, str) or len(value) > 1000 or '\n' in value:
            raise ValueError(f'Invalid {PROFILE_FIELDS[key]}.')
        result[key] = value.strip()
    answers = profile.get('answers', {})
    if (not isinstance(answers, dict) or len(answers) > 100
            or any(not isinstance(q, str) or not q.strip() or len(q) > 1000
                   or not isinstance(a, str) or not a.strip() or len(a) > 5000
                   for q, a in answers.items())):
        raise ValueError('Saved answers must be a JSON object of question: answer strings (up to 100).')
    if any(MANUAL_ONLY.search(q) for q in answers):
        raise ValueError('Leave certifications, attestations, and signatures for manual review.')
    result['answers'] = answers
    return result


def load_profile():
    if not PROFILE_PATH.exists():
        return validate_profile({})
    return validate_profile(json.loads(PROFILE_PATH.read_text()))


def save_profile(profile):
    temporary = PROFILE_PATH.with_suffix('.json.tmp')
    temporary.touch(mode=0o600, exist_ok=True)
    temporary.chmod(0o600)
    temporary.write_text(json.dumps(validate_profile(profile), indent=2) + '\n')
    temporary.replace(PROFILE_PATH)


def normalized(text):
    return ' '.join(re.sub(r'[^\w\s]', ' ', text.casefold()).split())


# Read metadata only. All writes use Playwright's native input actions below.
FIELD_INFO = """el => ({
  id: el.id, type: el.type || '', tag: el.tagName.toLowerCase(),
  label: (el.type === 'checkbox' && (el.getAttribute('description') ||
    el.closest('fieldset')?.querySelector('legend')?.textContent)) || el.getAttribute('aria-label') ||
    (el.getAttribute('aria-labelledby') || '').split(/\\s+/).map(id =>
      document.getElementById(id)?.textContent || '').join(' ').trim() ||
    Array.from(el.labels || []).map(l => l.textContent).join(' ').trim() ||
    el.getAttribute('description') || el.name || el.id,
  required: el.required || el.getAttribute('aria-required') === 'true',
  role: el.getAttribute('role'), hidden: el.getAttribute('aria-hidden') === 'true',
  value: el.value, checked: el.checked,
  checkboxGroupSize: Math.max(
    el.closest('fieldset')?.querySelectorAll('input[type="checkbox"]').length || 1,
    el.name && el.form ? Array.from(el.form.elements).filter(other =>
      other.type === 'checkbox' && other.name === el.name).length : 1),
  selected: el.closest('.select__container')?.querySelector('[class*="single-value"]')?.textContent
})"""


def application_frame(page, timeout=15000, expected_url=None):
    """Only fill a verified Greenhouse frame, including old embed forms."""
    from playwright.sync_api import TimeoutError
    page.wait_for_timeout(500)
    for frame in page.frames:
        try:
            greenhouse_url(frame.url)
            if expected_url and job_identity(frame.url) != job_identity(expected_url):
                continue
        except ValueError:
            continue
        try:
            frame.locator('#first_name').wait_for(state='visible', timeout=timeout)
            return frame
        except TimeoutError:
            continue
    raise ValueError('No supported Greenhouse form found. Check the browser for a closed job, login, or CAPTCHA.')


def fill_form(frame, profile, documents):
    """Best effort; return a report without inventing facts or navigating steps."""
    from playwright.sync_api import Error
    report = {'filled': [], 'attached': [], 'attention': []}
    form = frame.locator('form').filter(has=frame.locator('#first_name'))
    if form.count() != 1:
        raise ValueError('Could not identify a single application form. Complete it manually in the browser.')
    # Upload first; allow resume parsing to settle before contact fields overwrite it.
    for kind, path in documents.items():
        upload = form.locator(f'input[type="file"]#{kind}')
        if upload.count() != 1:
            report['attention'].append(f'Attach {kind.replace("_", " ")} manually: upload control unavailable.')
            continue
        try:
            upload.set_input_files(str(path), timeout=5000)
            frame.wait_for_timeout(1500)
            if upload.evaluate('(el) => el.files.length') != 1:
                raise ValueError('Upload not retained')
            report['attached'].append(Path(path).name)
        except (Error, ValueError, OSError):
            report['attention'].append(f'Check {kind.replace("_", " ")} attachment in the browser.')
    answers = {normalized(q): a for q, a in profile['answers'].items()}
    for control in form.locator('input, select, textarea').all():
        label = 'unknown'
        try:
            info = control.evaluate(FIELD_INFO)
            label = info['label'].strip().rstrip('*').strip()
            kind = info['type']
            if kind in ('file', 'hidden', 'submit', 'button', 'reset') or info['hidden'] or not control.is_visible():
                continue
            if control.is_disabled():
                continue
            # Sensitive answers must come from the user's exact saved question.
            # Multi-option checkbox groups and radio groups still need manual review.
            if (MANUAL_ONLY.search(label) or kind == 'radio'
                    or (kind == 'checkbox' and (info['checkboxGroupSize'] != 1
                        or normalized(label) in ('acknowledge', 'agree', 'i agree', 'yes', 'no')))):
                if info['required']:
                    report['attention'].append(f'Review: {label}')
                continue
            key = ALIASES.get(normalized(label)) if kind != 'checkbox' else None
            value = profile.get(key, '') if key else answers.get(normalized(label), '')
            if value:
                if kind == 'checkbox':
                    approved = normalized(value)
                    if approved not in ('acknowledge', 'yes', 'true', 'no', 'false'):
                        raise ValueError('Checkbox answer must explicitly approve or decline.')
                    checked = approved in ('acknowledge', 'yes', 'true')
                    control.set_checked(checked, timeout=2000)
                    if control.is_checked() != checked:
                        raise ValueError('Checkbox state mismatch')
                    if info['required'] and not checked:
                        report['attention'].append(f'Review: {label}')
                elif info['tag'] == 'select':
                    control.select_option(label=value, timeout=2000)
                    if control.locator('option:checked').inner_text().strip() != value:
                        raise ValueError('Selection mismatch')
                elif info['role'] == 'combobox':
                    # React-select and location widgets: pick one exact visible option only.
                    control.fill(value, timeout=2000)
                    option = frame.get_by_role('option', name=value, exact=True)
                    option.wait_for(state='visible', timeout=3000)
                    if option.count() != 1:
                        raise ValueError('Ambiguous option')
                    option.click(timeout=2000)
                    selection = control.evaluate(FIELD_INFO)
                    if (control.get_attribute('aria-expanded') == 'true'
                            or normalized(selection['selected'] or selection['value']) != normalized(value)):
                        raise ValueError('Selection did not persist')
                elif kind in ('text', 'email', 'tel', 'url', 'number') or info['tag'] == 'textarea':
                    control.fill(value, timeout=2000)
                    if control.input_value() != value:
                        raise ValueError('Field value mismatch')
                else:
                    report['attention'].append(f'Complete manually: {label}')
                    continue
                report['filled'].append(label)
            elif info['required'] and (not info['checked'] if kind == 'checkbox'
                                       else not (info['value'] or info['selected'])):
                report['attention'].append(f'Answer required: {label}')
        except (Error, ValueError):
            report['attention'].append(f'Check field: {label}')
    report['attention'] = list(dict.fromkeys(report['attention']))
    report['attention'].append('Review every field and attachment in the browser, including resume parsing, optional questions, and declarations. Submit manually when ready.')
    return report
