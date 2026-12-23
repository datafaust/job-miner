"""Fetch, match, and save public SmartRecruiters postings."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit


from job_tools.board_http import get_board
from job_tools.greenhouse import _description_text
from job_tools.job_history import filter_unprocessed, is_processed, job_key, record_processed
from job_tools.location import greenhouse_matches_location
from job_tools.prospects import extract_and_save
from job_tools.relevance import is_relevant, role_profile, title_strength
from job_tools.workflow_config import LIMITS
from job_miner.paths import PROJECT_DIR

BOARD_CONFIG_PATH = PROJECT_DIR / "config" / "smartrecruiters_boards.json"
MAX_SMARTRECRUITERS_SUMMARIES = LIMITS.smartrecruiters_jobs_per_run
USER_AGENT = "JobMiner/1.0 (personal job search)"
STOP_WORDS = {"a", "an", "and", "at", "for", "in", "job", "jobs", "of", "or",
              "the", "to", "with", "looking", "work", "role", "position", "full", "time"}


def _valid_board(board):
    return isinstance(board, str) and re.fullmatch(r"[A-Za-z0-9_-]+", board)


def load_smartrecruiters_boards(path=BOARD_CONFIG_PATH):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    config = "\n".join(line for line in lines if not line.lstrip().startswith("//"))
    boards = json.loads(re.sub(r",(?=\s*])", "", config))
    if not isinstance(boards, list):
        raise ValueError("SmartRecruiters board config must be a list")
    seen = set()
    for entry in boards:
        if not isinstance(entry, dict) or not isinstance(entry.get("company"), str) or not entry["company"].strip():
            raise ValueError("Each SmartRecruiters board needs a company name")
        board = entry.get("board")
        if not _valid_board(board):
            raise ValueError("Each SmartRecruiters board needs a valid board slug")
        if board.casefold() in seen:
            raise ValueError(f"Duplicate SmartRecruiters board: {board}")
        seen.add(board.casefold())
    return boards


def _public(job):
    return job.get("active") is not False and job.get("visibility", "PUBLIC") == "PUBLIC"


def fetch_smartrecruiters_jobs(board, timeout=30, *, location=None, include_details=True):
    """Read every list page, then retrieve full descriptions for the chosen location.

    Availability uses only a complete, unfiltered list. Audits can skip details.
    """
    if not _valid_board(board):
        raise ValueError("SmartRecruiters board must be a valid board slug")
    base = f"https://api.smartrecruiters.com/v1/companies/{board}/postings"
    jobs, seen, offset = [], set(), 0
    while True:
        response = get_board(base, params={"offset": offset, "limit": 100},
                             headers={"User-Agent": USER_AGENT}, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        page = data.get("content") if isinstance(data, dict) else None
        total = data.get("totalFound") if isinstance(data, dict) else None
        if (not isinstance(page, list) or isinstance(total, bool) or not isinstance(total, int)
                or total < 0 or data.get("offset") != offset
                or any(not isinstance(job, dict) or not re.fullmatch(r"[0-9]+", str(job.get("id", ""))) for job in page)):
            raise ValueError("SmartRecruiters returned an invalid job feed")
        new = [job for job in page if str(job["id"]) not in seen]
        if offset < total and not new:
            raise ValueError("SmartRecruiters pagination made no progress")
        for job in new:
            identifier = str(job["id"])
            if identifier in seen:
                continue
            seen.add(identifier)
            # Stable canonical URL also works when the list omits postingUrl.
            job = dict(job, postingUrl=f"https://jobs.smartrecruiters.com/{board}/{identifier}")
            jobs.append(job)
        offset += len(page)
        if offset >= total:
            if len(seen) < total:
                raise ValueError("SmartRecruiters returned an incomplete job feed")
            break
    from job_tools.availability import observe_board
    observe_board("smartrecruiters", board.casefold(), [job["id"] for job in jobs if _public(job)])
    print(f"SmartRecruiters fetch succeeded for {board}: found {len(jobs)} jobs.")
    if not include_details:
        return jobs
    detailed = []
    for job in jobs:
        if not _public(job) or (location is not None and not _matches_location(job, location)):
            continue
        response = get_board(f"{base}/{job['id']}", headers={"User-Agent": USER_AGENT}, timeout=timeout)
        if response.status_code in {404, 410}:
            print(f"SmartRecruiters posting disappeared for {board}: {job['id']}")
            continue
        response.raise_for_status()
        detail = response.json()
        if not isinstance(detail, dict) or str(detail.get("id")) != str(job["id"]) or not isinstance(detail.get("jobAd"), dict):
            raise ValueError("SmartRecruiters returned an invalid job detail")
        detail = dict(job, **detail)
        detail["postingUrl"] = job["postingUrl"]
        if _public(detail):
            detailed.append(detail)
    return detailed


def _posting_url(job):
    url = job.get("postingUrl")
    parsed = urlsplit(url) if isinstance(url, str) else None
    if parsed and parsed.scheme == "https" and parsed.hostname == "jobs.smartrecruiters.com":
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 2 and _valid_board(parts[0]) and re.fullmatch(r"[0-9]+(?:-[^/]*)?", parts[1]):
            if parts[1].split("-", 1)[0] == str(job.get("id")):
                return url
    return None


def _description(job):
    ad = job.get("jobAd") or {}
    sections = ad.get("sections") if isinstance(ad, dict) else None
    if not isinstance(sections, dict):
        return ""
    parts = []
    for section in sections.values():
        if not isinstance(section, dict) or not isinstance(section.get("text"), str):
            continue
        text = _description_text(section["text"])
        if text:
            title = section.get("title")
            parts.append(f"{title.strip()}\n{text}" if isinstance(title, str) and title.strip() else text)
    return "\n\n".join(parts)


def _location(job):
    place = job.get("location") or {}
    if not isinstance(place, dict):
        return ""
    label = place.get("fullLocation") or ", ".join(str(place.get(field) or "") for field in ("city", "region", "country") if place.get(field))
    prefix = "Hybrid" if place.get("hybrid") is True else "Remote" if place.get("remote") is True else ""
    return f"{prefix} - {label}" if prefix and label else prefix or str(label)


def _matches_location(job, location):
    place = job.get("location") or {}
    if not isinstance(place, dict):
        return False
    country = str(place.get("country") or "").casefold()
    if country and country not in {"us", "usa", "united states", "united states of america"}:
        return False
    if location == "remote" and (place.get("remote") is not True or place.get("hybrid") is True):
        return False
    return greenhouse_matches_location({"location": {"name": _location(job)}}, location)


def smartrecruiters_candidates(jobs, query, company, location=None):
    terms = set(re.findall(r"[a-z0-9]+", query.casefold())) - STOP_WORDS
    if not terms:
        return []
    configured = role_profile(query) is not None
    role_terms = terms - {"remote", "hybrid", "onsite", "on", "site"}
    title_ranked, description_ranked = [], []
    for index, job in enumerate(jobs):
        if not isinstance(job, dict) or not _public(job):
            continue
        title, url, description = job.get("name"), _posting_url(job), _description(job)
        if not isinstance(title, str) or not title.strip() or not url or not description:
            continue
        if location is not None and not _matches_location(job, location):
            continue
        if not is_relevant(query, title, description):
            continue
        location_name = _location(job)
        context = " ".join([location_name, str(job.get("department") or ""), str(job.get("team") or "")])
        title_matches = len(terms & set(re.findall(r"[a-z0-9]+", title.casefold())))
        context_matches = len(terms & set(re.findall(r"[a-z0-9]+", context.casefold())))
        candidate = {"text": f"{title}\n{company}\n{location_name}", "link": url, "job": job}
        if configured:
            candidate["match_type"] = "title"
            title_ranked.append((10 * title_strength(query, title) + title_matches, -index, candidate))
        elif title_matches:
            candidate["match_type"] = "title"
            title_ranked.append((3 * title_matches + context_matches, -index, candidate))
        elif role_terms:
            description_matches = len(role_terms & set(re.findall(r"[a-z0-9]+", description.casefold())))
            if description_matches >= min(2, len(role_terms)):
                candidate["match_type"] = "description"
                description_ranked.append((3 * description_matches + context_matches, -index, candidate))
    title_ranked.sort(reverse=True)
    title_candidates = filter_unprocessed([item[-1] for item in title_ranked])[:MAX_SMARTRECRUITERS_SUMMARIES]
    if title_candidates:
        return title_candidates
    description_ranked.sort(reverse=True)
    return filter_unprocessed([item[-1] for item in description_ranked])[:MAX_SMARTRECRUITERS_SUMMARIES]


def save_smartrecruiters_job(job, board, company=None):
    if not _valid_board(board):
        raise ValueError("SmartRecruiters board must be a valid board slug")
    url = _posting_url(job)
    if not url or urlsplit(url).path.strip("/").split("/")[0].casefold() != board.casefold():
        raise ValueError("SmartRecruiters job has no valid source URL for this board")
    if not _public(job):
        raise ValueError("SmartRecruiters job is not public and active")
    if is_processed(url):
        raise ValueError("This SmartRecruiters job was already processed")
    title, description = str(job.get("name") or "").strip(), _description(job)
    if not title or not description:
        raise ValueError("SmartRecruiters job has no title or description")
    job_id = job_key(url).rsplit(":", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        raise ValueError("SmartRecruiters job has no valid ID")
    job_dir = Path("jobs")
    job_dir.mkdir(exist_ok=True)
    file_path = job_dir / f"JOB_smartrecruiters_{board}_{job_id}.json"
    saved_job = dict(job)
    if company:
        saved_job["_job_miner_company"] = company
    file_path.write_text(json.dumps(saved_job, ensure_ascii=False, indent=2), encoding="utf-8")
    record_processed(url, str(file_path))
    from job_tools.availability import record_check
    from job_tools.job_history import job_key as availability_key
    record_check(availability_key(url), "open", "Fetched from board feed")
    try:
        extract_and_save(url, str(file_path))
    except (OSError, ValueError, KeyError) as error:
        print(f"Could not extract prospective job fields for {url}: {error}")
    return (f"{title}\nLocation: {_location(job) or 'N/A'}\n"
            f"Published: {job.get('releasedDate') or 'N/A'}\n"
            f"Application URL: {job.get('applyUrl') or url}\nOriginal posting: {url}\n\n{description}")
