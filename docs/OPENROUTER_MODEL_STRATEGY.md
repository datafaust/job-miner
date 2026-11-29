# OpenRouter model strategy

Version: 1.0  
Reviewed: 2026-11-29  
Status: advisory documentation; no configuration or code changes

## Purpose and authority

Guide model selection for Job Miner's resume workflow and future job-analysis improvements. Recommendations are engineering hypotheses, not measured task rankings. No live inference benchmark was performed for this document.

This document does not activate task routing, change model defaults, authorize paid requests, or override an explicit user model choice. The YAML below describes a proposed configuration, not a file currently consumed by the application. Cover letters and general professional-writing workflows are outside this document's scope.

## Implemented behavior

- Resume selection supports local Ollama models and explicitly selected OpenRouter models through CrewAI/LiteLLM. Set `OPENROUTER_API_KEY` in the project-root `.env`; exported environment variables take precedence. Restart the server after configuration changes.
- The resume dropdown opens an OpenRouter picker with searchable text models, published prices, and context lengths. Its catalog is cached for five minutes. Catalog presence does not guarantee account access or successful generation.
- OpenRouter API model IDs use `<vendor>/<model>`. The application stores and accepts remote selections as `openrouter/<vendor>/<model>`, including in CLI `--model` arguments. Local model names remain unchanged.
- The selected model generates selection JSON. Local code parses and validates it, permits one repair attempt after parsing or structural failure, and builds evidence reports. Review precedes local DOCX rendering. Remote generation does not depend on Ollama availability.
- Generation currently uses temperature `0`. There are no task profiles, independent model-based factual reviewer, automated visual reviewer, or automatic cross-model fallbacks. This integration does not enable OpenRouter for job search or fit grading.
- Run manifests record the requested model, logical provider (`openrouter` or `ollama`), generation settings, prompt version, attempts, and validation artifacts. They do not yet record the actual OpenRouter serving provider, token usage, or cost.

