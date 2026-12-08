"""Solar on the frozen full GPT-OSS sample; isolated artifacts, no grade writes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import shutil
import time

import requests
from experiments.ling_pilot import run as pilot
from job_tools import resume_models

SOURCE = pilot.PROJECT_DIR / 'generated_experiments/gpt_oss_full_pilot/20261201T032508775648Z'
MODEL = 'upstage/solar-mini-4-5'
PROVIDER = {'only': ['upstage'], 'require_parameters': True, 'allow_fallbacks': False}
CORRECTION = '''\nNormalize actual posting requirements into portable capabilities. Employer-specific
product and team names are context, never prerequisite prior experience with that
employer. Distinguish required qualifications from preferences; do not promote
preferences into mandatory tasks or restrictions. Do not add responsibilities or
requirements absent from the posting. Credit concrete transferable experience
while stating its limits; exposure or prototypes do not prove production ownership.'''


def infer(output, name, prompt, contract):
    # Apply the same single focused correction in both stages, before posting data.
    prompt = prompt.replace('\nPOSTING:\n', CORRECTION + '\nPOSTING:\n', 1)
    payload = dict(model=MODEL, provider=PROVIDER, temperature=0,
        reasoning={'enabled': False}, max_tokens=8192,
        messages=[dict(role='user', content=prompt)],
        response_format={'type': 'json_schema', 'json_schema': {
            'name': name, 'strict': True, 'schema': contract}})
    pilot.write(output / f'{name}.request.json', payload)
    (output / f'{name}.prompt.txt').write_text(prompt)
    start = time.monotonic()
    try:
        response = requests.post(f'{resume_models.OPENROUTER_URL}/chat/completions',
            headers={'Authorization': f'Bearer {resume_models.openrouter_key()}'},
            json=payload, timeout=120)
        # Retain even HTTP errors or non-JSON responses, with no retry or repair.
        (output / f'{name}.response.txt').write_text(response.text)
        pilot.write(output / f'{name}.http.json', {'status': response.status_code})
        try:
            raw = response.json()
            pilot.write(output / f'{name}.response.json', raw)
        except ValueError:
            response.raise_for_status()
            raise
        response.raise_for_status()
        if raw.get('error'):
            raise ValueError(str(raw['error']))
        if raw.get('provider') != 'Upstage':
            raise ValueError(f"Unexpected provider: {raw.get('provider')}")
        choice = raw['choices'][0]
        if choice.get('finish_reason') != 'stop':
            raise ValueError(f"Unexpected finish reason: {choice.get('finish_reason')}")
        answer = json.loads(choice['message']['content'])
        pilot.write(output / f'{name}.raw.json', answer)
        return answer
    finally:
        pilot.write(output / f'{name}.timing.json', {'seconds': time.monotonic()-start})


def summarize(output):
    stages = {}
    for stage in ['checklist', 'assessment']:
        raws = [json.loads(p.read_text()) for p in output.glob(f'jobs/*/{stage}.response.json')]
        usage = [r.get('usage') or {} for r in raws]
        stages[stage] = dict(responses=len(raws),
            actual_cost_usd=sum(u.get('cost') or 0 for u in usage),
            missing_cost_responses=sum('cost' not in u for u in usage),
            input_tokens=sum(u.get('prompt_tokens', 0) for u in usage),
            output_tokens=sum(u.get('completion_tokens', 0) for u in usage),
            reasoning_tokens=sum((u.get('completion_tokens_details') or {}).get('reasoning_tokens', 0) for u in usage),
            providers=sorted({r.get('provider', 'unknown') for r in raws}),
            models=sorted({r.get('model', 'unknown') for r in raws}))
    pilot.write(output / 'stage_costs.json', stages)
    prior = {r['index']: r for r in json.loads((SOURCE/'results.json').read_text())}
    baseline = {r['job_key']: r for r in json.loads((SOURCE/'inputs/all_saved_grades_before.json').read_text())}
    results = json.loads((output/'results.json').read_text())
    rows = []
    for r in sorted(results, key=lambda r:r['index']):
        b = baseline.get(r['job_key'])
        if b and not b['model'].startswith('openrouter/deepseek/'):
            b = None
        rows.append(dict(index=r['index'], title=r['title'], solar_coverage=r.get('coverage'),
            solar_decision=r.get('decision','failed'), solar_error=r.get('error'),
            gpt_oss_coverage=prior[r['index']].get('coverage'),
            gpt_oss_decision=prior[r['index']].get('decision','failed'), deepseek=b))
    pilot.write(output/'comparison.json', rows)
    pilot.write(output/'validation_errors.json', [dict(index=r['index'],error=r['error']) for r in results if r['status']!='screened'])
    lines = ['# Solar versus saved GPT-OSS and DeepSeek', '',
        'Same frozen 20 jobs and candidate evidence. This compares model-plus-prompt configurations, '
        'not models alone: Solar receives the portable-capability correction in both stages; GPT-OSS did not. '
        'Scoring, schemas, five-task constraint and eligibility safeguards are unchanged. No retries or repairs.', '',
        'DeepSeek scores below are saved production results under an older, stricter domain-sensitive rubric '
        '(prompt versions retained in comparison.json). They are not five-task coverage and are not numerically '
        'comparable. Agreement is diagnostic, not ground-truth accuracy. No other models were rerun.', '',
        '| ID / job | Solar coverage / decision | GPT-OSS coverage / decision | Saved DeepSeek score / tier |',
        '|---|---|---|---|']
    for r in rows:
        b=r['deepseek']
        lines.append(f"| {r['index']} {r['title']} | {r['solar_coverage']} / {r['solar_decision']} | {r['gpt_oss_coverage']} / {r['gpt_oss_decision']} | {str(b['score'])+' / '+b['tier'] if b else 'unavailable'} |")
    metrics=json.loads((output/'metrics.json').read_text())
    lines += ['', f"Actual API usage charges: extraction ${stages['checklist']['actual_cost_usd']:.8f}; "
        f"assessment ${stages['assessment']['actual_cost_usd']:.8f}; total ${metrics['reported_cost_usd']:.8f}. "
        f"Wall runtime {metrics['wall_seconds']:.1f}s. GPT-OSS: $0.00760647, about 131s, 18/20 valid.", '',
        'Advertised Upstage prices at preflight: $0.01/M input, $0.04/M output, $0.001/M cache reads. '
        'These are advertised rates; actual charges above come from response usage.cost, including failed validations. '
        'Raw token/cache counts, provider identities and request settings are retained per response.', '',
        '[Manual review](review_notes.json) · [Integrity check](saved_grades_integrity.json) · [Stage costs](stage_costs.json)']
    (output/'comparison.md').write_text('\n'.join(lines)+'\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    source=json.loads((SOURCE/'manifest.json').read_text())
    output=pilot.PROJECT_DIR/'generated_experiments/solar_pilot'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output.mkdir(parents=True)
    shutil.copytree(SOURCE/'inputs', output/'inputs')
    # Hash every source artifact so preservation is independently checkable.
    hashes={str(p.relative_to(SOURCE)):hashlib.sha256(p.read_bytes()).hexdigest() for p in SOURCE.rglob('*') if p.is_file()}
    pilot.write(output/'source_hashes.json',hashes)
    pilot.write(output/'source_manifest.json',source)
    manifest=dict(source, state='prepared', model='openrouter/'+MODEL, label='Solar Mini 4.5',
        provider=PROVIDER, source=str(SOURCE), rubric_version='lenient-portable-capabilities-v1',
        extraction_instructions=pilot.EXTRACT+CORRECTION, assessment_instructions=pilot.ASSESS+CORRECTION,
        method='Frozen full GPT-OSS sample; Solar candidate-independent extraction and assessment; no production writes.')
    for key in ['started_at','finished_at']:manifest.pop(key,None)
    manifest['settings']=dict(temperature=0, reasoning={'enabled':False},max_tokens=8192,
        response_format='native JSON schema', timeout_seconds=120, concurrency=3,malformed_output_retries=0)
    pilot.write(output/'manifest.json',manifest)
    print(f'Solar pilot: {output}',flush=True)
    if not args.execute:return 0
    if not resume_models.openrouter_key():raise ValueError('No OpenRouter key')
    endpoint=requests.get(f'{resume_models.OPENROUTER_URL}/models/{MODEL}/endpoints',timeout=30)
    endpoint.raise_for_status();data=endpoint.json();pilot.write(output/'endpoints_snapshot.json',data)
    models=requests.get(f'{resume_models.OPENROUTER_URL}/models',timeout=30)
    models.raise_for_status();model=next(m for m in models.json()['data'] if m['id']==MODEL)
    pilot.write(output/'model_snapshot.json',model)
    ep=next(e for e in data['data']['endpoints'] if e['provider_name']=='Upstage')
    required={'temperature','reasoning','response_format','structured_outputs','max_tokens'}
    if ep['status']!=0 or not required.issubset(ep['supported_parameters']):raise ValueError('Provider controls unavailable')
    if model.get('reasoning',{}).get('mandatory',True):raise ValueError('Reasoning cannot be disabled')
    if float(ep['pricing']['prompt'])>1e-8 or float(ep['pricing']['completion'])>4e-8:raise ValueError('Advertised price increased')
    evidence=json.loads((output/'inputs/evidence.json').read_text())
    background=json.loads((output/'inputs/background.json').read_text())
    code=pilot.execute(output,manifest,evidence,background,infer=infer)
    summarize(output)
    assert hashes=={str(p.relative_to(SOURCE)):hashlib.sha256(p.read_bytes()).hexdigest() for p in SOURCE.rglob('*') if p.is_file()},'Source artifacts changed'
    pilot.write(output/'source_integrity.json',{'all_source_artifacts_unchanged':True,'files':len(hashes)})
    return code


if __name__=='__main__':raise SystemExit(main())
