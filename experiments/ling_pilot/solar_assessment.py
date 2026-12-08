"""One assessment-only Solar correction on frozen Solar-v1 tasks; no grade writes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil

import requests
from experiments.ling_pilot import run as pilot, solar

SOURCE = pilot.PROJECT_DIR / 'generated_experiments/solar_pilot/20261201T033710397968Z'
ASSESSMENT_CORRECTION = '''\nASSESSMENT CLARIFICATION: Match each fixed task to its portable function first.
Read the full accomplishment inventory before concluding that evidence is absent.
Employer product/team names, exact tools, datasets and business-user names do not
require prior work at that employer. Do not require an unstated production scope.
For a composite task, separate the concrete evidenced function from the remaining
domain, scale or production gap: use transferable when adjacent documented work
supports the function but a substantive part is unproven. Use not_evidenced only
when no concrete relevant work supports that portable function; generic teamwork
or analytics alone still cannot establish specialist work. Use demonstrated only
when the cited evidence establishes the core function, not merely one fragment.
State the actual limits accurately: projects remain projects, pilots remain
pilots, exposure is not proven production ownership, and missing detail is not
proof that work was never done. Do not invent activities, responsibilities or
requirements. Cite only sources that actually support the chosen label.'''


def infer(output, name, prompt, contract):
    if name == 'checklist':
        frozen = SOURCE/'jobs'/output.name/'checklist.json'
        pilot.write(output/'checklist_reuse.json', dict(source=str(frozen),
            sha256=hashlib.sha256(frozen.read_bytes()).hexdigest(), paid_extraction=False))
        return json.loads(frozen.read_text())
    if name != 'assessment':
        raise ValueError(f'Unexpected stage: {name}')
    prompt = prompt.replace('\nPOSTING:\n', ASSESSMENT_CORRECTION+'\nPOSTING:\n', 1)
    return solar.infer(output, name, prompt, contract)


def hashes(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def summarize(output):
    solar.summarize(output)
    prior={r['index']:r for r in json.loads((SOURCE/'results.json').read_text())}
    rows=json.loads((output/'comparison.json').read_text())
    for r in rows:
        old=prior[r['index']]
        r.update(solar_v1_coverage=old.get('coverage'), solar_v1_decision=old.get('decision','failed'))
    pilot.write(output/'comparison.json',rows)
    metrics=json.loads((output/'metrics.json').read_text())
    lines=['# Solar targeted assessment correction', '',
        'Same 20 frozen postings, candidate evidence and Solar-v1 checklists. Only assessment instructions change. '
        'No new extraction calls or checklist edits. Scores and eligibility safeguards are unchanged. '
        'Temperature zero does not guarantee identical inference across runs; this is a development comparison, not causal proof.', '',
        '| ID / job | Solar v1 | Corrected Solar | GPT-OSS | DeepSeek v4 score / tier |',
        '|---|---|---|---|---|']
    for r in rows:
        b=r['deepseek']
        lines.append(f"| {r['index']} {r['title']} | {r['solar_v1_coverage']} / {r['solar_v1_decision']} | "
            f"{r['solar_coverage']} / {r['solar_decision']} | {r['gpt_oss_coverage']} / {r['gpt_oss_decision']} | "
            f"{str(b['score'])+' / '+b['tier'] if b else 'unavailable'} |")
    lines += ['', f"Valid: {metrics['screened']}/20; priorities: {metrics['priority']}; eligibility reviews: "
        f"{metrics['eligibility_review']}; failures: {metrics['failed']}. New extraction cost $0; actual assessment "
        f"and total API usage cost ${metrics['reported_cost_usd']:.9f}; wall time {metrics['wall_seconds']:.1f}s.", '',
        'Prior Solar full workflow cost $0.002685078 including $0.000651570 extraction; '
        'GPT-OSS full workflow cost $0.007606470 and took about 131s. This rerun pays for assessment only, '
        'so its bill/runtime must not be compared as a new full workflow. No retries or repairs.', '',
        'GPT-OSS comparison is model-plus-prompt configuration comparison. DeepSeek v4 used an older '
        'stricter domain-sensitive rubric and model-generated scores, not deterministic five-task coverage. '
        'Agreement is diagnostic, not ground truth; no DeepSeek or GPT-OSS calls were made.', '',
        'Advertised Upstage prices: $0.01/M input, $0.04/M output, $0.001/M cache reads. '
        'Actual charges above come from returned usage.cost; stage_costs.json includes tokens/provider and missing-cost counts.', '',
        '[Manual review](review_notes.json) · [Integrity](saved_grades_integrity.json) · [Stage costs](stage_costs.json)']
    (output/'comparison.md').write_text('\n'.join(lines)+'\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    source=json.loads((SOURCE/'manifest.json').read_text())
    output=pilot.PROJECT_DIR/'generated_experiments/solar_pilot'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output.mkdir(parents=True)
    shutil.copytree(SOURCE/'inputs',output/'inputs')
    snapshots={str(root):hashes(root) for root in [SOURCE,solar.SOURCE]}
    pilot.write(output/'source_hashes.json',snapshots)
    pilot.write(output/'source_manifest.json',source)
    manifest=dict(source,state='prepared',source=str(SOURCE),rubric_version='lenient-portable-assessment-v2',
        extraction_mode='Reused frozen Solar-v1 checklists; zero extraction calls',
        assessment_instructions=pilot.ASSESS+ASSESSMENT_CORRECTION+solar.CORRECTION,
        assessment_correction=ASSESSMENT_CORRECTION,
        method='Assessment-only on identical Solar-v1 tasks and evidence; no production writes.')
    for key in ['started_at','finished_at']:manifest.pop(key,None)
    pilot.write(output/'manifest.json',manifest)
    print(f'Solar assessment correction: {output}',flush=True)
    if not args.execute:return 0
    if not solar.resume_models.openrouter_key():raise ValueError('No OpenRouter key')
    response=requests.get(f'{solar.resume_models.OPENROUTER_URL}/models/{solar.MODEL}/endpoints',timeout=30)
    response.raise_for_status();data=response.json();pilot.write(output/'endpoints_snapshot.json',data)
    response=requests.get(f'{solar.resume_models.OPENROUTER_URL}/models',timeout=30)
    response.raise_for_status();model=next(m for m in response.json()['data'] if m['id']==solar.MODEL)
    pilot.write(output/'model_snapshot.json',model)
    ep=next(e for e in data['data']['endpoints'] if e['provider_name']=='Upstage')
    required={'temperature','reasoning','response_format','structured_outputs','max_tokens'}
    if ep['status']!=0 or not required.issubset(ep['supported_parameters']):raise ValueError('Provider controls unavailable')
    if model.get('reasoning',{}).get('mandatory',True):raise ValueError('Reasoning cannot be disabled')
    if float(ep['pricing']['prompt'])>1e-8 or float(ep['pricing']['completion'])>4e-8:raise ValueError('Advertised price increased')
    evidence=json.loads((output/'inputs/evidence.json').read_text())
    background=json.loads((output/'inputs/background.json').read_text())
    # Validate all frozen scoring inputs before any paid call.
    for job in manifest['jobs']:
        r=json.loads((SOURCE/'jobs'/job['index']/'result.json').read_text())
        computed=pilot.calculate(pilot.validate_checklist(r['checklist']),r['assessment'],evidence)
        if computed['coverage']!=r['coverage'] or computed['decision']!=r['decision']:raise ValueError('Scoring drift')
    code=pilot.execute(output,manifest,evidence,background,infer=infer)
    summarize(output)
    assert all(hashes(Path(root))==value for root,value in snapshots.items()),'Source artifacts changed'
    pilot.write(output/'source_integrity.json',dict(all_source_artifacts_unchanged=True))
    return code


if __name__=='__main__':raise SystemExit(main())
