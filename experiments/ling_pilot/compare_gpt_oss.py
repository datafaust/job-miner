"""Assess the same 20 frozen pilot checklists with GPT-OSS 120B; no grade writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import statistics
import time

import requests
from experiments.ling_pilot import run as pilot
from experiments.fit_model_comparison.run import saved_grades, digest
from job_miner.paths import PROJECT_DIR
from job_tools import resume_models

SOURCE = PROJECT_DIR / 'generated_experiments/ling_pilot/20261201T020758494893Z'
MODEL = 'openrouter/openai/gpt-oss-120b'
PROVIDER = {'only': ['near-ai'], 'require_parameters': True}


def request(output, job, evidence):
    folder = output / 'gpt_oss'
    name = job['index']
    prompt = (output / 'inputs' / f'{name}.prompt.txt').read_text()
    checklist = json.loads((output / 'inputs' / f'{name}.checklist.json').read_text())
    contract = pilot.assessment_schema(checklist, evidence)
    payload = dict(model=MODEL.removeprefix('openrouter/'), provider=PROVIDER,
        messages=[dict(role='user', content=prompt)], temperature=0,
        reasoning={'effort': 'low'}, max_tokens=8192,
        response_format={'type': 'json_schema', 'json_schema': {'name': 'pilot_assessment', 'strict': True, 'schema': contract}})
    pilot.write(folder / f'{name}.request.json', payload)
    result = dict(job, status='failed')
    started = time.monotonic()
    try:
        response = requests.post(f'{resume_models.OPENROUTER_URL}/chat/completions',
            headers={'Authorization': f'Bearer {resume_models.openrouter_key()}'}, json=payload, timeout=120)
        response.raise_for_status()
        raw = response.json()
        pilot.write(folder / f'{name}.response.json', raw)
        result.update(provider=raw.get('provider'), returned_model=raw.get('model'), usage=raw.get('usage') or {})
        choice = raw['choices'][0]
        if choice.get('finish_reason') == 'length':
            raise ValueError('Length-limited response')
        answer = json.loads(choice['message']['content'])
        pilot.write(folder / f'{name}.raw.json', answer)
        computed = pilot.calculate(checklist, answer, evidence)
        result.update(status='screened', assessment=answer, checklist=checklist, **computed)
        result['actual_source_text'] = {key: evidence[key] for c in answer['checks'].values() for key in c['evidence_ids']}
    except Exception as error:
        result['error'] = str(error)
    finally:
        result['seconds'] = time.monotonic() - started
        pilot.write(folder / f'{name}.json', result)
        print(f"GPT-OSS {name} {job['title']}: {result.get('decision', result.get('error'))} {result.get('coverage', '')}", flush=True)
    return result


def report(output):
    manifest = json.loads((output / 'manifest.json').read_text())
    results = [json.loads((output / 'gpt_oss' / f"{j['index']}.json").read_text()) for j in manifest['jobs']]
    prior = {j['index']: json.loads((output / 'inputs' / f"{j['index']}.ling_result.json").read_text()) for j in manifest['jobs']}
    valid = [r for r in results if r['status'] == 'screened']
    pairs = [(prior[r['index']], r) for r in valid]
    usage = [r.get('usage', {}) for r in results]
    metrics = dict(total=len(results), screened=len(valid), failed=len(results)-len(valid),
        priorities=[r['index'] for r in valid if r['decision']=='priority'],
        eligibility_reviews=[r['index'] for r in valid if r['decision']=='eligibility_review'],
        ling_priorities=[r['index'] for r in prior.values() if r['decision']=='priority'],
        decision_agreements=sum(a['decision']==b['decision'] for a,b in pairs),
        task_status_agreements=sum(a['assessment']['checks'][key]['status']==b['assessment']['checks'][key]['status'] for a,b in pairs for key in pilot.TASK_KEYS),
        comparable_tasks=5*len(pairs),
        ling_zeroes_recovered=[r['index'] for r in valid if prior[r['index']]['coverage']==0 and r['coverage']>0],
        reported_cost_usd=sum(u.get('cost', 0) or 0 for u in usage),
        reasoning_tokens=sum(u.get('completion_tokens_details', {}).get('reasoning_tokens', 0) for u in usage),
        input_tokens=sum(u.get('prompt_tokens', 0) for u in usage), output_tokens=sum(u.get('completion_tokens', 0) for u in usage),
        median_request_seconds=statistics.median(r['seconds'] for r in results),
        wall_seconds=(datetime.fromisoformat(manifest['finished_at'])-datetime.fromisoformat(manifest['started_at'])).total_seconds(),
        retries=0, failures=[dict(index=r['index'], error=r.get('error')) for r in results if r['status']!='screened'])
    if valid:
        metrics['cost_per_usable_assessment_usd']=metrics['reported_cost_usd']/len(valid)
        metrics['mean_absolute_coverage_difference']=statistics.fmean(abs(a['coverage']-b['coverage']) for a,b in pairs)
    pilot.write(output / 'metrics.json', metrics)
    pilot.write(output / 'results.json', results)
    lines = ['# GPT-OSS 120B versus Ling pilot assessments', '',
        'Same 20 jobs, frozen Ling-extracted checklists, candidate evidence and lenient rubric. '
        'GPT-OSS uses Near AI, low reasoning and native JSON schema. It does not re-extract the tasks. '
        'Coverage is calculated in code: demonstrated=1, transferable=0.75, not evidenced=0. '
        'Priority requires >=80 and no unsupported essential task/credential gate. Unknown current '
        'location, work rights and travel remain flags. ★ means priority; ! means eligibility review.', '',
        'This isolates assessment differences on fixed tasks, not the full extraction-plus-assessment '
        'pipeline or model weights alone. Ling disabled reasoning; GPT-OSS uses low reasoning. '
        'The original Ling pilot had eligibility placeholders; this run consistently uses the saved cleaned '
        'eligibility list and current code policy. Original Ling raw outputs remain unchanged. '
        'Neither model is ground truth. This reused sample is not an independent accuracy benchmark.', '',
        '| Job | Ling coverage | GPT-OSS coverage | GPT-OSS decision |', '|---|---:|---:|---|']
    for result in results:
        a = prior[result['index']]
        title = result['title'].replace('|', '\\|')
        lines.append(f"| [{title}](gpt_oss/{result['index']}.md) | {a['coverage']} | {result.get('coverage', 'FAILED')} | {result.get('decision','failed')} |")
        details = [f'# {result["title"]}', '', f"[Original posting]({result['url']})", '']
        if result['status']=='screened':
            details += [f"Coverage {result['coverage']}; {result['decision']}.", '', 'Eligibility flags:', '',
                        '```json',json.dumps(result['eligibility_flags'],indent=2),'```']
            for key in pilot.TASK_KEYS:
                task=result['checklist']['tasks'][key];check=result['assessment']['checks'][key]
                details += ['',f"## {key}: {task['task']}",'',f"{check['status']}; essential: {task['essential']}. {check['reason']}"]
                for source in check['evidence_ids']:
                    details += ['',f"**{source}**: {result['actual_source_text'][source]}"]
        else: details += [result['error']]
        (output/'gpt_oss'/f"{result['index']}.md").write_text('\n'.join(details)+'\n')
    lines += ['', '## Metrics', '', '```json', json.dumps(metrics,indent=2), '```', '',
        'GPT-OSS cost covers 20 assessments only. The saved Ling cost includes extraction, assessment '
        'and four recovered extraction failures, so full-pilot bills are not a like-for-like price comparison. '
        'Prompt lengths, cache behavior, provider precision and reasoning also differ. Raw usage and '
        'endpoint pricing are retained. No local GPU, default model or production grade changes.']
    for name in ['cost_comparison.json','saved_grades_integrity.json','review_notes.json']:
        if (output/name).exists():lines += ['',f'## {name}','','```json',(output/name).read_text().strip(),'```']
    (output/'comparison.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(metrics),flush=True)
    return metrics


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    source=json.loads((SOURCE/'manifest.json').read_text())
    evidence=json.loads((SOURCE/'inputs/evidence.json').read_text())
    background=json.loads((SOURCE/'inputs/background.json').read_text())
    output=PROJECT_DIR/'generated_experiments/gpt_oss_pilot'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    (output/'inputs').mkdir(parents=True);(output/'gpt_oss').mkdir()
    for name in ['inventory.yaml','evidence.json','background.json']:
        (output/'inputs'/name).write_bytes((SOURCE/'inputs'/name).read_bytes())
    pilot.write(output/'inputs/source_manifest.json',source)
    jobs=[]
    for job in source['jobs']:
        prior=json.loads((SOURCE/'jobs'/job['index']/'result.json').read_text())
        if prior['status']!='screened':raise ValueError('Source Ling result incomplete')
        checklist=pilot.validate_checklist(prior['checklist'])
        verified=pilot.calculate(checklist,prior['assessment'],evidence)
        if verified['coverage']!=prior['coverage'] or verified['decision']!=prior['decision']:
            raise ValueError('Scoring policy drift; source is not comparable')
        posting=json.loads((SOURCE/'inputs'/f"{job['index']}.json").read_text())
        if hashlib.sha256(posting['posting_text'].encode()).hexdigest()!=job['posting_sha256']:
            raise ValueError('Frozen posting changed')
        prompt=source['assessment_instructions']+'\nFIXED TASKS:\n'+json.dumps(checklist['tasks'])+'\nELIGIBILITY CONDITIONS:\n'+json.dumps({f'E{i}':c for i,c in enumerate(checklist['eligibility'],1)})+'\nPOSTING:\n'+posting['posting_text']+'\nBACKGROUND:\n'+json.dumps(background)+'\nACCOMPLISHMENT EVIDENCE:\n'+json.dumps(evidence)
        (output/'inputs'/f"{job['index']}.prompt.txt").write_text(prompt)
        pilot.write(output/'inputs'/f"{job['index']}.posting.json",posting)
        pilot.write(output/'inputs'/f"{job['index']}.checklist.json",checklist)
        pilot.write(output/'inputs'/f"{job['index']}.ling_result.json",prior)
        jobs.append(dict(job,prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest()))
    manifest=dict(state='prepared',model=MODEL,provider=PROVIDER,source=str(SOURCE),jobs=jobs,
        settings=dict(temperature=0,reasoning={'effort':'low'},max_tokens=8192,format='native JSON schema',concurrency=3,retries=0),
        inventory_sha256=hashlib.sha256((output/'inputs/inventory.yaml').read_bytes()).hexdigest(),
        method='Fixed saved checklists; assessment only; no extraction or production writes')
    pilot.write(output/'manifest.json',manifest)
    print(f'Experiment: {output}',flush=True)
    if not args.execute:return
    if not resume_models.openrouter_key():raise ValueError('OpenRouter key is not configured')
    response=requests.get(f'{resume_models.OPENROUTER_URL}/models/openai/gpt-oss-120b/endpoints',timeout=30)
    response.raise_for_status();pilot.write(output/'endpoints_snapshot.json',response.json())
    with (PROJECT_DIR/'generated_search_requests/grading.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        before=saved_grades();pilot.write(output/'inputs/all_saved_grades_before.json',before)
        manifest.update(state='running',started_at=datetime.now(timezone.utc).isoformat());pilot.write(output/'manifest.json',manifest)
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(lambda job:request(output,job,evidence),jobs))
            manifest['state']='completed'
        except BaseException:
            manifest['state']='interrupted';raise
        finally:
            after=saved_grades();pilot.write(output/'saved_grades_integrity.json',dict(all_saved_grades_unchanged=before==after,
                before_sha256=digest(before),after_sha256=digest(after),before_count=len(before),after_count=len(after)))
            manifest['finished_at']=datetime.now(timezone.utc).isoformat();pilot.write(output/'manifest.json',manifest)
            if manifest['state']=='completed':report(output)
            assert before==after,'Production grades changed during test'
            print('Saved grades unchanged:',before==after,flush=True)


if __name__=='__main__':main()
