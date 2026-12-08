"""Full GPT-OSS screening pilot: fresh jobs, own task extraction, separate results."""
import argparse
import json

import requests
from experiments.ling_pilot import run as pilot
from experiments.ling_pilot.compare_gpt_oss import MODEL, PROVIDER
from job_tools import resume_models


def infer(output, name, prompt, contract):
    payload = {'model': MODEL.removeprefix('openrouter/'), 'provider': PROVIDER,
        'messages': [{'role': 'user', 'content': prompt}], 'temperature': 0,
        'reasoning': {'effort': 'low'}, 'max_tokens': 8192,
        'response_format': {'type': 'json_schema', 'json_schema': {'name': name, 'strict': True, 'schema': contract}}}
    pilot.write(output / f'{name}.request.json', payload)
    (output / f'{name}.prompt.txt').write_text(prompt)
    response = requests.post(f'{resume_models.OPENROUTER_URL}/chat/completions',
        headers={'Authorization': f'Bearer {resume_models.openrouter_key()}'}, json=payload, timeout=120)
    response.raise_for_status()
    raw = response.json()
    pilot.write(output / f'{name}.response.json', raw)
    choice = raw['choices'][0]
    if choice.get('finish_reason') == 'length':
        raise ValueError(f'{name}: length-limited response')
    answer = json.loads(choice['message']['content'])
    pilot.write(output / f'{name}.raw.json', answer)
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--limit', type=int, default=20)
    parser.add_argument('--seed', type=int, default=43)
    args = parser.parse_args()
    if not 1 <= args.limit <= 100:
        parser.error('--limit must be between 1 and 100')
    output, manifest, evidence, background = pilot.prepare(args.limit, args.seed,
        model=MODEL, provider=PROVIDER, family='gpt_oss_full_pilot')
    manifest['rubric_version'] = 'lenient-five-task-full-pilot-v1'
    manifest['settings'].update(reasoning={'effort': 'low'}, malformed_output_retries=0)
    manifest['method'] = 'GPT-OSS extracts tasks without candidate data, freezes them, then assesses the same job. No Ling inference or checklists.'
    manifest['planned_review'] = 'Inspect all priority/eligibility-review jobs and at least three lower-ranked technical roles; check extraction, evidence claims and false negatives. Existing grades are sampling strata only.'
    pilot.write(output / 'manifest.json', manifest)
    print(f'Full GPT-OSS pilot: {output}', flush=True)
    if not args.execute:
        return 0
    if not resume_models.openrouter_key():
        raise ValueError('OpenRouter key is not configured')
    response = requests.get(f'{resume_models.OPENROUTER_URL}/models/openai/gpt-oss-120b/endpoints', timeout=30)
    response.raise_for_status()
    pilot.write(output / 'endpoints_snapshot.json', response.json())
    return pilot.execute(output, manifest, evidence, background, infer=infer)


if __name__ == '__main__':
    raise SystemExit(main())
