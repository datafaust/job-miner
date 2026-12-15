"""Find supported destinations among saved postings without opening a browser."""

from job_tools.application_forms import greenhouse_url, job_identity


def _label(value):
    # Keep meaningful punctuation and seniority; only normalize case/whitespace.
    return ' '.join((value or '').casefold().split())


def discover_greenhouse(job, saved_jobs):
    """Return (URL, explanation); require one exact employer/title match.

    saved_jobs is lazy so direct hosted URLs do not reload the saved job list.
    This suggests a destination for review, not a guarantee of availability.
    """
    try:
        return greenhouse_url(job.get('url', '')), 'Hosted Greenhouse URL from this posting.'
    except ValueError:
        pass

    company, title = _label(job.get('company')), _label(job.get('title'))
    if not company or not title:
        return '', 'No supported destination found. Enter the matching hosted Greenhouse URL.'
    matches = {}
    for candidate in saved_jobs():
        if (_label(candidate.get('company')) != company
                or _label(candidate.get('title')) != title
                or candidate.get('availability') == 'closed'):
            continue
        try:
            target = greenhouse_url(candidate.get('url', ''))
        except ValueError:
            continue
        matches.setdefault(job_identity(target), target)
    if len(matches) == 1:
        return next(iter(matches.values())), (
            'Found a saved Greenhouse posting with the same company and job title. '
            'Review the linked posting, including its location, before starting.')
    if matches:
        return '', ('Multiple saved Greenhouse postings match this company and job title. '
                    'Enter the URL for the correct posting.')
    return '', ('No matching saved Greenhouse posting found. This preparation tool supports '
                'Greenhouse forms; it has not detected Greenhouse for this posting. '
                'Enter the matching hosted Greenhouse URL if available.')
