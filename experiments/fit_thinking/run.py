"""Isolated paired fit-grading experiment. Preparation is the default."""
import argparse
import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4

from job_miner.cli import grade, grade_batch
from job_miner.paths import PROJECT_DIR
from job_tools import job_history
from job_tools.grade_monitor import CURRENT_MONITOR, GradeMonitor, METRIC_FIELDS
from job_tools.resume_inputs import load_saved_posting
from experiments.fit_thinking.compare import compare

DEFAULT_MODEL = 'qwen3.5-27b-16k:latest'
DEFAULT_SAMPLE = Path(__file__).with_name('sample_jobs.json')


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def prepare(sample, output, model):
    keys = json.loads(Path(sample).read_text())
    if not isinstance(keys, list) or len(keys) != 5 or any(not isinstance(k, str) or not k for k in keys) or len(set(keys)) != 5:
        raise ValueError('Sample must be a JSON array of exactly five distinct job IDs.')
    inventory_bytes = grade.INVENTORY_PATH.read_bytes()
    inventory = grade.yaml.safe_load(inventory_bytes)
    evidence = grade.inventory_evidence(inventory)
    # Load every input before creating an experiment; fail before any inference.
    postings = [load_saved_posting(key) for key in keys]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    inputs = output / 'inputs'
    inputs.mkdir()
    (inputs / 'inventory.yaml').write_bytes(inventory_bytes)
    write_json(inputs / 'evidence.json', evidence)
    jobs = []
    for index, (key, posting) in enumerate(zip(keys, postings), 1):
        name = f'{index:02}'
        prompt = grade.build_prompt(posting, inventory, evidence)
        write_json(inputs / f'{name}.json', posting)
        (inputs / f'{name}.prompt.txt').write_text(prompt, encoding='utf-8')
        jobs.append(dict(index=name, job_key=key, title=posting['title'],
                         posting_sha256=posting['posting_sha256'],
                         prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                         order=[True, False] if index % 2 else [False, True]))
    manifest = dict(created_at=datetime.now(timezone.utc).isoformat(), state='prepared', model=model,
                    prompt_version=grade.PROMPT_VERSION, inventory_sha256=hashlib.sha256(inventory_bytes).hexdigest(),
                    options=dict(temperature=0, num_ctx=16384, num_predict=8192), keep_alive=0,
                    cooldown_seconds=grade_batch.COOLDOWN_SECONDS, jobs=jobs)
    write_json(output / 'manifest.json', manifest)
    compare(output)
    return output


def wait_for_cooldown():
    while True:
        with job_history._database() as connection:
            row = connection.execute('SELECT next_allowed FROM fit_batch_state WHERE id=1').fetchone()
        remaining = (row[0] if row else 0) - time.time()
        if remaining <= 0:
            return
        print(f'Cooling down: {remaining:.0f}s remaining.', flush=True)
        time.sleep(min(remaining, 30))


def reserve_cooldown(seconds):
    with job_history._database() as connection:
        connection.execute('INSERT OR REPLACE INTO fit_batch_state VALUES (1, ?)', (time.time() + seconds,))


def preflight(model):
    response = grade.requests.post('http://127.0.0.1:11434/api/show', json={'model': model}, timeout=30)
    response.raise_for_status()
    info = response.json()
    if 'thinking' not in info.get('capabilities', []):
        raise ValueError('Installed model does not advertise thinking support; experiment stopped.')
    tags = grade.requests.get('http://127.0.0.1:11434/api/tags', timeout=30)
    tags.raise_for_status()
    entry = next((item for item in tags.json()['models'] if model in (item.get('name'), item.get('model'))), None)
    if entry is None or not entry.get('digest'):
        raise ValueError('Cannot identify the installed model digest. Use its exact installed tag.')
    return dict(digest=entry['digest'], details=info)


