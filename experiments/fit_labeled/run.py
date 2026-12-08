"""Evaluate fresh saved jobs against user labels using the production rubric."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from experiments.fit_model_comparison.run import BASELINE, saved_grades
from experiments.fit_thinking.run import write_json
from job_miner.cli import grade
from job_miner.paths import PROJECT_DIR
from job_tools.resume_inputs import load_saved_posting
from job_tools import fit_labeling

LABELS = fit_labeling.LABELS
TIERS = ('weak', 'possible', 'strong')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prepare(labels, output, model=BASELINE, *, sample_dir=None):
    sample = None
    if sample_dir is not None:
        path = Path(sample_dir).resolve()
        if path != fit_labeling.directory(path.name):
            raise ValueError('Use a designated fit-labeling review directory.')
        sample = fit_labeling.load(path.name)
        if Path(labels).resolve() != sample['path'] / 'labels.json':
            raise ValueError('Use the reviewed sample labels.json.')
    rows = sample['rows'] if sample else json.loads(Path(labels).read_text())
    if not isinstance(rows, list) or not rows:
        raise ValueError('Labels must be a nonempty array of {job_key, label} objects.')
    keys = set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'job_key', 'label'} or
                row['label'] not in LABELS or not isinstance(row['job_key'], str) or
                not row['job_key'].strip() or row['job_key'] in keys):
            raise ValueError('Use distinct job keys and exactly the three documented user labels.')
        keys.add(row['job_key'])
    if not model.startswith('openrouter/deepseek/'):
        raise ValueError('This experiment requires an OpenRouter DeepSeek model.')
    if keys & {row['job_key'] for row in saved_grades()}:
        raise ValueError('Use fresh jobs without existing production grades.')
    inventory_bytes = grade.INVENTORY_PATH.read_bytes()
    inventory = grade.yaml.safe_load(inventory_bytes)
    evidence = grade.inventory_evidence(inventory)
    if sample:
        frozen = {job['job_key']: dict(job_id=job['job_key'], title=job['title'],
            url=job.get('url'), posting_text=job['posting_text'], posting_sha256=job['posting_sha256'])
            for job in sample['jobs']}
        postings = [frozen[row['job_key']] for row in rows]
    else:
        postings = [load_saved_posting(row['job_key']) for row in rows]
    output.mkdir(parents=True, exist_ok=False)
    inputs = output / 'inputs'
    inputs.mkdir()
    (inputs / 'inventory.yaml').write_bytes(inventory_bytes)
    write_json(inputs / 'evidence.json', evidence)
    jobs = []
    for index, (row, posting) in enumerate(zip(rows, postings), 1):
        name = f'{index:02}'
        prompt = grade.build_prompt(posting, inventory, evidence)
        write_json(inputs / f'{name}.json', posting)
        (inputs / f'{name}.prompt.txt').write_text(prompt, encoding='utf-8')
        jobs.append(dict(**row, index=name, title=posting['title'],
                         posting_sha256=sha(posting['posting_text'].encode()),
                         prompt_sha256=sha(prompt.encode())))
    manifest = dict(state='prepared', created_at=datetime.now(timezone.utc).isoformat(),
                    model=model, provider='openrouter', prompt_version=grade.PROMPT_VERSION,
                    inventory_sha256=sha(inventory_bytes), retries=0, jobs=jobs)
    if sample:
        manifest['review_sample'] = str(sample['path'])
    write_json(output / 'manifest.json', manifest)
    report(output)
    return manifest


def evaluate(output, job, model, evidence):
    folder = output / 'results'
    folder.mkdir(exist_ok=True)
    result = dict(**job, model=model, provider='openrouter', status='failed', attempts=1,
                  retries=0, findings=[])
    started = time.monotonic()

    def capture(response):
        write_json(folder / f'{job["index"]}.response.json', response)
        result.update(returned_model=response.get('model'), routed_provider=response.get('provider'),
                      usage=response.get('usage'))

    try:
        prompt = (output / 'inputs' / f'{job["index"]}.prompt.txt').read_text()
        raw = grade.request_grade(prompt, model, evidence, on_response=capture)
        result['raw_grade'] = deepcopy(raw)
        # Flag invalid source IDs even when the overall assessment is rejected.
        if isinstance(raw, dict) and isinstance(raw.get('requirements'), list):
            for item in raw['requirements']:
                if isinstance(item, dict) and isinstance(item.get('evidence_ids'), list):
                    for source_id in item['evidence_ids']:
                        if not isinstance(source_id, str) or source_id not in evidence:
                            result['findings'].append(dict(kind='invalid_evidence_id',
                                requirement=item.get('requirement'), evidence_id=source_id))
        validated = grade.validate_grade(raw, evidence)
        before = deepcopy(validated)
        result['grade'] = grade.check_named_tools(validated, evidence)
        for original, checked in zip(before['requirements'], result['grade']['requirements']):
            if original != checked:
                result['findings'].append(dict(kind='named_tool_claim_downgraded',
                    requirement=original['requirement'], reason=checked['reason']))
        result['status'] = 'graded'
    except Exception as error:
        result.update(error=str(error), error_type=type(error).__name__)
    finally:
        result['seconds'] = time.monotonic() - started
        write_json(folder / f'{job["index"]}.json', result)
    return result


def report(output, review=None):
    manifest = json.loads((output / 'manifest.json').read_text())
    notes = json.loads(Path(review).read_text()) if review else {}
    keys = {j['job_key'] for j in manifest['jobs']}
    if (not isinstance(notes, dict) or set(notes) - keys or
            any(not isinstance(v, list) or any(not isinstance(n, str) or not n.strip() for n in v)
                for v in notes.values())):
        raise ValueError('Review must map cohort job keys to lists of unsupported-claim notes.')
    records = []
    for job in manifest['jobs']:
        path = output / 'results' / f'{job["index"]}.json'
        result = json.loads(path.read_text()) if path.exists() else dict(
            **job, model=manifest['model'], provider='openrouter', status='not_run', attempts=0, retries=0)
        result['manual_unsupported_claims'] = notes.get(job['job_key'], [])
        records.append(result)
    distribution = {label: {tier: 0 for tier in (*TIERS, 'failed', 'not_run')} for label in LABELS}
    missed, false_positives, findings, failures, costs = [], [], [], [], []
    for row in records:
        assessed = row.get('grade', {})
        tier = assessed.get('tier', row['status'])
        distribution[row['label']][tier] += 1
        key = row['job_key']
        if row['label'] in LABELS[:2] and tier == 'weak':
            missed.append(key)
        if row['label'] == 'irrelevant' and tier == 'strong':
            false_positives.append(key)
        findings.extend(dict(job_key=key, **f) for f in row.get('findings', []))
        findings.extend(dict(job_key=key, kind='manual_review', note=n)
                        for n in row['manual_unsupported_claims'])
        if row['status'] == 'failed':
            failures.append(dict(job_key=key, error=row.get('error'), error_type=row.get('error_type')))
        cost = (row.get('usage') or {}).get('cost')
        if type(cost) in (int, float):
            costs.append(cost)
    metrics = dict(total_jobs=len(records), worthwhile_jobs_missed=missed,
        serious_false_positives=false_positives, unsupported_evidence_or_claim_findings=findings,
        label_by_tier=distribution, failures=failures,
        attempts=sum(r['attempts'] for r in records), retries=0,
        reported_cost_usd=sum(costs) if costs else None, responses_with_cost=len(costs))
    write_json(output / 'records.json', records)
    write_json(output / 'metrics.json', metrics)
    lines = ['# User-labeled production fit evaluation', '',
        f'Model: `{manifest["model"]}`. Prompt: `{manifest["prompt_version"]}`. State: {manifest["state"]}.', '',
        'User labels are the reference. No acceptance threshold or model comparator. No retries or repairs.', '',
        f'Worthwhile jobs ranked weak: {len(missed)}. Irrelevant jobs ranked strong: {len(false_positives)}.',
        'Missed job IDs: ' + (', '.join(missed) or 'none') + '.',
        'False-positive job IDs: ' + (', '.join(false_positives) or 'none') + '.',
        f'Evidence/claim findings: {len(findings)}. Failures: {len(failures)}. Retries: 0.',
        f'Reported API cost (USD): {metrics["reported_cost_usd"]}; {len(costs)} responses with cost metadata.', '',
        '| User label | Weak | Possible | Strong | Failed | Not run |',
        '|---|---:|---:|---:|---:|---:|']
    for label, counts in distribution.items():
        lines.append('| ' + label + ' | ' + ' | '.join(str(v) for v in counts.values()) + ' |')
    lines += ['', 'See metrics.json for job IDs, findings, and failures; records.json for full requirements, '
        'statuses, citations, raw grades and usage. Frozen inputs and raw provider responses are retained.', '',
        'Automatic findings cover invalid evidence IDs and production named-tool corrections only. '
        'Other unsupported claims require manual review against frozen source wording; a valid citation '
        'does not prove support. No findings does not mean claims are verified. Cost is a metadata subtotal, '
        'not a pricing estimate for responses without cost metadata.']
    (output / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return metrics


def execute(output):
    manifest = json.loads((output / 'manifest.json').read_text())
    if manifest['state'] != 'prepared' or manifest['prompt_version'] != grade.PROMPT_VERSION:
        raise ValueError('Run already started or production prompt changed; prepare a new run.')
    inventory_bytes = (output / 'inputs/inventory.yaml').read_bytes()
    evidence = json.loads((output / 'inputs/evidence.json').read_text())
    if (sha(inventory_bytes) != manifest['inventory_sha256'] or
            evidence != grade.inventory_evidence(grade.yaml.safe_load(inventory_bytes))):
        raise ValueError('Frozen inventory/evidence changed.')
    for job in manifest['jobs']:
        prompt = (output / 'inputs' / f'{job["index"]}.prompt.txt').read_bytes()
        if sha(prompt) != job['prompt_sha256']:
            raise ValueError('Frozen prompt changed.')
    if not grade.resume_models.openrouter_key():
        raise ValueError('Configure OPENROUTER_API_KEY before execution.')
    manifest['state'] = 'running'
    write_json(output / 'manifest.json', manifest)
    try:
        for job in manifest['jobs']:
            result = evaluate(output, job, manifest['model'], evidence)
            print(f'{job["index"]}: {result["status"]}', flush=True)
        manifest['state'] = 'completed'
    except BaseException:
        manifest['state'] = 'interrupted'
        raise
    finally:
        write_json(output / 'manifest.json', manifest)
        report(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--labels', type=Path, help='JSON array of {job_key, label}; aim for 30 fresh jobs.')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--sample-dir', type=Path, help='Use reviewed frozen descriptions from this sample.')
    parser.add_argument('--model', default=BASELINE, help='Experiment-only OpenRouter DeepSeek model.')
    parser.add_argument('--run-dir', type=Path, help='Use an existing frozen run.')
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--review', type=Path, help='Regenerate report with manual unsupported-claim notes.')
    args = parser.parse_args()
    if args.run_dir and (args.labels or args.output or args.sample_dir or args.model != BASELINE):
        parser.error('--run-dir uses frozen inputs; omit preparation options.')
    if not args.run_dir and (not args.labels or args.review):
        parser.error('Supply --labels to prepare, or --run-dir to report/review an existing run.')
    output = args.run_dir or args.output or PROJECT_DIR / 'generated_experiments/fit_labeled' / datetime.now(
        timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    if not args.run_dir:
        prepare(args.labels, output, args.model, sample_dir=args.sample_dir)
    print(f'Experiment: {output}', flush=True)
    if args.execute:
        execute(output)
    report(output, args.review)


if __name__ == '__main__':
    main()
