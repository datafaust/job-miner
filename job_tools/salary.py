"""Conservative, source-backed salary extraction and missing-salary backfill.

Run ``python -m job_tools.salary`` to preview; add ``--apply`` to save.
"""
import argparse
import json
import re

from job_tools import job_history

CURRENCY_CODE = r'(?:USD|CAD|AUD|GBP|EUR)'
MONEY = rf'(?:{CURRENCY_CODE}|US\$|CA\$|A\$|[$£€])'
NUMBER = r'\d+(?:,\d{3})*(?:\.\d+)?[kK]?'
# UTF-8 en/em dashes sometimes arrive decoded as Latin-1 or Windows-1252.
# Match those exact sequences only between amounts; retain original evidence.
MISDECODED_DASH = r'\u00e2(?:\u0080[\u0093\u0094]|\u20ac[\u201c\u201d])'
RANGE_SEPARATOR = rf'(?:-|–|—|to|{MISDECODED_DASH})'


# Some pay bands annotate their endpoints, e.g. Twilio's tier minimum/midpoint.
# Restrict these labels rather than allowing arbitrary parenthetical prose.
AMOUNT_NOTE = r'\s*\((?:Developing Minimum|Minimum|Mid(?:point)?|Maximum)(?: for Tier \d+)?\)'


def _range_numbers(value):
    # Tier identifiers are labels, not monetary amounts.
    return re.findall(NUMBER, re.sub(AMOUNT_NOTE, '', value, flags=re.I))


def _range_pattern(amount):
    amount = rf'{amount}(?:{AMOUNT_NOTE})?'
    # Require an explicit currency before the range or a currency code after it.
    # The suffix form must not start partway through a signed/decimal amount.
    return (rf'(?<![\w,])(?:{MONEY}\s*{amount}\s*{RANGE_SEPARATOR}\s*(?:{MONEY}\s*)?{amount}'
            rf'|(?<![-+.$£€]){amount}\s*{RANGE_SEPARATOR}\s*{amount}\s*{CURRENCY_CODE}\b)(?![\w,])')


RANGE = re.compile(_range_pattern(NUMBER), re.I)
SINGLE = re.compile(rf'{MONEY}\s*{NUMBER}\s*(?:(?:/|per\s+)(?:hour|hr|year|yr|month|week)|annually|hourly)\b', re.I)
PAY = re.compile(r'\b(?:salary|salaries|compensation|base pay|pay ranges?|pay rate|annual pay|hourly pay|hourly range|retainer|wage)\b', re.I)
NON_PAY = re.compile(r'\b(?:bonus|equity|stock|stipend|budget|reimbursement|allowance|revenue|funding|insurance|401k|401\(k\))\b', re.I)
APPLICANT_PAY_LABEL = re.compile(r'(?:US|U\.S\.|United States)[ -]+based applicants only\s*:?', re.I)
ZONE_LABEL = re.compile(r'Zone\s+(?:[A-Z]|\d+)\s*:?', re.I)


def _standalone_range(text):
    match = RANGE.match(text)
    return bool(match and re.fullmatch(rf'(?:\s*{CURRENCY_CODE})?\.?', text[match.end():], re.I))


def _join_zone_pay_blocks(chunks):
    """Keep zone labels attached across a bounded salary-disclosure block."""
    chunks = list(chunks)
    for index, chunk in enumerate(chunks):
        if not re.fullmatch(r'The base salary range for this (?:role|position) is listed below\.', chunk.strip(), re.I):
            continue
        cursor = index + 1
        # These disclosures describe salary setting and other rewards, not
        # the amounts below. Do not carry context through arbitrary benefits.
        for _ in range(3):
            if cursor >= len(chunks):
                break
            prose = chunks[cursor].strip()
            if len(prose) > 400 or not re.fullmatch(
                r'(?:The starting salary will be determined based on .+|'
                r'In addition to base salary, our total rewards components include .+|'
                r'You can learn more about how we align pay with local labor markets in our Geographic Pay Zone Philosophy)\.',
                prose, re.I) or RANGE.search(prose) or SINGLE.search(prose):
                break
            cursor += 1
        for _ in range(8):
            if cursor + 1 >= len(chunks) or not ZONE_LABEL.fullmatch(chunks[cursor].strip()):
                break
            amount = chunks[cursor + 1].strip()
            if not _standalone_range(amount):
                break
            chunks[cursor + 1] = ' '.join((chunk.strip(), chunks[cursor].strip(), amount))
            cursor += 2
    return chunks