def evaluate(output, job, think, model, evidence, monitor_gpu):
    condition = 'thinking_on' if think else 'thinking_off'
    directory = output / condition
    directory.mkdir(exist_ok=True)
    path = directory / f"{job['index']}.json"
    prompt = (output / 'inputs' / f"{job['index']}.prompt.txt").read_text()
    result = dict(job_key=job['job_key'], think=think, status='running')
    write_json(path, result)
    monitor = GradeMonitor(model, root=directory / f"{job['index']}-gpu") if monitor_gpu else None
    token = None
    start = time.monotonic()
    def capture(response):
        write_json(directory / f"{job['index']}.response.json", response)
        result['metrics'] = {key: response[key] for key in METRIC_FIELDS if key in response}
        result['thinking_returned'] = bool(response.get('thinking'))
        if not think and response.get('thinking'):
            raise ValueError('Thinking text returned despite think=false; condition is invalid.')
    try:
        if monitor:
            monitor.start()
            token = CURRENT_MONITOR.set(monitor)
            monitor.begin_job(job['job_key'])
        # Reserve before inference so interruption cannot immediately restart GPU work.
        reserve_cooldown(1200 + grade_batch.COOLDOWN_SECONDS)
        answer = grade.request_grade(prompt, model, evidence, think=think, on_response=capture)
        result['raw_grade'] = copy.deepcopy(answer)
        validated = grade.validate_grade(answer, evidence)
        result['validated_grade'] = copy.deepcopy(validated)
        result['grade'] = grade.check_named_tools(validated, evidence)
        result['status'] = 'graded'
    except Exception as error:
        result.update(status='failed', error=str(error))
    except KeyboardInterrupt:
        result.update(status='interrupted', error='Interrupted by user')
        raise
    finally:
        result['duration_seconds'] = time.monotonic() - start
        reserve_cooldown(grade_batch.COOLDOWN_SECONDS)
        if monitor:
            monitor.end_job(result['status'])
            CURRENT_MONITOR.reset(token)
            monitor.finish(result['status'] == 'graded')
            summary = monitor.directory / 'summary.json'
            if summary.exists():
                result['gpu'] = json.loads(summary.read_text())
        write_json(path, result)
    return result


def execute(output, monitor_gpu=False):
    output = Path(output)
    manifest = json.loads((output / 'manifest.json').read_text())
    if manifest['state'] != 'prepared':
        raise ValueError('This experiment has already started. Prepare a new directory to rerun.')
    if manifest['prompt_version'] != grade.PROMPT_VERSION:
        raise ValueError('Grading prompt version changed; prepare a new experiment.')
    evidence = json.loads((output / 'inputs/evidence.json').read_text())
    inventory = (output / 'inputs/inventory.yaml').read_bytes()
    if hashlib.sha256(inventory).hexdigest() != manifest['inventory_sha256']:
        raise ValueError('Frozen inventory changed.')
    if evidence != grade.inventory_evidence(grade.yaml.safe_load(inventory)):
        raise ValueError('Frozen evidence map changed.')
    for job in manifest['jobs']:
        prompt = (output / 'inputs' / f"{job['index']}.prompt.txt").read_bytes()
        if hashlib.sha256(prompt).hexdigest() != job['prompt_sha256']:
            raise ValueError('Frozen prompt changed.')
    lock_path = PROJECT_DIR / 'generated_search_requests/grading.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        print('Waiting for shared grading lock.', flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        manifest['model_metadata'] = preflight(manifest['model'])
        grade_batch.initialize_state()
        manifest.update(state='running', monitor_gpu=monitor_gpu)
        write_json(output / 'manifest.json', manifest)
        results = []
        try:
            for job in manifest['jobs']:
                for think in job['order']:
                    wait_for_cooldown()
                    print(f"{job['job_key']}: thinking {'on' if think else 'off'}", flush=True)
                    results.append(evaluate(output, job, think, manifest['model'], evidence, monitor_gpu))
                    compare(output)
            manifest['state'] = 'completed'
        except BaseException:
            manifest['state'] = 'interrupted'
            raise
        finally:
            manifest['finished_at'] = datetime.now(timezone.utc).isoformat()
            write_json(output / 'manifest.json', manifest)
            compare(output)
    return int(any(result['status'] != 'graded' for result in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample', type=Path, default=DEFAULT_SAMPLE)
    parser.add_argument('--model', default=DEFAULT_MODEL)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--run-dir', type=Path, help='Execute a previously prepared experiment.')
    parser.add_argument('--execute', action='store_true', help='Run inference; default only freezes inputs.')
    parser.add_argument('--monitor-gpu', action='store_true')
    args = parser.parse_args()
    if args.run_dir and (args.output or args.sample != DEFAULT_SAMPLE or args.model != DEFAULT_MODEL):
        parser.error('--run-dir uses the frozen sample and model; do not supply preparation options.')
    if args.run_dir and not args.execute:
        parser.error('--run-dir requires --execute')
    try:
        output = args.run_dir or prepare(args.sample, args.output or PROJECT_DIR / 'generated_experiments/fit_thinking' /
            (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid4().hex[:8]), args.model)
        print(f'Experiment: {output}', flush=True)
        return execute(output, args.monitor_gpu) if args.execute else 0
    except (OSError, ValueError, grade.requests.RequestException) as error:
        parser.exit(1, f'Experiment stopped: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
