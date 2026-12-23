"""Local browser for saved jobs and reviewed resume-selection requests."""

import argparse
import fcntl
import json
import math
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import requests
import yaml
from flask import Flask, jsonify, abort, redirect, render_template, request, send_file, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from job_tools import search_web_tasks as searches
from job_tools.location import normalize_search_location
from job_tools.frontend_location import excludes_new_york_location
from job_tools.job_archive import archive_closed_jobs, restore_job
from job_tools import job_history, search_runs
from job_tools.employment import employment_tags, LABELS as EMPLOYMENT_TYPES
from job_tools import manual_jobs
from job_tools import grade_web_tasks as grading
from job_tools import resume_web_tasks as tasks
from job_tools.resume_inputs import load_saved_posting
from job_tools.salary import format_salary
from job_miner.resumes.render import produce
from job_miner.paths import PROJECT_DIR
from job_tools import resume_models
from job_tools import cover_letters
from job_tools import application_forms
from job_tools.application_documents import outgoing_filename


PAGE_SIZE = 25
APPLICATION_TOKEN_MAX_AGE = 7 * 24 * 60 * 60


def _confirmation_secret(path):
    """Keep open forms valid across local server restarts and workers."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "r+b") as key_file:
        fcntl.flock(key_file, fcntl.LOCK_EX)
        secret = key_file.read()
        if not secret:
            secret = secrets.token_bytes(32)
            key_file.write(secret)
            key_file.flush()
        return secret


app = Flask(__name__, template_folder=str(PROJECT_DIR / "templates"),
            static_folder=str(PROJECT_DIR / "static"))
app.jinja_env.filters["salary_display"] = format_salary
app.jinja_env.globals["employment_types"] = EMPLOYMENT_TYPES

confirmation_signer = URLSafeTimedSerializer(
    _confirmation_secret(PROJECT_DIR / ".job_web_secret"), salt="resume-selection")


def _available_models():
    """Return installed Ollama text-generation models and a displayable error."""
    try:
        response = requests.get("http://127.0.0.1:11434/api/tags", timeout=3)
        response.raise_for_status()
        models = response.json().get("models", [])
        names = []
        for item in models:
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or not name:
                continue
            try:
                shown = requests.post(
                    "http://127.0.0.1:11434/api/show", json={"model": name}, timeout=3
                )
                shown.raise_for_status()
                capabilities = shown.json().get("capabilities")
            except (requests.RequestException, ValueError):
                capabilities = None
            if capabilities is None or "completion" in capabilities:
                names.append(name)
        return sorted(set(names), key=str.casefold), None
    except (requests.RequestException, ValueError, AttributeError, TypeError) as error:
        return [], f"Could not reach local Ollama: {error}. Start Ollama and reload this page."


def _validate_resume_model(model):
    if resume_models.is_remote(model):
        resume_models.validate_remote_model(model)
        return
    models, error = _available_models()
    if error or model not in models:
        raise ValueError(error or "Select an installed text-generation model.")


@app.get("/resume/models/openrouter")
def resume_openrouter_models():
    try:
        return jsonify(models=resume_models.openrouter_models())
    except ValueError as error:
        return jsonify(error=str(error)), 503


def _job(job_id):
    return next((item for item in _saved_jobs() if item["job_key"] == job_id), None)


def _detail_url(job_id, values):
    return url_for(
        "job_detail", job_id=job_id, archive=values.get("archive", ""),
        favorite=values.get("favorite", ""), application=values.get("application", ""), availability=values.get("availability", ""),
        q=values.get("q", ""), source=values.get("source", ""),
        employment=values.get("employment", ""), remote=values.get("remote", ""), page=values.get("page", "1"),
        sort=values.get("sort", ""), order=values.get("order", ""),
    )


def _elapsed_text(start_text, end_text=None):
    if not start_text:
        return None
    try:
        started = datetime.fromisoformat(start_text)
        ended = datetime.fromisoformat(end_text) if end_text else datetime.now(timezone.utc)
        seconds = max(0, int((ended - started).total_seconds()))
    except (TypeError, ValueError):
        return None
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s"


def _saved_jobs():
    """Include every saved posting, even when extraction or AI work failed."""
    with job_history._database() as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """SELECT h.job_key, h.url, h.detail_file, h.processed_at, h.hidden_at, h.applied_on, h.is_favorite,
                      COALESCE(a.availability, 'unchecked') AS availability,
                      a.checked_at, a.last_seen_open, a.evidence AS availability_evidence,
                      h.closed_archived_at, p.job_title, p.company, p.location, p.remote_status,
                      p.salary_range, p.posted_at, p.posted_text,
                      f.score AS fit_score, f.tier AS fit_tier,
                      f.assessment_json AS fit_assessment_json,
                      f.model AS fit_model, f.graded_at AS fit_graded_at,
                      s.title AS summary_title, s.status AS summary_status,
                      s.result_text AS summary_text, s.saved_at AS summary_saved_at
               FROM processed_jobs AS h
               LEFT JOIN job_availability AS a USING (job_key)
               LEFT JOIN prospective_jobs AS p USING (job_key)
               LEFT JOIN job_fit_grades AS f USING (job_key)
               LEFT JOIN job_summaries AS s USING (job_key)
               ORDER BY h.processed_at DESC, h.job_key"""
        ).fetchall()
        # The email importer is optional; older databases have no event table.
        rejected_jobs = set()
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_events'").fetchone():
            rejected_jobs = {row[0] for row in connection.execute(
                "SELECT DISTINCT job_key FROM application_events WHERE event_type='rejected' AND job_key IS NOT NULL"
            )}

    jobs = []
    for row in rows:
        job = dict(row)
        job["is_rejected"] = job["job_key"] in rejected_jobs
        job["fit_assessment"] = json.loads(job["fit_assessment_json"]) if job["fit_assessment_json"] else None
        from job_tools.availability import LABELS
        job["availability_label"] = LABELS[job["availability"]]
        job["source"] = job_history.job_source(job["job_key"], job["url"])
        job["title"] = job["job_title"] or job["summary_title"]
        if not job["title"]:
            try:
                job["title"] = load_saved_posting(job["job_key"])["title"]
            except (OSError, ValueError, KeyError, UnicodeError):
                job["title"] = "Untitled posting"
        job["remote_status"] = job["remote_status"] or "unknown"
        job["employment_tags"] = employment_tags(job["detail_file"], job["title"])
        jobs.append(job)
    return jobs


def _list_state():
    query = request.args.get("q", "").strip()
    source = request.args.get("source", "").strip()
    remote = request.args.get("remote", "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    sort = request.args.get("sort", "fit")
    if sort not in {"title", "company", "source", "location", "remote", "salary", "posted", "saved", "fit", "resume", "applied"}:
        sort = "fit"
    order = request.args.get("order", "desc" if sort in {"posted", "saved", "fit", "applied"} else "asc")
    if order not in {"asc", "desc"}:
        order = "desc" if sort in {"posted", "saved", "fit", "applied"} else "asc"
    return query, source, remote, page, sort, order


def _timestamp(value):
    """Convert source timestamps to comparable UTC values; unknown dates sort last."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _sort_jobs(jobs, sort, order, resume_job_ids):
    if sort == "resume":
        key = lambda job: job["job_key"] in resume_job_ids
    elif sort == "fit":
        key = lambda job: job["fit_score"]
    elif sort == "applied":
        key = lambda job: _timestamp(job["applied_on"])
    elif sort in {"posted", "saved"}:
        field = "posted_at" if sort == "posted" else "processed_at"
        key = lambda job: _timestamp(job[field])
    elif sort == "salary":
        def key(job):
            match = re.search(r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*([kK]?)", format_salary(job["salary_range"]))
            return float(match[1].replace(",", "")) * (1000 if match[2] else 1) if match else None
    else:
        field = "remote_status" if sort == "remote" else sort
        key = lambda job: (job[field] or "").casefold() or None
    known = [(job, value) for job in jobs if (value := key(job)) is not None]
    missing = [job for job in jobs if key(job) is None]
    known.sort(key=lambda pair: pair[1], reverse=order == "desc")
    return [job for job, _ in known] + missing


@app.get("/")
def job_list(add_error=None, add_url="", add_posting_text="", add_without_url=False,
             brief_error=None, brief_title="", brief_text=""):
    last_run, search_running = search_runs.latest_runs()
    if last_run and last_run["finished_at"]:
        last_run["finished_display"] = datetime.fromisoformat(last_run["finished_at"]).astimezone().strftime("%I:%M %p %Z on %b %d, %Y")
    archive = "1" if request.args.get("archive") == "1" else ""
    all_jobs = [job for job in _saved_jobs()
                if job["hidden_at"] is None
                and bool(job["closed_archived_at"]) == bool(archive)
                and (archive or not excludes_new_york_location(job))]
    added_job = next((job for job in all_jobs if job["job_key"] == request.args.get("added")), None)
    query, source, remote, page, sort, order = _list_state()
    application = request.args.get("application", "")
    if application not in {"applied", "unapplied", "rejected"}:
        application = ""
    favorite = "1" if request.args.get("favorite") == "1" else ""
    availability = request.args.get("availability", "")
    if availability not in {"hide_closed", "open", "possibly_closed", "closed", "unknown", "unchecked"}:
        availability = ""
    sources = sorted({job["source"] for job in all_jobs})
    if source not in sources:
        source = ""
    if remote not in {"remote", "hybrid", "on_site", "unknown"}:
        remote = ""

    employment = request.args.get("employment", "")
    if employment not in EMPLOYMENT_TYPES:
        employment = ""
    filtered = [
        job for job in all_jobs
        if (not query or query.casefold() in
            f"{job['title']} {job['company'] or ''}".casefold())
        and (not employment or employment in job["employment_tags"])
        and (not source or job["source"] == source)
        and (not remote or job["remote_status"] == remote)
        and (not favorite or job["is_favorite"])
        and (not application
             or (application == "rejected" and job["is_rejected"])
             or (application == "applied" and bool(job["applied_on"]))
             or (application == "unapplied" and not job["applied_on"]))
        and (not availability or
             (availability == "hide_closed" and job["availability"] != "closed") or
             job["availability"] == availability)
    ]
    resume_job_ids = tasks.jobs_with_generated_resumes()
    filtered = _sort_jobs(filtered, sort, order, resume_job_ids)
    page_count = max(1, math.ceil(len(filtered) / PAGE_SIZE))
    page = min(page, page_count)
    start = (page - 1) * PAGE_SIZE
    visible_jobs = filtered[start:start + PAGE_SIZE]
    return render_template(
        "job_list.html", jobs=visible_jobs, last_run=last_run, search_running=search_running,
        favorite_tokens={job["job_key"]: confirmation_signer.dumps({"favorite_job": job["job_key"]})
                         for job in visible_jobs},
        hide_tokens={job["job_key"]: confirmation_signer.dumps({"hide_job": job["job_key"]})
                     for job in visible_jobs},
        restore_tokens={job["job_key"]: confirmation_signer.dumps({"restore_job": job["job_key"]})
                        for job in visible_jobs},
        cleanup_token=confirmation_signer.dumps({"archive_closed": True}), archive=archive,
        total=len(filtered), saved_total=len(all_jobs), sources=sources, availability=availability, application=application, favorite=favorite,
        employment=employment, q=query, source=source, remote=remote, page=page, sort=sort, order=order,
        page_count=page_count,
        resume_job_ids=resume_job_ids,
        added_job=added_job,
        add_token=confirmation_signer.dumps({"add_job": True}),
        add_error=add_error, add_url=add_url, add_posting_text=add_posting_text,
        add_without_url=add_without_url,
        brief_token=confirmation_signer.dumps({"resume_brief": True}),
        brief_error=brief_error, brief_title=brief_title, brief_text=brief_text,
    )


@app.get("/search/new")
def search_new():
    return render_template("search_form.html", keywords="", location="",
                           token=confirmation_signer.dumps({"search_id": str(uuid4())}))


@app.post("/search/start")
def search_start():
    token = request.form.get("token", "")
    try:
        data = confirmation_signer.loads(token, max_age=3600)
        task_id = str(UUID(data["search_id"]))
    except (BadSignature, SignatureExpired, KeyError, ValueError, TypeError):
        abort(400, "Reload the search form and try again.")
    keywords = request.form.get("keywords", "").strip()
    location = request.form.get("location", "").strip()
    error = None
    if not keywords or len(keywords) > 300:
        error = "Enter keywords (up to 300 characters)."
    try:
        normalized = normalize_search_location(location)
    except ValueError as exc:
        error = str(exc)
    if error:
        return render_template("search_form.html", keywords=keywords,
                               location=location, token=token, error=error), 400
    task_dir = searches.TASK_ROOT / task_id
    try:
        task_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        return redirect(url_for("search_status", task_id=task_id))
    status = dict(task_id=task_id, keywords=keywords, location=normalized,
                  state="queued", created_at=searches.now_utc())
    searches.write_status(task_dir, status)
    try:
        with (task_dir / "worker.log").open("w", encoding="utf-8") as log:
            subprocess.Popen(
                [sys.executable, "-m", "job_miner.workers.search", str(task_dir)],
                cwd=PROJECT_DIR, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError:
        status.update(state="failed", finished_at=searches.now_utc(),
                      message="The search worker could not start. Please try a new search.")
        searches.write_status(task_dir, status)
    return redirect(url_for("search_status", task_id=task_id))


@app.get("/search/<task_id>")
def search_status(task_id):
    try:
        task_id = str(UUID(task_id))
        status = searches.read_status(searches.TASK_ROOT / task_id)
    except (ValueError, OSError):
        abort(404)
    return render_template("search_status.html", task=status,
                          elapsed=_elapsed_text(status.get("started_at") or status["created_at"],
                                                status.get("finished_at")))


@app.post("/jobs/add")
def job_add():
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("add_job") is not True:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the job list and try again.")
    try:
        key = manual_jobs.save_posting(
            request.form.get("posting_text", ""), request.form.get("url", ""),
            without_url=request.form.get("without_url") == "1",
        )
    except ValueError as error:
        return job_list(add_error=str(error), add_url=request.form.get("url", ""),
                        add_posting_text=request.form.get("posting_text", ""),
                        add_without_url=request.form.get("without_url") == "1"), 400
    return redirect(url_for("job_list", sort="saved", order="desc", added=key))


@app.post("/jobs/resume-brief")
def resume_brief_add():
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("resume_brief") is not True:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the job list and try again.")
    title = request.form.get("title", "")
    text = request.form.get("prompt", "")
    try:
        key = manual_jobs.save_posting(text, input_kind="resume_brief", title=title)
    except ValueError as error:
        return job_list(brief_error=str(error), brief_title=title, brief_text=text), 400
    return redirect(url_for("job_detail", job_id=key))


@app.post("/jobs/cleanup-closed")
def job_cleanup_closed():
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("archive_closed") is not True:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the job list and try again.")
    count = archive_closed_jobs()
    return redirect(url_for("job_list", cleaned=count))


@app.post("/jobs/<path:job_id>/restore")
def job_restore(job_id):
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("restore_job") != job_id:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the archive and try again.")
    if not restore_job(job_id):
        abort(404)
    return redirect(url_for("job_list", archive="1", restored="1"))


@app.post("/jobs/<path:job_id>/hide")
def job_hide(job_id):
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("hide_job") != job_id:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the job list and try again.")
    with job_history._database() as connection:
        result = connection.execute(
            "UPDATE processed_jobs SET hidden_at = COALESCE(hidden_at, CURRENT_TIMESTAMP) WHERE job_key = ?",
            (job_id,),
        )
        if result.rowcount == 0:
            abort(404)
    return redirect(url_for(
        "job_list", archive=request.form.get("archive", ""), favorite=request.form.get("favorite", ""), application=request.form.get("application", ""), availability=request.form.get("availability", ""), q=request.form.get("q", ""), source=request.form.get("source", ""),
        employment=request.form.get("employment", ""), remote=request.form.get("remote", ""), page=request.form.get("page", "1"),
        sort=request.form.get("sort", ""), order=request.form.get("order", ""),
    ))


@app.post("/jobs/<path:job_id>/application")
def job_application(job_id):
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=APPLICATION_TOKEN_MAX_AGE)
        if data.get("application_job") != job_id:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the posting and try again.")
    status = request.form.get("status", "")
    if status not in {"applied", "unapplied"}:
        abort(400, "Choose a valid application status.")
    applied_on = None
    if status == "applied":
        value = request.form.get("applied_on", "")
        try:
            applied_date = date.fromisoformat(value)
            if applied_date.isoformat() != value or applied_date > date.today():
                raise ValueError
        except ValueError:
            abort(400, "Choose an application date on or before today.")
        applied_on = applied_date.isoformat()
    with job_history._database() as connection:
        result = connection.execute("UPDATE processed_jobs SET applied_on = ? WHERE job_key = ?",
                                    (applied_on, job_id))
        if result.rowcount == 0:
            abort(404)
    return redirect(_detail_url(job_id, request.form))


@app.post("/jobs/<path:job_id>/favorite")
def job_favorite(job_id):
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("favorite_job") != job_id:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the posting and try again.")
    value = request.form.get("is_favorite")
    if value not in {"0", "1"}:
        abort(400)
    with job_history._database() as connection:
        result = connection.execute("UPDATE processed_jobs SET is_favorite = ? WHERE job_key = ?",
                                    (int(value), job_id))
        if result.rowcount == 0:
            abort(404)
    if request.form.get("return_to") == "list":
        return redirect(url_for("job_list", **{
            name: request.form.get(name, "") for name in
            ("archive", "favorite", "application", "availability", "q", "source", "employment", "remote", "page", "sort", "order")
        }))
    return redirect(_detail_url(job_id, request.form))


@app.post("/jobs/<path:job_id>/company")
def job_company(job_id):
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("company_job") != job_id:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the posting and try again.")
    job = _job(job_id)
    if job is None:
        abort(404)
    company = request.form.get("company", "").strip()
    if not company or len(company) > 300:
        abort(400, "Enter a company name of 1 to 300 characters.")
    with job_history._database() as connection:
        connection.execute(
            """INSERT INTO prospective_jobs (job_key, job_title, company, remote_status)
               VALUES (?, ?, ?, 'unknown')
               ON CONFLICT(job_key) DO UPDATE SET company = excluded.company""",
            (job_id, job["title"], company),
        )
    return redirect(_detail_url(job_id, request.form))


@app.get("/jobs/<path:job_id>")
def job_detail(job_id):
    job = _job(job_id)
    if job is None:
        abort(404)
    try:
        posting = load_saved_posting(job_id)
    except (OSError, ValueError, KeyError, UnicodeError) as error:
        posting = None
        posting_error = str(error)
    else:
        posting_error = None
    query, source, remote, page, sort, order = _list_state()
    archive = "1" if request.args.get("archive") == "1" else ""
    back_url = url_for("job_list", archive=archive, favorite=request.args.get("favorite", ""), application=request.args.get("application", ""), availability=request.args.get("availability", ""), employment=request.args.get("employment", ""), q=query, source=source, remote=remote, page=page, sort=sort, order=order)
    models, model_error = _available_models()
    return render_template(
        "job_detail.html", job=job, posting=posting,
        posting_error=posting_error, back_url=back_url, archive=archive,
        models=models, model_error=model_error,
        openrouter_enabled=bool(resume_models.openrouter_key()),
        recent_attempts=tasks.recent_for_job(job_id),
        latest_resume=tasks.latest_generated_for_job(job_id),
        cover_source=cover_letters.source_for_job(job_id),
        cover_attempts=tasks.recent_for_job(job_id, root=cover_letters.TASK_ROOT, limit=100),
        application_attempts=tasks.recent_for_job(job_id, root=application_forms.TASK_ROOT, limit=3),
        render_token=confirmation_signer.dumps({"render_job": job_id}),
        application_token=confirmation_signer.dumps({"application_job": job_id}),
        favorite_token=confirmation_signer.dumps({"favorite_job": job_id}),
        company_token=confirmation_signer.dumps({"company_job": job_id}),
        favorite=request.args.get("favorite", ""), application=request.args.get("application", ""), availability=request.args.get("availability", ""),
        today=date.today().isoformat(),
        grade_model=grading.DEFAULT_MODEL, grade_task=grading.latest_for_job(job_id),
        grade_token=confirmation_signer.dumps({"grade_job": job_id, "task_id": str(uuid4())}),
        employment=request.args.get("employment", ""), q=query, source=source, remote=remote, page=page, sort=sort, order=order,
    )


@app.post("/jobs/<path:job_id>/grade")
def grade_start(job_id):
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("grade_job") != job_id:
            abort(400)
        task_id = str(UUID(data["task_id"]))
    except (BadSignature, SignatureExpired, KeyError, ValueError, TypeError):
        abort(400, "Reload the posting and try again.")
    if _job(job_id) is None:
        abort(404)
    model = request.form.get("model", "").strip()
    try:
        _validate_resume_model(model)
    except ValueError as error:
        abort(400, str(error))
    try:
        load_saved_posting(job_id)
    except (OSError, ValueError, KeyError, UnicodeError):
        abort(400, "The saved posting could not be opened for grading.")
    grading.TASK_ROOT.mkdir(parents=True, exist_ok=True)
    with (grading.TASK_ROOT / "requests.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        task_dir = grading.TASK_ROOT / task_id
        if task_dir.exists():
            return redirect(url_for("grade_status", task_id=task_id))
        previous = grading.latest_for_job(job_id)
        if previous and previous["state"] in grading.ACTIVE_STATES:
            return redirect(url_for("grade_status", task_id=previous["task_id"]))
        task_dir.mkdir()
        status = dict(task_id=task_id, job_id=job_id, model=model,
                      detail_url=_detail_url(job_id, request.form), state="queued",
                      created_at=grading.now_utc(),
                      message="Waiting for any active fit grading to finish. Local models also wait for GPU cooldown; OpenRouter honors provider Retry-After.")
        grading.write_status(task_dir, status)
        try:
            with (task_dir / "worker.log").open("w", encoding="utf-8") as log:
                subprocess.Popen([sys.executable, "-u", "-m", "job_miner.workers.grade", str(task_dir)],
                    cwd=PROJECT_DIR, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
        except OSError:
            status.update(state="failed", finished_at=grading.now_utc(),
                          message="The grading worker could not start. Please try again.")
            grading.write_status(task_dir, status)
    return redirect(url_for("grade_status", task_id=task_id))


@app.get("/fit-grade/<task_id>")
def grade_status(task_id):
    try:
        task_id = str(UUID(task_id))
        status = grading.read_task(grading.TASK_ROOT / task_id)
    except (ValueError, OSError, KeyError):
        abort(404)
    return render_template("fit_grade_status.html", task=status,
        elapsed=_elapsed_text(status.get("started_at") or status["created_at"], status.get("finished_at")))


@app.post("/jobs/<path:job_id>/resume/confirm")
def resume_confirm(job_id):
    job = _job(job_id)
    if job is None:
        abort(404)
    model = request.form.get("model", "")
    rewrite_mode = request.form.get("rewrite_mode", "none")
    if rewrite_mode not in {"none", "light", "targeted"}:
        abort(400, "Choose a valid bullet mode.")
    detail_url = _detail_url(job_id, request.form)
    try:
        _validate_resume_model(model)
    except ValueError as error:
        return render_template(
            "resume_error.html", detail_url=detail_url,
            message=str(error),
        ), 400
    try:
        load_saved_posting(job_id)
    except (OSError, ValueError, KeyError, UnicodeError) as error:
        return render_template(
            "resume_error.html", detail_url=detail_url,
            message=f"The saved posting could not be opened: {error}",
        ), 400
    task_id = str(uuid4())
    token = confirmation_signer.dumps({
        "task_id": task_id, "job_id": job_id, "model": model,
        "rewrite_mode": rewrite_mode,
        "detail_url": detail_url,
    })
    return render_template(
        "resume_confirm.html", job=job, model=model,
        rewrite_mode=rewrite_mode, remote_model=resume_models.is_remote(model),
        token=token, detail_url=detail_url,
    )


@app.post("/resume/start")
def resume_start():
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=900)
        task_id = str(UUID(data["task_id"]))
        job_id, model = data["job_id"], data["model"]
        rewrite_mode = data.get("rewrite_mode", "none")
        if rewrite_mode not in {"none", "light", "targeted"}:
            abort(400)
    except (BadSignature, SignatureExpired, KeyError, ValueError, TypeError):
        abort(400, "Confirmation expired. Choose a model again from the job page.")
    if _job(job_id) is None:
        abort(404)
    try:
        _validate_resume_model(model)
    except ValueError as error:
        return render_template(
            "resume_error.html", detail_url=data["detail_url"],
            message=str(error),
        ), 400

    task_dir = tasks.TASK_ROOT / task_id
    try:
        task_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        return redirect(url_for("resume_status", task_id=task_id))
    status = {
        "task_id": task_id, "job_id": job_id, "model": model,
        "rewrite_mode": rewrite_mode,
        "detail_url": data["detail_url"], "state": "queued",
        "created_at": tasks.now_utc(),
    }
    tasks.write_status(task_dir, status)
    try:
        with (task_dir / "worker.log").open("w", encoding="utf-8") as log:
            subprocess.Popen(
                [sys.executable, "-m", "job_miner.workers.resume", str(task_dir)],
                cwd=PROJECT_DIR, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        status.update(
            state="failed", finished_at=tasks.now_utc(),
            message="A custom resume could not be made. The selection worker could not start.",
            errors=[str(error)],
        )
        tasks.write_status(task_dir, status)
    return redirect(url_for("resume_status", task_id=task_id))


@app.get("/resume/<task_id>")
def resume_status(task_id):
    try:
        task_id = str(UUID(task_id))
        status = tasks.read_status(tasks.TASK_ROOT / task_id)
    except (ValueError, OSError, KeyError):
        abort(404)
    cancel_token = confirmation_signer.dumps({"cancel": task_id})
    return render_template(
        "resume_status.html", task=status, cancel_token=cancel_token,
        render_token=confirmation_signer.dumps({"render_job": status["job_id"]}),
        elapsed=_elapsed_text(status.get("started_at") or status.get("created_at"),
                              status.get("finished_at")),
        stage_elapsed=_elapsed_text(status.get("stage_started_at"),
                                    status.get("finished_at")),
    )


@app.post("/resume/<task_id>/render")
def resume_render(task_id):
    try:
        task_id = str(UUID(task_id))
        status = tasks.read_status(tasks.TASK_ROOT / task_id)
    except (ValueError, OSError, KeyError):
        abort(404)
    try:
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("render_job") != status["job_id"]:
            abort(400)
    except (BadSignature, SignatureExpired):
        abort(400, "Reload the posting or selection page and try again.")
    if status.get("state") != "ready_for_review":
        abort(409, "A selection must pass validation before rendering a resume.")
    try:
        inventory = yaml.safe_load(
            (Path(status["run_dir"]) / "inventory.yaml").read_text(encoding="utf-8")
        )
        selection = json.loads(Path(status["selection_file"]).read_text(encoding="utf-8"))
        generated_at = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        filename = f"resume-{generated_at}-{task_id}-{uuid4().hex}.docx"
        output = produce(
            inventory, selection, PROJECT_DIR / "templates" / "resume-template.docx",
            filename,
        )
        # Keep exact renderer inputs without replacing earlier versions.
        snapshot_dir = Path(status["run_dir"]) / ("render-" + generated_at)
        snapshot_dir.mkdir()
        inventory_snapshot = snapshot_dir / "inventory.yaml"
        selection_snapshot = snapshot_dir / "selection.json"
        inventory_snapshot.write_text(yaml.safe_dump(inventory), encoding="utf-8")
        selection_snapshot.write_text(json.dumps(selection), encoding="utf-8")
        status.update(resume_generated_at=generated_at, resume_file=str(output), render_snapshot={
            "inventory": str(inventory_snapshot), "selection": str(selection_snapshot),
            "resume_sha256": cover_letters.digest(output),
            "inventory_sha256": cover_letters.digest(inventory_snapshot),
            "selection_sha256": cover_letters.digest(selection_snapshot),
        })
        tasks.write_status(tasks.TASK_ROOT / task_id, status)
    except Exception as error:
        app.logger.exception("Resume rendering failed for %s", task_id)
        return render_template(
            "resume_error.html", detail_url=status["detail_url"],
            message=f"The resume could not be generated: {error}",
        ), 422
    return send_file(
        output, as_attachment=True, download_name=outgoing_filename('resume'),
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@app.post("/resume/<task_id>/cancel")
def resume_cancel(task_id):
    try:
        task_id = str(UUID(task_id))
        data = confirmation_signer.loads(request.form.get("token", ""), max_age=3600)
        if data.get("cancel") != task_id:
            abort(400)
        task_dir = tasks.TASK_ROOT / task_id
        status = tasks.read_status(task_dir)
    except (ValueError, OSError, KeyError, BadSignature, SignatureExpired):
        abort(404)
    if status.get("state") != "running":
        return redirect(url_for("resume_status", task_id=task_id))
    pid = status.get("pid")
    if isinstance(pid, int) and pid > 0:
        process = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, check=False,
        )
        if process.returncode == 0 and "job_miner.workers.resume" in process.stdout and str(task_dir) in process.stdout:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    status = tasks.read_status(task_dir)
    if status.get("state") == "running":
        status.update(state="canceled", finished_at=tasks.now_utc(), message="Selection canceled by user.")
        tasks.write_status(task_dir, status)
    return redirect(url_for("resume_status", task_id=task_id))


from job_miner.web.cover_letters import register as register_cover_letters
register_cover_letters(app, sys.modules[__name__])

from job_miner.web.onedrive import register as register_onedrive
register_onedrive(app, sys.modules[__name__])

from job_miner.web.applications import register as register_applications
register_applications(app, sys.modules[__name__])

from job_miner.web.documents import register as register_documents
register_documents(app, sys.modules[__name__])

from job_miner.web.experiments import register as register_experiments
register_experiments(app, confirmation_signer)


from job_miner.web.dashboard import register as register_dashboard
register_dashboard(app)


def main():
    parser = argparse.ArgumentParser(description="Browse saved Job Miner postings locally.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5055)
    args = parser.parse_args()
    app.run(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