def _join_applicant_pay_blocks(chunks):
    """Connect a standalone applicant pay band to a nearby salary disclosure.

    Pinterest places equity eligibility, salary factors and a benefits link
    between its disclosure and US applicant band. Allow only those bridges,
    with a bounded lookback; never carry context across arbitrary prose.
    """
    chunks = list(chunks)
    for index, chunk in enumerate(chunks[:-1]):
        if not APPLICANT_PAY_LABEL.fullmatch(chunk.strip()):
            continue
        amount = chunks[index + 1].strip()
        # Require the next line to contain just a currency-qualified pay band.
        if not _standalone_range(amount):
            continue
        for prior in reversed(chunks[max(0, index - 6):index]):
            prior = prior.strip()
            if len(prior) > 400 or RANGE.search(prior) or SINGLE.search(prior):
                break
            if re.search(r'\b(?:base salary|salary range|base pay range)\b', prior, re.I) and not NON_PAY.search(prior):
                chunks[index + 1] = ' '.join((prior, chunk.strip(), amount))
                break
            salary_factors = PAY.search(prior) and not NON_PAY.search(prior)
            equity_eligibility = re.fullmatch(r'Th(?:e|is) (?:position|role) is (?:also )?eligible for equity\.', prior, re.I)
            benefits_link = re.fullmatch(r'Information regarding .{0,300}\bbenefits\b.{0,100}can be found here\.', prior, re.I)
            if not (salary_factors or equity_eligibility or benefits_link):
                break
    return chunks


def extract_salary(text):
    """Return salary and exact source excerpts, or None when uncertain.

    Preserve regional ranges and pay periods in their original context. Never
    annualize, infer currency, or select one regional range over another.
    """
    # Normalize whitespace only; retain wording, currency and regional labels.
    text = re.sub(r'[^\S\n]+', ' ', text)
    chunks = re.split(r'\n+|(?<=[.!?])\s+(?=[A-Z])', text)
    chunks = _join_applicant_pay_blocks(chunks)
    chunks = _join_zone_pay_blocks(chunks)
    # A compensation heading may introduce several location/range pairs.
    # Carry it only through short labels and amount lines, never across prose
    # or a benefits heading.
    expanded = []
    heading = ''
    label = ''
    remaining = 0
    for chunk in chunks:
        chunk = chunk.strip()
        has_amount = RANGE.search(chunk) or SINGLE.search(chunk)
        if PAY.search(chunk) and not has_amount and len(chunk) < 150 and chunk.endswith((':', '.')) and not NON_PAY.search(chunk):
            heading, label, remaining = chunk, '', 8
        elif heading and remaining and has_amount:
            expanded.append(' '.join(part for part in (heading, label, chunk) if part))
            label = ''
            remaining -= 1
            continue
        elif heading and remaining and len(chunk) < 100 and chunk.endswith(':') and not NON_PAY.search(chunk):
            label = chunk
            remaining -= 1
        else:
            heading, label, remaining = '', '', 0
        expanded.append(chunk)
    chunks = expanded
    evidence = []
    previous = ''
    for chunk in chunks:
        chunk = chunk.strip()
        matches = list(RANGE.finditer(chunk)) + list(SINGLE.finditer(chunk))
        if not matches or len(chunk) > 1200:
            previous = chunk
            continue
        # Reject malformed or placeholder amounts for the whole excerpt, so a
        # valid-looking upper endpoint cannot rescue an invalid range.
        amounts = [amount for match in matches for amount in _range_numbers(match.group())]
        if any(float(amount.rstrip('kK').replace(',', '')) < 5 or
               (amount[-1:] in {'k', 'K'} and float(amount[:-1].replace(',', '')) > 1000)
               for amount in amounts):
            previous = chunk
            continue
        heading = previous if (len(previous) < 150 and PAY.search(previous) and not NON_PAY.search(previous)
            and not RANGE.search(previous) and not SINGLE.search(previous)
            and not chunk.startswith(previous)) else ''
        context = (heading + ' ' + chunk).strip()
        accepted = False
        for match in matches:
            before = chunk[max(0, match.start() - 100):match.start()]
            # A nearby benefit label takes precedence over an earlier salary label.
            pay = list(PAY.finditer(before))
            other = list(NON_PAY.finditer(before))
            if other and (not pay or other[-1].end() > pay[-1].end()):
                continue
            if PAY.search(context):
                accepted = True
        if accepted and context not in evidence:
            evidence.append(context)
        previous = chunk
    if not evidence:
        return None
    # Store source wording rather than stripping away location/period qualifiers.
    return {'salary_range': ' | '.join(evidence), 'evidence': evidence}


