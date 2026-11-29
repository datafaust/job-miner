"""Rebuild a paired report from saved experiment artifacts; no inference."""
import argparse
import json
from pathlib import Path


def cell(value):
    return str(value).replace('|', '\\|').replace('\n', ' ')


def compare(directory):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text())
    lines = ['# Thinking enabled vs disabled', '',
             f"Model: `{manifest['model']}`. State: {manifest['state']}.", '',
             'Score delta is disabled minus enabled. Higher scores do not imply better judgments.',
             'Review citations, domain gaps and requirement coverage manually; requirements may differ between runs.', '',
             '| Job | On score / tier | Off score / tier | Delta | On / off seconds | On / off generated tokens |',
             '|---|---|---|---|---|---|']
    details = []
    totals = {condition: dict(attempted=0, valid=0, seconds=0) for condition in ('thinking_on', 'thinking_off')}
    for job in manifest['jobs']:
        pair = []
        for condition in ('thinking_on', 'thinking_off'):
            path = directory / condition / f"{job['index']}.json"
            result = json.loads(path.read_text()) if path.exists() else {'status': 'not run'}
            pair.append(result)
            if path.exists():
                totals[condition]['attempted'] += 1
                totals[condition]['valid'] += result['status'] == 'graded'
                totals[condition]['seconds'] += result.get('duration_seconds', 0)
        def score(result):
            g = result.get('grade')
            return f"{g['score']} / {g['tier']}" if g else result['status']
        def seconds(result):
            return f"{result['duration_seconds']:.1f}" if 'duration_seconds' in result else '—'
        def tokens(result):
            return str(result.get('metrics', {}).get('eval_count', '—'))
        on, off = pair
        delta = off['grade']['score'] - on['grade']['score'] if 'grade' in on and 'grade' in off else '—'
        lines.append(f"| {cell(job['title'])} | {score(on)} | {score(off)} | {delta} | {seconds(on)} / {seconds(off)} | {tokens(on)} / {tokens(off)} |")
        details += ['', f"## {cell(job['title'])}", '', f"Job: `{job['job_key']}`", '']
        for label, result in zip(('Thinking enabled', 'Thinking disabled'), pair):
            details += [f'### {label}', '', f"Status: {result['status']}", '']
            if result.get('error'):
                details += [f"Error: {cell(result['error'])}", '']
            if 'grade' in result:
                details += ['```json', json.dumps(result['grade'], ensure_ascii=False, indent=2), '```', '']
            if 'metrics' in result:
                details += ['Ollama metrics:', '', '```json', json.dumps(result['metrics'], indent=2), '```', '']
            if result.get('gpu'):
                gpu = result['gpu']
                details += ['GPU measurements (whole GPU during this request, not isolated model energy):', '',
                            '```json', json.dumps(dict(grading=gpu.get('grading'), errors=gpu.get('monitoring_errors')), indent=2), '```', '']
    lines += ['', '## Run totals', '']
    for condition, total in totals.items():
        lines.append(f"- {condition}: {total['valid']}/{total['attempted']} valid; {total['seconds']:.1f}s total request time.")
    lines += ['', 'Times include model loading and exclude cooldown. Generation counts may include thinking tokens; they are not a measured reasoning/answer split.',
              'Raw responses, pre-validation answers, validated assessments and final tool-adjusted assessments are retained in the result folders.',
              'Missing results remain marked as not run. No quality winner is inferred from scores alone.']
    report = directory / 'comparison.md'
    report.write_text('\n'.join(lines + details) + '\n', encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    print(compare(parser.parse_args().run_dir))


if __name__ == '__main__':
    main()
