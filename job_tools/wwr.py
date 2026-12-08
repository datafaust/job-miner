"""We Work Remotely's public RSS feed; no individual posting requests."""

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from job_miner.paths import PROJECT_DIR
from job_tools.greenhouse import _description_text
from job_tools.job_history import filter_unprocessed, is_processed, job_key, record_processed
from job_tools.prospects import extract_and_save
from job_tools.relevance import is_relevant, role_profile, title_strength
from job_tools.salary import extract_salary
from job_tools.workflow_config import LIMITS

FEED_URL = "https://weworkremotely.com/remote-jobs.rss"
CACHE_PATH = PROJECT_DIR / "generated_search_requests" / "wwr.rss"
REFRESH_SECONDS = 6 * 60 * 60
MAX_FEED_BYTES = 5_000_000
PREFERRED_TYPES = re.compile(r"\b(?:contract|freelance|consulting|fractional|part[ -]time)\b", re.I)


def canonical_url(value):
    parsed = urlsplit(value or "")
    if (parsed.scheme not in {"http", "https"}
            or parsed.hostname not in {"weworkremotely.com", "www.weworkremotely.com"}
            or not re.fullmatch(r"/remote-jobs/[^/]+/?", parsed.path)):
        raise ValueError("WWR posting has no valid original URL")
    return urlunsplit(("https", "weworkremotely.com", parsed.path.rstrip("/"), "", ""))


def parse_wwr_feed(payload):
    """Normalize RSS items, keeping each original item (including extensions)."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as error:
        raise ValueError("WWR returned malformed XML") from error
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("WWR returned an invalid RSS feed")
    jobs = []
    for item in channel.findall("item"):
        def field(name):
            return (item.findtext(name) or "").strip()

        try:
            url = canonical_url(field("link") or field("guid"))
        except ValueError:
            continue
        company, separator, title = field("title").partition(": ")
        if not separator:
            title, company = company, ""
        description = field("description")
        if not title.strip() or not _description_text(description).strip():
            continue
        published = None
        if field("pubDate"):
            try:
                published = parsedate_to_datetime(field("pubDate")).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
        salary = extract_salary(_description_text(description))
        jobs.append({
            "id": field("guid") or url,
            "title": title.strip(), "company_name": company.strip() or None,
            "description": description, "url": url,
            "publication_date": published,
            "category": "; ".join(c.text.strip() for c in item.findall("category") if c.text and c.text.strip()) or None,
            "candidate_required_location": field("region") or "; ".join(
                value for value in (field("state"), field("country")) if value) or None,
            "employment_type": field("type") or None,
            "salary": salary["salary_range"] if salary else None,
            "_job_miner_source": "wwr",
            "_rss_item": ET.tostring(item, encoding="unicode"),
        })
    return jobs


def fetch_wwr_jobs(timeout=25, cache_path=CACHE_PATH):
    """One bounded request, reusing a fresh on-disk feed across nightly searches.

    Failures propagate to the workflow, leaving the last good cache untouched.
    A missing item in this limited feed is never evidence of a closed posting.
    """
    path = Path(cache_path) if cache_path is not None else None
    if path and path.exists() and time.time() - path.stat().st_mtime < REFRESH_SECONDS:
        payload = path.read_bytes()
        if len(payload) <= MAX_FEED_BYTES:
            try:
                return parse_wwr_feed(payload)
            except ValueError:
                pass
    request = Request(FEED_URL, headers={"User-Agent": "JobMiner/1.0 (RSS reader)"})
    with urlopen(request, timeout=timeout) as response:
        payload = response.read(MAX_FEED_BYTES + 1)
    if len(payload) > MAX_FEED_BYTES:
        raise ValueError("WWR RSS feed exceeds the size limit")
    jobs = parse_wwr_feed(payload)
    if path:
        # A cache failure must not discard a successful feed request.
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        except OSError as error:
            print(f"WWR cache write failed: {error}")
    print(f"We Work Remotely fetch succeeded: found {len(jobs)} usable jobs.")
    return jobs


def preferred_engagement(job):
    """Use explicit type or title labels, never incidental description mentions."""
    return bool(PREFERRED_TYPES.search(job.get("employment_type") or "")
                or PREFERRED_TYPES.search(job.get("title") or ""))


def wwr_candidates(jobs, query):
    """Reuse role checks and history; prefer explicit consulting engagements."""
    terms = set(re.findall(r"[a-z0-9]+", query.casefold())) - {
        "a", "an", "and", "at", "for", "in", "job", "jobs", "of", "or", "the", "to", "with",
        "looking", "work", "role", "position", "full", "time", "remote",
    }
    if not terms:
        return []
    configured = role_profile(query) is not None
    ranked = []
    for index, job in enumerate(jobs):
        title, description = job["title"], _description_text(job["description"])
        if not is_relevant(query, title, description):
            continue
        title_matches = len(terms & set(re.findall(r"[a-z0-9]+", title.casefold())))
        context = " ".join((job.get("category") or "", description))
        other_matches = len(terms & set(re.findall(r"[a-z0-9]+", context.casefold())))
        if not configured and not title_matches and not other_matches:
            continue
        candidate = {"text": f"{title}\n{job.get('company_name') or ''}\nWe Work Remotely",
                     "link": job["url"], "job": job}
        ranked.append((preferred_engagement(job),
                       title_strength(query, title) if configured else title_matches,
                       other_matches, -index, candidate))
    ranked.sort(reverse=True)
    return filter_unprocessed([item[-1] for item in ranked])[:LIMITS.wwr_jobs_per_run]


def save_wwr_job(job, output_dir="jobs"):
    """Persist original RSS and normalized fields using existing JSON storage."""
    url = canonical_url(job["url"])
    if is_processed(url):
        raise ValueError("This We Work Remotely job was already processed")
    from job_tools.resume_inputs import _json_posting
    _, _, _, text = _json_posting(job)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stable_id = hashlib.sha256(job_key(url).encode()).hexdigest()[:24]
    file_path = directory / f"JOB_wwr_{stable_id}.json"
    file_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    record_processed(url, str(file_path))
    extract_and_save(url, str(file_path))
    return text
