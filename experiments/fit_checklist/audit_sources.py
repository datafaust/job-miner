"""Post-hoc source-ID diagnostic. Does not repair model task labels or reasoning."""
import argparse
import json
from pathlib import Path
import statistics
from experiments.fit_checklist.run import validate
from experiments.fit_thinking.run import write_json


def audit(output):
    manifest=json.loads((output/'manifest.json').read_text())
    evidence=json.loads((output/'inputs/evidence.json').read_text())
    records=[];pairs=[]
    lines=['## Source-ID diagnostic (post hoc)','',
        'Original strict quotation results remain above. For this separate diagnostic, '
        'validate task IDs, statuses and source IDs, but record quotation problems as warnings. '
        'Attach actual source text from the frozen inventory in code. No model labels, '
        'reasons or raw outputs are changed, no retries are made, and semantic support '
        'is NOT established merely by a valid source ID. This is a diagnostic of already '
        'generated output, not a fresh test of a source-ID-only prompt.','',
        '| Job | DeepSeek coverage | Qwen coverage | DeepSeek priority | Qwen priority |',
        '|---|---:|---:|---|---|']
    for job in manifest['jobs']:
        row=[]
        for provider in ['deepseek','local']:
            record=dict(index=job['index'],provider=provider,status='no_complete_assessment')
            raw=output/provider/f"{job['index']}.raw_assessment.json"
            if raw.exists():
                try:
                    answer=json.loads(raw.read_text())
                    record.update(validate(answer,job,evidence,strict_quotes=False),status='source_ids_valid',assessment=answer)
                    record['actual_source_text']={key:evidence[key] for item in answer['checks'].values() for key in [c['id'] for c in item['evidence']]}
                except (ValueError,KeyError,TypeError) as error:record.update(status='failed',error=str(error))
            records.append(record);row.append(record)
        a,b=row
        if a['status']==b['status']=='source_ids_valid':pairs.append((a,b))
        title=job['title'].replace('|','\\|')
        lines.append(f"| {title} | {a.get('coverage','unavailable')} | {b.get('coverage','unavailable')} | {a.get('priority','—')} | {b.get('priority','—')} |")
    metrics=dict(post_hoc=True,valid_source_id_local=sum(r['provider']=='local' and r['status']=='source_ids_valid' for r in records),
        valid_source_id_deepseek=sum(r['provider']=='deepseek' and r['status']=='source_ids_valid' for r in records),
        valid_pairs=len(pairs),priority_agreements=sum(a['priority']==b['priority'] for a,b in pairs),
        qwen_priorities=[r['index'] for r in records if r['provider']=='local' and r.get('priority')],
        deepseek_priorities=[r['index'] for r in records if r['provider']=='deepseek' and r.get('priority')],
        quote_warning_counts={p:sum(len(r.get('quote_warnings',[])) for r in records if r['provider']==p) for p in ['deepseek','local']})
    if pairs:
        metrics.update(mean_absolute_coverage_difference=statistics.fmean(abs(a['coverage']-b['coverage']) for a,b in pairs),
            task_status_agreements=sum(a['assessment']['checks'][k]['status']==b['assessment']['checks'][k]['status'] for a,b in pairs for k in a['assessment']['checks']),comparable_tasks=5*len(pairs))
    write_json(output/'source_id_diagnostic.json',dict(metrics=metrics,records=records))
    lines+=['','```json',json.dumps(metrics,indent=2),'```']
    report=output/'comparison.md'
    text=report.read_text().split('## Source-ID diagnostic (post hoc)')[0]
    report.write_text(text.rstrip()+'\n\n'+'\n'.join(lines)+'\n')
    print(json.dumps(metrics),flush=True)
    return records


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir',type=Path)
    audit(parser.parse_args().run_dir)
