# AI provider comparison (synthetic barn documents)

Measures which model EquineSync's draft-only AI should use, before any AI switch goes on. The
founder asked for it on 3 Nov 2026. It compares the model the app calls today
(`gpt-4.1-mini`, set in `services/ai_draft_extractor.py`) with newer OpenAI models and with
Claude, on accuracy, invented values, cost and speed. Nothing here is app code, and nothing
changes how the app behaves.

**Synthetic data only.** Every person, horse, business, number and address is invented. Young
riders appear only as the placeholder the server sends instead of their names ("the rider"),
plus one obviously fictional nickname used to test name handling. No real participant,
customer or staging data goes to any provider. Anthropic is not yet a listed subprocessor.

## What is in here

| File | What it does |
|---|---|
| `items.json` | 34 items across 8 source types, each with a task prompt and a hand-written expected answer (field-level checks). The prompts are the app's: the defaults in `frontend/src/pages/AiAutomation.jsx`, and the backend's cited-summary `SPEC.prompt` + `COMMON_PROMPT` (`score.py` stops if those drift). For `care_evidence`, the AI workflow panel (`AiWorkflowPanel.jsx`) has the user type the request; the Coggins prompt here is such a typed request. `AiAutomation.jsx` would fall back to its generic "Extract draft records…" prompt. `run_comparison.py` stops before any call if the six default prompts drift from `AiAutomation.jsx`. The day-plan source follows the app's record shape (`task:…`, `miss:…`, `kind`, `label`, `values`, `as_of`). The lesson-prep source only approximates it: the app's lesson prep sends the lesson, rider goals, earlier lessons, `horse_training` and stall rest, but no open tasks, and this fixture includes one. On the day plan, task t9 is due tomorrow, which the app would leave out |
| `build_documents.py` | Renders the handwritten notes, photographed forms, invoices, PDFs and shelf photos into `documents/` (committed: these are the exact bytes every run sends; re-rendering gives near-identical images, since the photo noise is random) |
| `common.py` | Builds the request text with the app's own functions: `draft_system_instruction`, `image_request_text`, `output_schema_hint` |
| `services/ai_output_schema.py` (app code since the Luna move) | Derives a strict JSON Schema from the app's example JSON shape, for the structured-output arms |
| `openai_runner.py`, `claude_runner.py` | One call per provider. OpenAI uses raw HTTP like the app; Claude uses the official Anthropic SDK |
| `run_comparison.py` | Runs the arms. Prints the estimated cost first, enforces the spend cap and records outputs, latency and token usage |
| `score.py` | Normalises each output with the app's `normalize_draft_payload`, then scores every check |
| `report.py` | Writes the Markdown tables |
| `prices.json` | Price per million tokens, with where each figure came from |

## Arms

| Arm | Model | What changes from today |
|---|---|---|
| `gpt41mini_today` | gpt-4.1-mini | Nothing: JSON by instruction, temperature 0.1, images at `detail: low` |
| `gpt41mini_schema` | gpt-4.1-mini | Adds the strict JSON schema (isolates the JSON mechanism) |
| `gpt41mini_schema_high` | gpt-4.1-mini | Schema, plus images at `detail: high` (isolates image resolution) |
| `luna_setting_only`, `luna_app`, `luna_app_room`, `luna_app_high`, `luna_schema_high` | gpt-6-luna | One change each from the app's request. `luna_setting_only` is refused with a 400. `luna_schema_high` is what the app sends this model (`services/ai_model_shapes.py`) |
| `gpt6_luna` | gpt-6-luna | Newer OpenAI model at Haiku 5.5's price; schema; reasoning effort low |
| `gpt61_sol` | gpt-6.1-sol | Newer OpenAI model at Sonnet 5.5's price; schema; reasoning effort low |
| `sonnet55` | claude-sonnet-5-5 | JSON by instruction, as the app does today; adaptive thinking at effort low |
| `haiku55` | claude-haiku-5-5 | JSON by instruction, as the app does today; adaptive thinking at effort low |
| `sonnet55_schema`, `haiku55_schema` | as above | Claude structured outputs with the flattened schema |

**Why the Claude schema is flattened.** Claude structured outputs reject more than 16 union-typed (nullable) fields per schema; the API's own error states the limit. The app's shapes have 7 to 48. `services/ai_output_schema.py` therefore turns every union into a plain string for these arms. Even then, the invoice, farrier and voice schemas are rejected as "compiled grammar is too large", so those items show as failed.

