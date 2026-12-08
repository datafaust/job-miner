"""Run Ling against the frozen checklist experiment; never persist job grades."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import statistics
import time

from experiments.fit_checklist.run import validate, schema
from experiments.fit_model_comparison.run import saved_grades, digest
from experiments.fit_thinking.run import write_json
from job_miner.cli import grade
from job_miner.paths import PROJECT_DIR
from job_tools import resume_models

SOURCE=PROJECT_DIR/'generated_experiments/fit_checklist/20261201T014056687075Z'
MODEL='openrouter/inclusionai/ling-3.0-flash'
PROVIDER={'only':['antdigital'],'require_parameters':True}


def evaluate(output,job,evidence,reasoning_off=False,structured=False):
    name=job['index'];folder=output/'ling';folder.mkdir(exist_ok=True)
    result=dict(index=name,job_key=job['job_key'],model=MODEL,status='failed')
    started=time.monotonic()
    try:
        prompt=(output/'inputs'/f'{name}.prompt.txt').read_text()
        payload=dict(model=MODEL.removeprefix('openrouter/'),provider=PROVIDER,
            messages=[dict(role='user',content=prompt)],response_format={'type':'json_object'},
            temperature=0,max_tokens=8192)
        if reasoning_off:payload['reasoning']={'enabled':False}
        if structured:
            contract=schema(evidence)
            for item in contract['properties']['checks']['properties'].values():
                item['properties']['reason'].update(minLength=1,maxLength=300)
            payload['response_format']={'type':'json_schema','json_schema':{
                'name':'fixed_checklist','strict':True,'schema':contract}}
        response=grade.requests.post(f'{resume_models.OPENROUTER_URL}/chat/completions',
            headers={'Authorization':f'Bearer {resume_models.openrouter_key()}'},
            json=payload,timeout=1200)
        response.raise_for_status();raw=response.json()
        write_json(folder/f'{name}.response.json',raw)
        result.update(provider=raw.get('provider'),usage=raw.get('usage'),returned_model=raw.get('model'))
        choice=raw['choices'][0]
        if choice.get('finish_reason')=='length':raise ValueError('Length-limited response')
        answer=json.loads(choice['message']['content'])
        write_json(folder/f'{name}.raw_assessment.json',answer)
        computed=validate(answer,job,evidence,strict_quotes=False)
        result.update(status='source_ids_valid',assessment=answer,**computed)
        result['actual_source_text']={c['id']:evidence[c['id']] for item in answer['checks'].values() for c in item['evidence']}
        try:
            validate(answer,job,evidence)
            result['strict_quotes_valid']=True
        except ValueError as error:
            result.update(strict_quotes_valid=False,strict_quote_error=str(error))
    except Exception as error:result['error']=str(error)
    finally:
        result['seconds']=time.monotonic()-started
        write_json(folder/f'{name}.json',result)
        print(f"Ling {name}: {result.get('coverage',result.get('error'))}; priority={result.get('priority')}; strict_quotes={result.get('strict_quotes_valid')}",flush=True)
    return result


def report(output):
    manifest=json.loads((output/'manifest.json').read_text());jobs=manifest['jobs']
    prior=json.loads((output/'inputs/prior_source_id_diagnostic.json').read_text())['records']
    previous={(r['provider'],r['index']):r for r in prior}
    ling=[json.loads((output/'ling'/f"{j['index']}.json").read_text()) for j in jobs]
    valid=[r for r in ling if r['status']=='source_ids_valid']
    def label(r):
        return f"{r['coverage']:g}{' ★' if r['priority'] else ''}" if r.get('status')=='source_ids_valid' else 'unavailable'
    lines=['# Ling versus Qwen14B and DeepSeek: fixed-checklist comparison','',
        'Same ten frozen jobs, five fixed tasks, evidence, prompts and scoring rules. '
        'Demonstrated=1, transferable=0.75, not evidenced=0; prioritize at >=80% unless an essential task '
        'is unevidenced or known eligibility needs confirmation. ★ marks priority. Coverage is an experimental '
        'calculation, not hiring probability. Saved Qwen/DeepSeek source-ID diagnostics are reused. '
        'Exact-quote results remain separate; known IDs do not prove semantic support. '
        'Ling uses Ant Digital; prior DeepSeek routing varied and local Qwen used schema constraints. '
        'No retries, repairs, additional baseline inference or production grade changes.','',
        '| Job | DeepSeek | Qwen14B | Ling |','|---|---:|---:|---:|']
    if manifest.get('reasoning_off'):
        lines.insert(2, 'Ling reasoning is explicitly disabled in this follow-up. Baselines used their original thinking settings; this tests a deployment configuration rather than controlling reasoning across models. Prompts, provider, output format, limits and scoring rules remain identical.\n')
    if manifest.get('structured'):
        lines.insert(2, 'Ling additionally uses native JSON-schema response format in this configuration. The checklist, prompt text, evidence, provider, total output budget and scoring rules remain unchanged. Prior remote baselines used JSON-object mode; local Qwen used a JSON schema.\n')
        lines[3]=lines[3].replace('output format, ','')
    for job,result in zip(jobs,ling):
        title=job['title'].replace('|','\\|')
        lines.append(f"| {title} | {label(previous['deepseek',job['index']])} | {label(previous['local',job['index']])} | {label(result)} |")
    metrics=dict(total=10,ling_valid_source_id_assessments=len(valid),
        ling_strict_quote_valid=sum(bool(r.get('strict_quotes_valid')) for r in ling),
        ling_priorities=[r['index'] for r in valid if r['priority']],
        ling_quote_warnings=sum(len(r.get('quote_warnings',[])) for r in ling),
        failures=[dict(index=r['index'],error=r.get('error')) for r in ling if r['status']!='source_ids_valid'],
        ling_reported_cost_usd=sum((r.get('usage') or {}).get('cost',0) or 0 for r in ling),
        ling_request_seconds=sum(r['seconds'] for r in ling),
        ling_median_request_seconds=statistics.median(r['seconds'] for r in ling))
    historical_cost=0
    for f in (output/'baseline_deepseek').glob('*.response.json'):
        historical_cost+=json.loads(f.read_text()).get('usage',{}).get('cost',0) or 0
    metrics['historical_deepseek_reported_cost_usd']=historical_cost
    if historical_cost:metrics['observed_cost_reduction_fraction']=1-metrics['ling_reported_cost_usd']/historical_cost
    for provider,name in [('deepseek','deepseek'),('local','qwen')]:
        pairs=[(previous[provider,r['index']],r) for r in valid if previous[provider,r['index']]['status']=='source_ids_valid']
        metrics[name]=dict(valid_pairs=len(pairs),priority_agreements=sum(a['priority']==b['priority'] for a,b in pairs),
            task_status_agreements=sum(a['assessment']['checks'][key]['status']==b['assessment']['checks'][key]['status'] for a,b in pairs for key in a['assessment']['checks']),
            comparable_tasks=5*len(pairs),
            ling_extra_priorities=[b['index'] for a,b in pairs if b['priority'] and not a['priority']],
            ling_missed_priorities=[b['index'] for a,b in pairs if a['priority'] and not b['priority']])
        if pairs:metrics[name]['mean_absolute_coverage_difference']=statistics.fmean(abs(a['coverage']-b['coverage']) for a,b in pairs)
    write_json(output/'metrics.json',metrics)
    lines+=['','## Metrics','','```json',json.dumps(metrics,indent=2),'```','',
        'Cost is measured billed usage for these requests, not equal-token unit pricing. Reasoning lengths, '
        'routing, caching and discounts differ. Historical DeepSeek includes a truncated request. '
        'Qwen electricity cost is unmeasured. This reused development sample has no previous strong fits; '
        'DeepSeek agreement does not establish correctness or held-out performance.']
    for file in ['saved_grades_integrity.json','review_notes.json']:
        if (output/file).exists():lines+=['',f'## {file}','','```json',(output/file).read_text().strip(),'```']
    (output/'comparison.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(metrics),flush=True)
    return metrics


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--reasoning-off',action='store_true',help='Separate follow-up disabling Ling reasoning')
    parser.add_argument('--structured',action='store_true',help='Use native JSON schema for a separate follow-up')
    args=parser.parse_args()
    source=json.loads((SOURCE/'manifest.json').read_text())
    evidence=json.loads((SOURCE/'inputs/evidence.json').read_text())
    output=PROJECT_DIR/'generated_experiments/fit_checklist_ling'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    (output/'inputs').mkdir(parents=True)
    for f in (SOURCE/'inputs').iterdir():
        if f.name=='all_saved_grades_before.json':continue
        (output/'inputs'/f.name).write_bytes(f.read_bytes())
    write_json(output/'inputs/source_manifest.json',source)
    (output/'inputs/prior_source_id_diagnostic.json').write_bytes((SOURCE/'source_id_diagnostic.json').read_bytes())
    (output/'baseline_deepseek').mkdir()
    for f in (SOURCE/'deepseek').glob('*.response.json'):(output/'baseline_deepseek'/f.name).write_bytes(f.read_bytes())
    for job in source['jobs']:
        prompt=(output/'inputs'/f"{job['index']}.prompt.txt").read_bytes()
        assert hashlib.sha256(prompt).hexdigest()==job['prompt_sha256'],'Frozen prompt changed'
    response=grade.requests.get(f"{resume_models.OPENROUTER_URL}/models/inclusionai/ling-3.0-flash/endpoints",timeout=30)
    response.raise_for_status();endpoints=response.json()
    write_json(output/'endpoints_snapshot.json',endpoints)
    manifest=dict(state='prepared',source=str(SOURCE),jobs=source['jobs'],model=MODEL,provider=PROVIDER,
        settings=dict(temperature=0,max_tokens=8192,response_format={'type':'json_object'}),
        points=source['points'],threshold=source['threshold'],retries=0,
        same_prompts_as_prior=True,primary_comparison='source IDs, computed coverage and priority; strict quotes reported separately')
    manifest['reasoning_off']=args.reasoning_off
    if args.reasoning_off:manifest['settings']['reasoning']={'enabled':False}
    manifest['structured']=args.structured
    if args.structured:
        contract=schema(evidence)
        for item in contract['properties']['checks']['properties'].values():
            item['properties']['reason'].update(minLength=1,maxLength=300)
        manifest['settings']['response_format']={'type':'json_schema','json_schema':{
            'name':'fixed_checklist','strict':True,'schema':contract}}
    write_json(output/'manifest.json',manifest)
    print(f'Experiment: {output}',flush=True)
    if not args.execute:return
    if not resume_models.openrouter_key():raise ValueError('OpenRouter key is not configured')
    with (PROJECT_DIR/'generated_search_requests/grading.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        before=saved_grades();write_json(output/'inputs/all_saved_grades_before.json',before)
        manifest.update(state='running',started_at=datetime.now(timezone.utc).isoformat())
        write_json(output/'manifest.json',manifest)
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(lambda job:evaluate(output,job,evidence,args.reasoning_off,args.structured),source['jobs']))
            manifest['state']='completed'
        except BaseException:
            manifest['state']='interrupted';raise
        finally:
            after=saved_grades()
            write_json(output/'saved_grades_integrity.json',dict(all_saved_grades_unchanged=before==after,
                before_sha256=digest(before),after_sha256=digest(after),before_count=len(before),after_count=len(after)))
            manifest['finished_at']=datetime.now(timezone.utc).isoformat()
            write_json(output/'manifest.json',manifest)
            if manifest['state']=='completed':report(output)
            assert before==after,'Production grades changed during experiment'
            print('Saved grades unchanged:',before==after,flush=True)


if __name__=='__main__':main()
