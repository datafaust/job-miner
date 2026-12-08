"""Collect WWR RSS matches without browsers or AI, optionally into an isolated DB."""

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from job_tools import job_history
from job_tools.relevance import load_related_keys
from job_tools.wwr import fetch_wwr_jobs, preferred_engagement, save_wwr_job, wwr_candidates


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keywords", action="append", help="Role query; repeatable (default: all configured roles)")
    parser.add_argument("--db", type=Path, default=job_history.HISTORY_DB_PATH)
    parser.add_argument("--output-dir", type=Path, default=Path("jobs"))
    args = parser.parse_args(argv)
    job_history.HISTORY_DB_PATH = args.db.resolve()
    output = args.output_dir.resolve()
    cache = output / "wwr.rss"
    jobs = fetch_wwr_jobs(cache_path=cache)
    matches = {}
    for query in args.keywords or load_related_keys():
        for match in wwr_candidates(jobs, query):
            matches.setdefault(job_history.job_key(match["link"]), match["job"])
    selected = sorted(matches.values(), key=preferred_engagement, reverse=True)
    for job in selected:
        save_wwr_job(job, output_dir=output)
    print(json.dumps({
        "total_postings": len(ET.parse(cache).findall("./channel/item")),
        "normalized_postings": len(jobs),
        "relevant_unprocessed_opportunities": len(selected),
        "explicit_contract_freelance": sum(
            (job.get("employment_type") or "").casefold() in {"contract", "freelance"} for job in jobs),
        "relevant_preferred_engagements": sum(preferred_engagement(job) for job in selected),
        "missing_metadata": {field: sum(not job.get(field) for job in jobs) for field in (
            "company_name", "publication_date", "category", "candidate_required_location", "employment_type", "salary")},
        "representative_postings": [{key: job.get(key) for key in (
            "title", "company_name", "url", "employment_type", "candidate_required_location", "salary")}
            for job in selected[:5]],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
