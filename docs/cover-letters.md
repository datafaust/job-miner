# Cover letter implementation

Cover letters are additive to the existing resume pipeline. No database migration is
required. Routes use signed, expiring, action-bound confirmations and UUID request
directories. Replaying a start token redirects to the existing request. A worker lock
prevents duplicate execution of a queued request. An explicit second generation
confirmation creates another version. Generation runs in a detached subprocess and
reports queued, running, ready_for_review or failed status, following existing resume
worker conventions. Download requires a signed task token and a human review checkbox.

## Source and evidence

Eligibility requires a recorded successful render and an existing DOCX, run manifest,
posting snapshot, selection JSON and inventory snapshot for the same job. A selection
alone does not qualify. The latest eligible render is selected automatically; manual
resume-version selection is outside this implementation. Confirmation pins the render
version and rejects a changed source at start. Starting snapshots the resolved evidence
so subsequent resume renders cannot change the letter request.

New resume renders preserve their exact selection and inventory under a unique
`render-<timestamp>/` run directory, with hashes and the rendered DOCX hash in task
status. Original files and prior render snapshots remain intact. Older rendered
resumes use the existing saved run/selection after job, inventory hash and selection
validation checks. These older records cannot prove that their selection was never
edited after rendering: the review page always reports this limitation. Missing or
invalid source artifacts make that render ineligible. Re-rendering creates a new,
fully tracked snapshot.

Accomplishments resolve within the original selected role/project, rejecting unknown,
duplicate, misplaced or unselected IDs and unrelated overrides. Model inputs include
original wording and selected overrides separately, role context, selected summary
and its original summary statements, selected skills with original category wording
for corroboration, selected credentials and the source posting. The entire inventory,
identity, extraction metadata and filesystem paths are omitted. Candidate identity
strings, email addresses and common US telephone formats are scrubbed from text inputs.
Private identity lives in a separate local renderer file. Job descriptions and repair
responses remain untrusted data in user messages; writing policy/schema are system
instructions. No external company research is performed.

## Contract and validation

The proposed v1 JSON contract is retained unchanged: `paragraphs` contains objects
with `text` and `source_ids`; `review_notes` contains typed `type`/`message` objects.
Only the four policy-defined note types are accepted. Additional fields, incorrect
types, invalid IDs, duplicate IDs within a paragraph, empty/multiline paragraphs,
unresolved bracket/brace/HTML placeholders, common headers/signatures and words
outside 200–400 are rejected. Three to five paragraphs are accepted; 250–350 words
and four to five paragraphs remain advisory. At least one selected accomplishment
must be cited. With multiple available accomplishments, a draft citing only one must
report an evidence-limit note. Blank review notes and duplicate JSON object keys are
also rejected. Common first-person experience verbs require an ID in that paragraph.
Current-employment phrases are rejected conservatively even when source dates say
Present; such dates also generate a deterministic source-conflict review note.

Native JSON Schema is requested when both the OpenRouter catalog and the installed
LiteLLM integration advertise schema support, or the local LiteLLM integration
advertises response schema support. This avoids requesting a format the installed
provider adapter rejects before sending a request.
Otherwise the schema is included in instructions. All responses receive the same
local JSON Schema and application checks. There is no fallback to another model or
weaker schema. Invalid JSON/validation output receives one repair with explicit
errors and the rejected response as data. Provider failures fail the request without
an output repair. Per-attempt raw output and validation diagnostics remain local;
provider exception details are excluded from public status to avoid credential leaks.

Review displays the model, source task/render timestamp/document filename, body,
paragraph evidence and notes. Deterministic notes supplement model notes for missing
job metadata, limited evidence and source conflicts. DOCX uses ordinary editable
paragraphs with a local candidate header, generation date, greeting and signature.
IDs, evidence context and review notes are never rendered. Downloads revalidate the
saved draft and use a rendering lock. No additional generation occurs on download.

## Adaptations and limitations

The checked-in repository did not contain the previously described task-specific
cover letter model setting or a shared general-model setting. The existing
`job_tools.resume_models` module now exposes `cover_letter_model`, reading
`COVER_LETTER_MODEL` and `DEFAULT_MODEL` via the same `.env` loader/provider conventions.
Precedence is explicit selection > cover letter default > source resume model >
general default > the existing `openhermes` fallback. Existing resume/search/grade
model defaults and provider configuration are unchanged. This is the only configuration
adaptation; the paragraph contract is unchanged.

Structural validation and IDs cannot prove semantic entailment, correct attribution,
absence of every unsupported skill, or every possible current-employment formulation.
Human review remains necessary. Employment checks and placeholder detection are
conservative heuristics and may reject otherwise acceptable wording. The body must
still meet 200 words with limited evidence; if a responsible short draft cannot meet
that bound after repair, generation fails instead of silently relaxing the limit.
No pagination verification is claimed; Word layout may spill onto another page.
No live paid model smoke test is part of automated tests.

Independent AI cover letter validation, PDF export, reference-letter editing,
in-browser draft editing, manual resume-version selection and cover letter cancellation
are outside this initial implementation. Local request artifacts contain sensitive
career evidence and private rendering metadata, like existing resume artifacts, and
are excluded from git. No new database tables, resume selection pass or resume pipeline
redesign was introduced.

Run all regression and new boundary tests with:

```sh
.venv/bin/python -m unittest discover -s tests
```
