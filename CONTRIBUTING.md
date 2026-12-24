# Contributing to QuotaMesh

## Branch and commit workflow

Use `main` as the stable integration branch. Start each task on its own branch:

```sh
git switch main
git pull --ff-only
git switch -c feat/<short-task-name>
```

Use `fix/`, `docs/`, or `chore/` instead of `feat/` when that better describes the task. Keep unrelated work on separate branches. Commit each coherent, reviewable milestone; do not wait until a large task is finished to make its first commit.

Use Conventional Commit subjects, for example `feat(gateway): add profile selection` or `docs: clarify local setup`. Add an issue or task reference to the commit body when available. When there is no tracker ID, the branch slug and commit history provide the task link. Do not amend or rewrite commits that have already been pushed unless the repository owner explicitly requests it.

Push the task branch and open a pull request to `main`. Include the task reference, behavior changes, migration or security impact, and commands with their actual results. Merge only after the CI workflow and review requirements pass. Never force-push `main`.

The repository may enforce branch protection through GitHub settings. The checked-in workflow provides repeatable CI; repository administrators should require that check and pull-request review in GitHub if those controls are desired for all contributors.

## Local setup and checks

QuotaMesh requires Python 3.11 or newer.

```powershell
# Windows (PowerShell)
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m build
```

```sh
# macOS / Linux
python3.11 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/ruff check .
.venv/bin/pytest -q
.venv/bin/python -m build
```

Use `QUOTAMESH_DATA_DIR` to isolate local test or development data, with `QUOTAMESH_KEYCHAIN=off` so a throwaway vault stays out of your credential store. Use `quotamesh demo` for a manual check that contacts no service.

Never put a real provider key in tests, fixtures, examples or commits. Ordinary tests cannot reach real providers: `tests/conftest.py` blocks every non-loopback connection. Real-provider checks are opt-in and budgeted: keys come only from the git-ignored `.env`, tests run with `pytest -m live`, and new fixtures from `scripts/live_probe.py` are sanitized before they are written. See [`docs/live-testing.md`](docs/live-testing.md).

## Change expectations

- Keep the user's path simple: key, project and owner. Discuss larger changes of scope first.
- Keep it local and private. Never store request or response bodies, and never log secrets.
- Update the README or `docs/` when behavior, setup, architecture, or limitations change.
- Add or update focused tests when behavior changes and record only checks that actually ran.