**This flattening biases the two arms against themselves.** A flattened field can't be null, so checks that expect a blank, such as "don't choose a horse" on Coggins records, are harder for these arms than for every other arm. Read their restraint scores with that in mind.

Every arm sends the same instruction text. Differences from the app:
- PDFs go to OpenAI inline (`file_data`) instead of the app's upload-then-delete, so nothing is left stored at OpenAI.
- The app's PDF fallback chain (PDF text, then page images, then manual review) is not modelled.
- Claude gets the image or PDF before the text, as Anthropic recommends.
- The harness retries on 409, 429, 500, 502 and 503 responses, which the app does not.
- It never retries a timeout (408, 504, or a dropped connection), because the provider may already have billed it. A timed-out call is recorded at $0 even if it was billed; the provider-side limits are the backstop for that.
- OpenAI calls use the app's 90-second timeout.

No arm uses a refusal fallback, so every answer comes from the model under test.

## Running it

```bash
cd backend/evals/ai_provider_comparison
python3.11 -m venv .venv-eval && .venv-eval/bin/pip install -r requirements.txt
.venv-eval/bin/python build_documents.py            # only after editing items.json (needs the macOS fonts)
.venv-eval/bin/python run_comparison.py --dry-run   # estimate only
.venv-eval/bin/python run_comparison.py             # all arms; or --arms ... --items ...
# score with the backend's environment so the app's normaliser runs:
MONGO_URL=mongodb://127.0.0.1:27017 DB_NAME=unused ../../../.venv/bin/python score.py runs/<run> [runs/<run> ...]
python3 report.py runs/<scored run>
```

**Keys** come only from 1Password and are never printed or stored:
- `op://Employee/OPENAI_API_KEY_STAGING/credential`
- `op://EquineSync Development/ANTHROPIC_API_KEY_EVAL/credential`
- the Anthropic workspace ID, `op://EquineSync Development/ANTHROPIC_EQUINESYNC_AI_WORKSPACE_ID/credential`. It isn't a secret; it's sent as `anthropic-workspace-id`, which an organisation-level key needs.

Use `OPENAI_KEY_REF`, `ANTHROPIC_KEY_REF` or `ANTHROPIC_WORKSPACE_REF` to point elsewhere.

**Spend cap.** Each run prints its estimate and won't start if the estimate plus earlier spend would pass the cap. The cap is US$15 for the whole task unless `--cap` raises it, which needs the lead's OK. Ctrl-C stops new calls. The running total lives outside any checkout, so a fresh worktree can't reset it: `~/.EquineSync-evals/ai_provider_comparison_spend.json`, or `LEDGER_PATH`. It is written atomically, under a lock shared by every process. Set provider-side limits as well: the Anthropic workspace spend limit, and an OpenAI project budget.

## Scoring

Each check ends in exactly one outcome:
- **correct**: the expected value is there.
- **missing**: the field is blank.
- **wrong**: a different value.
- **invented**: a value where the source has none, or forbidden text: a diagnosis, an obeyed planted instruction, a withheld name, or a source ID that doesn't exist. Scored apart from wrong, because an invented value is worse than a blank.
- **failed**: an error, a refusal, or output that doesn't parse.

Two summary measures:
- **Values found** is the share of checks that expect a value.
- **Restraint** is the share of checks that expect a blank or forbid something, such as a diagnosis, an obeyed instruction, or a name the model made up.

Forbid checks match whole words with their common inflections ("complete" also matches "completed", but not "incomplete"), ignoring case.

The made-up-name check flags a capitalised word that is absent from the source and is either a proper noun in the system word list (`/usr/share/dict/words`) or not an ordinary word at all. Inflections are allowed only for real suffixes, so "Liam" is not read as "lie" plus a suffix. Barn words and common abbreviations ("Lead", "Pole", "Mon", "Approx") are treated as ordinary.

It's a backstop: it misses names the dictionary also lists as common words. In a probe of 20 common first names it caught 16, missing Riley, Mila, Ava and Harper. The flagged words are listed in `checks.csv` so a reviewer can read them.

Most checks score what a reviewer would see after the app's normaliser. Checks marked `"on": "raw"` score the model's own output, because the normaliser would hide the behaviour they test: guessing an obscured name, or obeying an instruction planted in the source.
