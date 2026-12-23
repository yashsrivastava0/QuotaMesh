# QuotaMesh testing guide

A walk through QuotaMesh by hand: first with made-up keys, then with one real project. About 20
minutes. Automated checks are listed at the end.

## Before you start

Install as described in the README and check the version:

```sh
quotamesh --version
```

`scripts/build_testing_guide.py` turns this guide into a PDF (it needs `reportlab`).

## Part 1: the demo (made-up keys, no service contacted)

```sh
quotamesh demo
```

A browser opens on port 8788. The footer says "Demo with made-up keys".

| Do | Expect |
| --- | --- |
| Look at **Home** | 16 keys in 4 projects; one Claude key without credit; "research-agent switched to" a Gemini key |
| Under "Who pays for these projects?", choose an owner for `blog` | The card disappears |
| Press **Use another key** on the Claude key, then **Change the files** | The lines are shown first; then "Changed 1 file" |
| Open **Keys**, press `/`, type `stripe` | One row; its value is masked |
| Open that key, press **Reveal**, then **Hide** | The value shows, then hides |
| Press **Add key**, then **Password or other secret**, and save one | It appears under Passwords |
| Open **Projects**, press **Connect** on a project | The exact lines, before and after, and any key that stays with the reason |
| Press **Connect** in that window | The project says Connected |
| Press **Undo Connect** | Connected goes away |
| Open **Settings** | Folders, checking, recovery file (and Start with Windows on Windows) |
| Press **Save a new one** and choose a passphrase | A `.qmr` file downloads |
| Make the window narrow, then switch your system to dark mode | Nothing scrolls sideways; text stays readable |

Stop it with Ctrl+C. Its folder is deleted.

## Part 2: one real project

Pick a small project of your own whose `.env` holds a Claude, OpenAI or Gemini key, and whose app
you can restart. Keep a copy of the file somewhere QuotaMesh does not watch, for comparing:

```sh
cp .env ~/env.before
```

1. Run `quotamesh start` and, on the first screen, tick or choose the folder of that project.
2. Expect the project and its keys to appear. No value is shown in full.
3. Say who pays. Open the key and press **Check now**: expect **Working**, or a clear reason.
   For Claude and OpenAI this sends a one-token paid request.
4. Press **Connect**, read the lines, save the recovery file and connect.
5. Restart the app and use it once. Expect its reply as before, and on **Projects** a line
   "Last request just now" with a request count.
6. If you have a second key of the same owner, turn the first one off on **Keys** and use the app
   again. Expect a reply, and "switched to" on Home.
7. Turn the key back on, press **Undo Connect**, and compare:

```sh
diff .env ~/env.before && echo identical
```

8. Restart the app once more, then delete `~/env.before`.

## Part 3: command line

| Do | Expect |
| --- | --- |
| `quotamesh list` | Keys with state, owner and projects; values masked |
| `quotamesh scan` | One line per watched folder with the number of keys and files |
| `quotamesh start` while it runs | It says QuotaMesh is busy or already running |
| `quotamesh open` | A new browser tab, signed in |
| `quotamesh backup test.qmr` | Asks for a passphrase twice and writes the file |

To try a restore without touching your data, use an empty data folder:

```sh
export QUOTAMESH_DATA_DIR="$(mktemp -d)" QUOTAMESH_KEYCHAIN=off
quotamesh restore test.qmr
quotamesh list
```

On Windows set the two variables with `$env:NAME = "value"`. Delete `test.qmr` and the temporary
folder afterwards, then close that terminal.

## Part 4: things that must be true

- No prompt, reply or key value appears in the terminal where QuotaMesh runs.
- A project without an owner never gets a key.
- A project never gets a key paid by someone else.
- After Undo, the file is byte for byte as before.
- With QuotaMesh stopped, a connected app fails. That is expected: start it again or Undo.

## Automated checks

```sh
python -m pip install -e ".[dev,browser]"
python -m playwright install chromium
ruff check .
pytest -q
python scripts/check_javascript.py
python scripts/browser_smoke.py --screenshots output/browser
python scripts/release_smoke.py
python -m pip install openai anthropic google-genai python-dotenv
python scripts/integration_smoke.py
```

The [live tests](live-testing.md) are separate and opt-in. The known limits are listed in the
README.
