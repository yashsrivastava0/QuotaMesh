# Testing against the real services

Ordinary tests never reach a real service: `tests/conftest.py` refuses every non-loopback name
lookup and connection. The checks below do reach them. They are opt-in and capped. Run them when
you change how keys are checked, forwarded or counted, or when a service changes its API.

## Before you start

1. Put your keys in the `.env` at the repository root (see `.env.example`):
   `GEMINI_API_KEY=…` and, if you have one, `OPENAI_API_KEY=…`. Check that Git ignores it:
   `git check-ignore -v .env`.
2. `python -m pip install -e ".[dev]"` is all the live tests need.

## The live tests

```sh
.venv/bin/python -m pytest -m live tests/live -q --tb=short -p no:cacheprovider
```

On Windows use `.venv\Scripts\python.exe -m pytest …`.

They run QuotaMesh in-process, once for Gemini and once for OpenAI. A service without a key in
`.env` is skipped.

| Test | What it proves | Generation calls |
| --- | --- | --- |
| `test_a_real_key_checks_as_working` | A pasted key is recognised and reported as working | Gemini 0, OpenAI 1 (one token) |
| `test_a_connected_project_moves_to_the_real_key` | Connect, a refused own key, a switch to the saved key, one plain and one streamed reply, usage counted, Undo | 3 each, the first one refused |

### How your key stays out of files

- The temporary project's `.env` holds a **made-up** key. The real service rejects it, and
  QuotaMesh has to switch to yours.
- Your key is only pasted into the encrypted vault of a temporary data folder, which is deleted
  afterwards. It is never written to a project file.
- The test then asserts that your key is in no reply, log line, data file or project file, and
  that no prompt was stored.
- A failure report that would show a key is withheld.

### Limits on spending

- The only calls allowed are free model listings and generations with a small output cap
  (OpenAI 64 tokens, Gemini 256). Anything else fails the run before it is sent.
- Gemini generations are spaced at least 5 seconds apart, for free-tier limits.
- A service that reports no credit or a rate limit is skipped, not failed.

| Variable | Default | Purpose |
| --- | --- | --- |
| `QM_ENV_FILE` | repository `.env` | Where to read keys from |
| `QM_LIVE_MAX_GEMINI`, `QM_LIVE_MAX_OPENAI` | 10 | Most generation calls per run |
| `QM_LIVE_GEMINI_MODEL`, `QM_LIVE_OPENAI_MODEL` | picked from the key's model list | Which model to use |

A full run costs well under one US cent on OpenAI, and nothing on Gemini's free tier.

## Recording how a service behaves

`scripts/live_probe.py` calls OpenAI and Gemini directly (not through QuotaMesh) and refreshes the
sanitized replies in `tests/fixtures/providers/`.

```sh
.venv/bin/python scripts/live_probe.py --env-file .env --out tests/fixtures/providers --max-calls 16
```

Listings and rejected requests are free; `--max-calls` caps generation calls. Keys are never
printed, and every file is checked for key material before it is written. Review
`git diff tests/fixtures/providers` before committing, and note any change in
[live-provider-notes.md](live-provider-notes.md).

## Checking a key of your own

```sh
export QUOTAMESH_DATA_DIR="$(mktemp -d)"
.venv/bin/quotamesh scan .
.venv/bin/quotamesh start
```

Open the dashboard and press **Check** on the key. Delete the temporary folder afterwards. For
a whole app going through QuotaMesh, follow the [examples](../examples/README.md).

## Reading results

- **Gemini 503 "high demand", or replies taking 15 to 30 seconds**, are on Google's side.
- **Gemini `429 RESOURCE_EXHAUSTED`** with a daily quota blocks that model until midnight Pacific
  time. Per-minute limits last as long as the service says.
- **OpenAI `insufficient_quota`** shows the key as "No credit" until a check sees credit again.
- **A new error shape** means the service changed: run the probe, add the sanitized reply and an
  expectation in `tests/test_classifier_providers.py`.