def backfill(*, apply=False):
    """Only update existing fact rows with blank salary; never reparse other facts."""
    from job_tools.resume_inputs import load_saved_posting
    with job_history._database() as connection:
        rows = connection.execute("""SELECT p.job_key FROM prospective_jobs p
            JOIN processed_jobs h USING (job_key)
            WHERE NULLIF(TRIM(p.salary_range), '') IS NULL ORDER BY p.job_key""").fetchall()
    counts = dict(scanned=len(rows), found=0, updated=0, unresolved=0, errors=0)
    for (key,) in rows:
        try:
            result = extract_salary(load_saved_posting(key)['posting_text'])
        except (OSError, ValueError, KeyError, UnicodeError) as error:
            counts['errors'] += 1
            print(json.dumps({'job_key': key, 'error': str(error)}))
            continue
        if result is None:
            counts['unresolved'] += 1
            continue
        counts['found'] += 1
        if apply:
            with job_history._database() as connection:
                updated = connection.execute("""UPDATE prospective_jobs SET salary_range = ?
                    WHERE job_key = ? AND NULLIF(TRIM(salary_range), '') IS NULL""",
                    (result['salary_range'], key)).rowcount
                counts['updated'] += updated
        print(json.dumps({'job_key': key, **result}, ensure_ascii=False))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Save missing salaries (default: preview only).')
    args = parser.parse_args()
    print(json.dumps({'summary': backfill(apply=args.apply)}))


# Display formatting is separate from extraction: saved evidence stays intact.
_PERIOD = r'(?:\s*(?:/\s*|per\s+)(?:year|yr|hour|hr|month|week)|\s+(?:annually|hourly))'
_DISPLAY_RANGE = re.compile(_range_pattern(rf'{NUMBER}(?:{_PERIOD})?'), re.I)
_NY = re.compile(r'\b(?:New York(?: City)?|NYC|NY)\b', re.I)
_NYC = re.compile(r'\b(?:New York City|NYC|Manhattan|Brooklyn|Queens|Bronx|Staten Island)\b', re.I)
_US = re.compile(r'\b(?:US|USA|United States|U\.S\.|US-wide)\b', re.I)
_FOREIGN = re.compile(r'\b(?:Canada|Canadian|CAD|EUR|GBP|AUD|UK|United Kingdom|Europe|Germany|France|Australia|India)\b|[£€]', re.I)
_REGION = re.compile(r'\b(?:CA|California|WA|Washington|NJ|New Jersey|CT|Connecticut|Denver|Colorado|San Francisco|Seattle|Los Angeles|NYC|NY|New York|US|USA|United States|Canada|Canadian|Toronto|Zone\s+(?:[A-Z]|\d+))\b', re.I)
_OTHER_REGIONS = (
    r'\b(?:Alabama|Alaska|Arizona|Arkansas|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|'
    r'Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|'
    r'Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Mexico|North Carolina|'
    r'North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|'
    r'Tennessee|Texas|Utah|Vermont|Virginia|West Virginia|Wisconsin|Wyoming|Boston|Chicago|'
    r'Austin|Dallas|Atlanta|Philadelphia)\b|'
    # Case-sensitive state abbreviations avoid treating prose such as "in" as a state.
    r'\b(?-i:AL|AK|AZ|AR|CO|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|'
    r'MT|NE|NV|NH|NM|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WV|WI|WY|DC)\b'
)
_REGION = re.compile(_REGION.pattern + '|' + _OTHER_REGIONS, re.I)
_EXCLUSION = re.compile(r'\b(?:outside(?: of)?|excluding|except|not including)\b', re.I)


def _included_location(pattern, region):
    """Check each location's own clause, including parenthetical exclusions."""
    for match in pattern.finditer(region):
        prefix = re.split(r'[,;:]|\band\b|\bor\b', region[:match.start()], flags=re.I)[-1]
        if _EXCLUSION.search(prefix) or re.search(r'\b(?:upstate|rest of)\b', prefix, re.I):
            continue
        qualifier = re.match(
            r'\s*(?:\([^)]*\)|(?:outside(?: of)?|excluding|except|not including)\s+(?:the\s+)?(?:NYC|New York City)\b)',
            region[match.end():], re.I)
        if qualifier and _EXCLUSION.search(qualifier.group()) and (
            _NY.search(qualifier.group()) or _NYC.search(qualifier.group())
        ):
            continue
        return True
    return False


def _nyc_salary_rank(region):
    if _included_location(_NYC, region):
        return 9
    if _included_location(_NY, region):
        return 8
    # National bands excluding NYC/NY do not apply to this applicant.
    excludes_ny = any(_EXCLUSION.search(clause) and (_NY.search(clause) or _NYC.search(clause))
                      for clause in re.split(r'[,;]', region))
    national = re.search(r'\b(?:national|nationwide|US-wide)\b|United States,?\s+including\b', region, re.I)
    if (national or (_US.search(region) and not _REGION.search(_US.sub('', region)))) and not excludes_ny:
        return 7
    if not (_REGION.search(region) or _NYC.search(region)):
        return 6
    # Nearby bands are references only, never presented as applicable NYC pay.
    if _NY.search(region) and re.search(r'\b(?:upstate|rest of|outside.*(?:NYC|New York City))\b', region, re.I):
        return 5
    for rank, pattern in ((4, r'\b(?:NJ|New Jersey)\b'), (3, r'\b(?:CT|Connecticut)\b'), (2, r'\b(?:PA|Pennsylvania)\b')):
        if _included_location(re.compile(pattern, re.I), region):
            return rank
    return 0


