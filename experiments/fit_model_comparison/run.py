"""Compare the ten saved DeepSeek grades with local Qwen without saving grades."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import statistics
import time

from experiments.fit_thinking.run import (evaluate, preflight, wait_for_cooldown,
                                         write_json)
from job_miner.cli import grade, grade_batch
from job_miner.paths import PROJECT_DIR
from job_tools.resume_inputs import load_saved_posting

BASELINE = 'openrouter/deepseek/deepseek-v4.1-flash-1017'
LOCAL = 'qwen3.8-27b-16k:latest'


def saved_grades():
    # A read-only connection makes accidental grade persistence impossible here.
    with sqlite3.connect(f'file:{PROJECT_DIR / "job_history.sqlite3"}?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute('SELECT * FROM job_fit_grades ORDER BY job_key')]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def prepare(output, limit=10, pacing='batch'):
    before = saved_grades()
    cohort = sorted((row for row in before if row['model'] == BASELINE),
                    key=lambda row: (row['graded_at'], row['job_key']))
    if len(cohort) != 10:
        raise ValueError(f'Expected exactly ten DeepSeek grades; found {len(cohort)}')
    if limit not in (5, 10) or pacing not in ('batch', 'per-job'):
        raise ValueError('Choose five or ten jobs and batch or per-job pacing')
    cohort = cohort[:limit]
    inventory_bytes = grade.INVENTORY_PATH.read_bytes()
    inventory_hash = hashlib.sha256(inventory_bytes).hexdigest()
    inventory = grade.yaml.safe_load(inventory_bytes)
    evidence = grade.inventory_evidence(inventory)
    jobs = []
    for index, row in enumerate(cohort, 1):
        posting = load_saved_posting(row['job_key'])
        if (row['inventory_sha256'] != inventory_hash or
                row['posting_sha256'] != posting['posting_sha256'] or
                row['prompt_version'] != grade.PROMPT_VERSION):
            raise ValueError(f'Baseline inputs changed for {row["job_key"]}; cannot compare fairly')
        prompt = grade.build_prompt(posting, inventory, evidence)
        jobs.append(dict(index=f'{index:02}', job_key=row['job_key'], title=posting['title'],
                         posting=posting, baseline=row, prompt=prompt,
                         prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest()))
    output.mkdir(parents=True, exist_ok=False)
    inputs = output / 'inputs'
    inputs.mkdir()
    (inputs / 'inventory.yaml').write_bytes(inventory_bytes)
    write_json(inputs / 'evidence.json', evidence)
    write_json(inputs / 'all_saved_grades_before.json', before)
    for job in jobs:
        write_json(inputs / f'{job["index"]}.json', job.pop('posting'))
        (inputs / f'{job["index"]}.prompt.txt').write_text(job.pop('prompt'), encoding='utf-8')
    manifest = dict(state='prepared', created_at=datetime.now(timezone.utc).isoformat(),
                    baseline_model=BASELINE, model=LOCAL, prompt_version=grade.PROMPT_VERSION,
                    inventory_sha256=inventory_hash, saved_grades_sha256=digest(before),
                    model_metadata=preflight(LOCAL), jobs=jobs, think=True, keep_alive=0,
                    options=dict(temperature=0, num_ctx=16384, num_predict=8192),
                    cooldown_seconds=grade_batch.COOLDOWN_SECONDS,
                    pacing=pacing, batch_active_seconds=grade_batch.ACTIVE_SECONDS,
                    original_cohort_size=10,
                    design='One local request per saved baseline; no retries or repairs. '
                           'Same prompt builder and matching input hashes. '
                           'Production provider transports and output formats retained.')
    write_json(output / 'manifest.json', manifest)
    report(output)
    return manifest


def report(output):
    manifest = json.loads((output / 'manifest.json').read_text())
    lines = ['# DeepSeek vs local Qwen fit grading', '',
             f'State: {manifest["state"]}. Baseline: `{BASELINE}`. Local: `{LOCAL}`.', '',
             f'The first {len(manifest["jobs"])} of ten existing DeepSeek grades were selected '
             'in original grading order without score filtering. '
             'Inventory, posting and prompt-version hashes must match before inference. '
             'Existing DeepSeek grades are a comparator, not ground truth.', '',
             '| Job | DeepSeek | Qwen | Qwen minus DeepSeek | Tier agrees | Local seconds |',
             '|---|---:|---:|---:|---|---:|']
    pairs, results, details = [], [], []
    for job in manifest['jobs']:
        path = output / 'thinking_on' / f'{job["index"]}.json'
        result = json.loads(path.read_text()) if path.exists() else {'status': 'not run'}
        baseline = json.loads(job['baseline']['assessment_json'])
        local = result.get('grade')
        results.append(result)
        raw = result.get('raw_grade')
        delta = local['score'] - baseline['score'] if local else None
        if local:
            pairs.append((baseline, local))
        title = job['title'].replace('|', '\\|')
        local_label = (f'{local["score"]} / {local["tier"]}' if local else
                       f'{raw["score"]} (invalid)' if raw else result['status'])
        lines.append(f'| {title} | {baseline["score"]} / {baseline["tier"]} | '
                     f'{local_label} | '
                     f'{delta if delta is not None else "—"} | '
                     f'{str(baseline["tier"] == local["tier"]) if local else "—"} | '
                     f'{round(result.get("duration_seconds", 0), 1) if path.exists() else "—"} |')
        details += ['', f'## {job["index"]}: {title}', '', f'Job: `{job["job_key"]}`', '',
                    '### Saved DeepSeek assessment', '', '```json',
                    json.dumps(baseline, indent=2, ensure_ascii=False), '```', '',
                    '### Local result', '', '```json',
                    json.dumps(result, indent=2, ensure_ascii=False), '```']
    attempted = sum(r['status'] != 'not run' for r in results)
    summary = dict(attempted=attempted, valid=len(pairs), total_jobs=len(manifest['jobs']),
                   inference_seconds=sum(r.get('duration_seconds', 0) for r in results))
    summary['failures'] = [dict(index=job['index'], error=result.get('error'),
                                raw_score=result.get('raw_grade', {}).get('score'))
                           for job, result in zip(manifest['jobs'], results)
                           if result['status'] in ('failed', 'interrupted')]
    gpu = [r['gpu']['grading'] for r in results if r.get('gpu', {}).get('grading')]
    if gpu:
        summary['gpu'] = dict(
            whole_gpu_measurements=True,
            estimated_request_wh=sum(g.get('estimated_gpu_wh') or 0 for g in gpu),
            observed_thermal_throttling_seconds=sum(g.get('observed_thermal_throttling_seconds') or 0 for g in gpu),
            thermal_covered_seconds=sum(g.get('thermal_covered_seconds') or 0 for g in gpu),
            peak_temperature_c=max((g['temperature_c']['max'] for g in gpu if g.get('temperature_c')), default=None))
    if pairs:
        deltas = [b['score'] - a['score'] for a, b in pairs]
        summary.update(mean_score_delta=statistics.fmean(deltas),
                       mean_absolute_score_delta=statistics.fmean(abs(d) for d in deltas),
                       max_absolute_score_delta=max(abs(d) for d in deltas),
                       tier_agreements=sum(a['tier'] == b['tier'] for a, b in pairs),
                       median_request_seconds=statistics.median(r['duration_seconds'] for r in results if 'grade' in r))
    write_json(output / 'metrics.json', summary)
    lines += ['', '## Metrics', '', '```json', json.dumps(summary, indent=2), '```', '',
              'Times include local model loading and exclude cooldown. Historical DeepSeek '
              'request timing/usage was not saved, so no measured speed or cost ratio is available. '
              'Thinking is enabled; raw response and token metrics are saved separately. '
              'Local requests use the production JSON schema; historical OpenRouter requests '
              'used JSON-object mode. This compares deployed grading paths, not pure model weights.', '',
              'No retries or repairs. Validity and tier agreement do not prove semantic quality. '
              'Read requirement coverage and citations against the frozen posting and evidence. '
              'The sample contains no DeepSeek strong-fit jobs and is too small for broad equivalence claims.']
    integrity = output / 'saved_grades_integrity.json'
    if integrity.exists():
        lines += ['', '## Saved-grade integrity', '', '```json', integrity.read_text().strip(), '```']
    (output / 'comparison.md').write_text('\n'.join(lines + details) + '\n', encoding='utf-8')


def execute(output, manifest):
    evidence = json.loads((output / 'inputs/evidence.json').read_text())
    lock_path = PROJECT_DIR / 'generated_search_requests/grading.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        print('Waiting for shared grading lock.', flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        grade_batch.initialize_state()
        manifest['state'] = 'running'
        write_json(output / 'manifest.json', manifest)
        batch_started = None
        try:
            for job in manifest['jobs']:
                if (manifest.get('pacing', 'per-job') == 'per-job' or batch_started is None or
                        time.monotonic() - batch_started >= grade_batch.ACTIVE_SECONDS):
                    wait_for_cooldown()
                    batch_started = time.monotonic()
                print(f'Starting {job["index"]}/{len(manifest["jobs"])}: {job["title"]}', flush=True)
                result = evaluate(output, job, True, LOCAL, evidence, monitor_gpu=True)
                print(f'Finished {job["index"]}: {result["status"]}; '
                      f'score={result.get("grade", {}).get("score")}; '
                      f'seconds={result["duration_seconds"]:.1f}', flush=True)
                report(output)
            manifest['state'] = 'completed'
        except BaseException:
            manifest['state'] = 'interrupted'
            raise
        finally:
            after = saved_grades()
            before = json.loads((output / 'inputs/all_saved_grades_before.json').read_text())
            write_json(output / 'saved_grades_integrity.json', dict(
                all_saved_grades_unchanged=before == after,
                cohort_unchanged=all(job['baseline'] == next(
                    (row for row in after if row['job_key'] == job['job_key']), None)
                    for job in manifest['jobs']),
                before_sha256=digest(before), after_sha256=digest(after),
                before_count=len(before), after_count=len(after)))
            manifest['finished_at'] = datetime.now(timezone.utc).isoformat()
            write_json(output / 'manifest.json', manifest)
            report(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--limit', type=int, choices=(5, 10), default=10)
    parser.add_argument('--pacing', choices=('batch', 'per-job'), default='batch')
    parser.add_argument('--output', type=Path, default=PROJECT_DIR / 'generated_experiments/fit_model_comparison' /
                        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    args = parser.parse_args()
    manifest = prepare(args.output, args.limit, args.pacing)
    print(f'Experiment: {args.output}', flush=True)
    if args.execute:
        execute(args.output, manifest)


if __name__ == '__main__':
    main()