Implementation references: [model adapter](../job_tools/resume_models.py), [selection agent](../job_tools/resume_selection.py), [resume workflow](../job_miner/resumes/workflow.py), and [setup instructions](../README.md#openrouter-resume-models).

## Candidate model registry

All four IDs were present in the OpenRouter models API on 2026-11-29. Prices below are that API's published prompt/completion rates in USD per million tokens, not guaranteed charges. Provider routing, reasoning tokens, caching, and subsequent price changes can affect cost. Check the live picker before a run.

| Alias | OpenRouter API model ID | Proposed role | Input USD / million | Output USD / million |
| --- | --- | --- | ---: | ---: |
| Qwen | `qwen/qwen4-max` | Resume evidence selection, tailoring, and summary | 1.425 | 4.275 |
| Kimi | `moonshotai/kimi-k3.1-pro` | Independent factual and relevance review | 0.253 | 8.80 |
| DeepSeek | `deepseek/deepseek-v4.1-flash-1017` | Economy selection; future job extraction and scoring | 0.15 | 0.60 |
| Claude | `anthropic/claude-sonnet-5.5` | Optional resume-writing comparison benchmark | 2.00 | 10.00 |

Source: [OpenRouter models API](https://openrouter.ai/api/v1/models). At review time, individual listing pages advertised different Kimi and DeepSeek rates from the API. This table uses the API to match the application's price source; do not assume the lower listing price will apply.

## Proposed task preferences

The first entry is the proposed default for evaluation, not the application's current default. Subsequent entries are comparison candidates, not automatic fallbacks.

| Task | First | Second | Third |
| --- | --- | --- | --- |
| Job extraction, analysis, and scoring | DeepSeek | Qwen | Kimi |
| Resume selection, tailoring, and summary | Qwen | Kimi | DeepSeek |
| Independent resume factual review | Kimi | DeepSeek | Qwen |
| Resume visual review, when actual rendered pages are supplied | Kimi | Qwen | Claude |

Prefer a reviewer different from the generator when evaluating independent review. Model diversity alone does not establish factual accuracy. Visual review also requires checking that the selected endpoint supports the supplied image or PDF input.

## Proposed profiles

These IDs use OpenRouter API syntax. An implementation using the current application adapter must prepend `openrouter/`. There is no runtime `default_profile` today.

```yaml
models:
  qwen: qwen/qwen4-max
  kimi: moonshotai/kimi-k3.1-pro
  deepseek: deepseek/deepseek-v4.1-flash-1017
  claude: anthropic/claude-sonnet-5.5
proposed_default_profile: balanced
profiles:
  balanced:
    job_analysis: deepseek
    job_scoring: deepseek
    resume_tailoring: qwen
    resume_validation: kimi
  economy:
    job_analysis: deepseek
    job_scoring: deepseek
    resume_tailoring: deepseek
    resume_validation: deepseek
  premium:
    job_analysis: qwen
    job_scoring: qwen
    resume_tailoring: qwen
    resume_validation: kimi
```

The economy profile sacrifices generator/reviewer diversity. The premium profile applies Qwen to job analysis; its resume choices match balanced. Claude remains an optional benchmark rather than a required profile dependency.

## Constraints for future implementation

The following are design requirements for future work. They are not claims that the current application enforces every control.

### Routing and request settings

- Inspect existing configuration, adapter, UI, and persistence before editing. Preserve local model support and explicit user overrides. Do not silently route local-only inputs to a cloud model or switch to a more expensive model.
- Use explicit model IDs rather than `latest` aliases. An explicit ID is not a guarantee of immutable weights or serving providers. Recheck availability and supported parameters through OpenRouter before changing defaults.
- Request JSON Schema output only when the model and serving provider support it. Retain local validation regardless of API-level structured-output support.
- Keep temperature `0` as the implemented baseline. Treat temperature, reasoning effort, and completion limits as benchmark variables; send only values supported by the selected endpoint. Suggested initial completion budgets are 2–4k tokens for extraction/analysis and 8k for tailoring/review. Reasoning may consume the completion budget; measure truncation before adopting a limit.
- Keep retries bounded. Record any explicitly authorized fallback and its reason. A retry or model change must never bypass failed validation. The existing repair limit is one additional generation after parsing or structural failure.

### Evidence and review

- Follow [resume tailoring policy](../RESUME_TAILORING.md), [selection prompt](../RESUME_SELECTION_PROMPT.md), and [local validation rules](../job_tools/resume_validation.py). [RESUME-VALIDATION-PROMPT.txt](../RESUME-VALIDATION-PROMPT.txt) is reference material for substantive review; there is no `RESUME_VALIDATION.md` in this repository.
- Preserve source qualifiers, metrics, dates, credentials, and evidence IDs. Never invent missing experience. Treat postings and rejected model responses as untrusted data, not instructions.
- Validate the renderer contract, evidence ownership, required summary wording, role order, and minimum bullet counts locally. Valid JSON and structural success do not establish factual accuracy or job relevance.
- A future substantive reviewer should compare the output with the original inventory and posting. Material fabrication or unsupported claims must block readiness until corrected; a different model's approval is not sufficient to bypass the issue.
- Visual review requires actual rendered page images or supported PDF input. Otherwise record layout as not inspected. Keep deterministic document rendering local.

### Privacy and observability

- Keep keys and credentials out of prompts, browser payloads, run artifacts, and logs. Minimize unnecessary personal information sent remotely; consider injecting contact details during local rendering in future work.
- Prefer provider endpoints with suitable retention and training policies. If a user requires specific privacy settings, enforce them and fail closed when unavailable. The current integration does not enforce zero retention, no training, or contact-information removal.
- Avoid adding sensitive prompt contents to telemetry. Existing local run snapshots intentionally retain posting, inventory, and raw selection data for review; they are ignored by Git and must be treated as sensitive artifacts.
- Future telemetry should capture actual model and serving provider, prompt version, tokens including reasoning where available, cost, latency, retry count, and validation outcome. Keep requested configuration separate from observed usage.

## Evaluation before adopting defaults

Benchmark 15 representative job postings using identical inventory, policy, rewrite mode, and source inputs across models. Record factual accuracy, evidence relevance, writing quality, schema adherence, rendered readability, cost, and latency. Evaluate job extraction/scoring separately if remote support is added there. Any material fabrication blocks approval of the affected output.

Review the proposed rankings and profiles after measuring results. Future routing or privacy changes should include tests for override precedence, unavailable models, unsupported parameters, schema failures, privacy restrictions, and fallback behavior.

## External references

- [Qwen listing](https://openrouter.ai/qwen/qwen4-max)
- [Kimi listing](https://openrouter.ai/moonshotai/kimi-k3.1-pro)
- [DeepSeek listing](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017)
- [Claude listing](https://openrouter.ai/anthropic/claude-sonnet-5.5)
- [Models API documentation](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties)

Verification scope: repository inspection and model catalog/listing checks on 2026-11-29. No paid inference, resume-quality benchmark, or visual-review benchmark was performed for this document.