def format_salary(value, company=None):
    """Compact salary display for an NYC applicant.

    Prefer NYC, then NY, national, and unqualified bands. Nearby regional
    references retain their labels; unrelated regions are not NYC salary.
    Unknown units and currencies stay unknown.
    """
    if not value or not value.strip():
        return '—'
    # Repair display punctuation before currency detection: a misdecoded dash
    # can contain a euro sign even when the salary is explicitly in USD.
    value = re.sub(MISDECODED_DASH, '–', value)
    candidates = []
    for part in re.split(r'\s*\|\s*|\n+|;\s*', value):
        matches = list(_DISPLAY_RANGE.finditer(part))
        if not matches:
            matches = list(SINGLE.finditer(part))
        for index, match in enumerate(matches):
            before = part[matches[index - 1].end() if index else 0:match.start()].strip(' ,.')
            after = part[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(part)].strip(' ,.')
            # A suffix such as "per year in Denver" belongs to this amount;
            # a following "US base pay range:" heading belongs to the next.
            suffix_region = re.search(r'^(?:(?:USD|CAD)\b[ .]*)?(?:per\s+(?:year|hour|month)\s+)?(?:in|for)\s+(.+)', after, re.I)
            region = suffix_region.group(1).strip(' ,.') if suffix_region else before
            region = re.sub(r'\s*(?:and|,)?\s*(?:the )?(?:base )?(?:salary|pay|compensation)\s*(?:range)?.*$', '', region, flags=re.I) if not _REGION.search(region) else region
            currency_text = match.group() + ' ' + after[:10]
            if _FOREIGN.search(region + ' ' + currency_text):
                continue
            zone = re.search(r'\bZone\s+([A-Z]|\d+)\b', region, re.I)
            # Toast's published policy assigns NYC to Zone A. Never apply this
            # employer-specific mapping to another company's zone names.
            # Verified 2026-12-08: https://careers.toasttab.com/us-pay-zones
            toast_nyc = (company or '').strip().casefold() == 'toast' and zone and zone.group(1).upper() == 'A'
            rank = 9 if toast_nyc else _nyc_salary_rank(region)
            numbers = _range_numbers(match.group())
            def number(raw):
                from decimal import Decimal
                amount = Decimal(raw.rstrip('kK').replace(',', ''))
                if raw[-1:] in {'k', 'K'}:
                    amount *= 1000
                return f'{amount:,.0f}' if amount == amount.to_integral() else f'{amount:,.2f}'
            symbol = '€' if '€' in match.group() else '£' if '£' in match.group() else '$'
            compact = '–'.join(symbol + number(n) for n in numbers)
            currency = re.search(r'\b(?:USD|CAD|AUD|GBP|EUR)\b', match.group() + ' ' + after[:10], re.I)
            if currency:
                compact += ' ' + currency.group().upper()
            unit_text = match.group() + ' ' + (before if len(matches) == 1 else '') + ' ' + after[:35]
            unit = re.search(r'(?:/\s*|per\s+)(year|yr|hour|hr|month|week)\b|\b(annual(?:ly)?|hourly)\b', unit_text, re.I)
            if unit:
                raw_unit = (unit.group(1) or unit.group(2)).lower()
                compact += '/' + {'yr': 'year', 'hr': 'hour', 'annual': 'year', 'annually': 'year', 'hourly': 'hour'}.get(raw_unit, raw_unit)
            if toast_nyc:
                compact += ' (NYC; Zone A)'
            if 2 <= rank <= 5:
                label = {5: 'New York outside NYC', 4: 'New Jersey', 3: 'Connecticut', 2: 'Pennsylvania'}[rank]
                compact += f' ({label}; nearby reference, NYC pay not listed)'
            if re.search(r'Adzuna estimate', part, re.I):
                compact += ' (Adzuna estimate)'
            if re.search(r'\b(?:on target|on-target|OTE|total compensation)\b', part, re.I):
                compact += ' (total compensation)'
            candidates.append((rank, compact))
    if not candidates:
        return 'No US salary listed' if _FOREIGN.search(value) else value.strip()
    best = max(rank for rank, _ in candidates)
    if best == 0:
        return 'No NYC salary listed'
    return ' | '.join(dict.fromkeys(text for rank, text in candidates if rank == best))


if __name__ == '__main__':
    main()
