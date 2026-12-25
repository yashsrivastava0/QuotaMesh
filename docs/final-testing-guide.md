# QuotaMesh testing guide

A walk through QuotaMesh by hand: first with made-up keys, then with one real project. About 30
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
| Look at **Home** | 24 keys in 4 projects; under "Needs you": "Gemini · online-shop · Company: visitors can take this key", "blog: .env.local has lost 3 lines", one Claude key without credit and "GitHub · client-site · Company expires in 5 days" (press **Show all** to see the rest); "Written in code: 1 key" under "When you have time"; open "Recent changes" for "research-agent switched to" a Gemini key |
| Press **Bring them back** beside `blog`, then **Bring them back** and **Change the file** | The three lines are shown first, then they are in the file again |
| Under "Who pays for these projects?", choose an owner for `blog` | The card disappears |
| Press **Use another key** on the Claude key, **Show the lines**, then **Change 1 file** | The lines are shown first; then "Changed 1 file" and what is left to do |
| Open **Keys**, press `/`, type `stripe_secret` | One row; its value is masked |
| Open that key, press **Reveal**, then **Hide** | The value shows, then hides |
| Press **Add key**, then **Password or other secret**, and save one | It appears under Passwords |
| Open the GitHub key | Its account, "example-studio · dev@example.com, says GitHub"; type another email, and a password under **More** |
| On **Keys**, press **Filter**, change "By type" to "By account", then to "By device" | Groups per email address; then "This device" and "Office PC" |
| Press **Select**, tick two keys, press **Tags…** and choose Client | Both rows show Client |
| Press **Share…**, type who gets it and press **Make the text** | An encrypted text and a code. Remove the two keys, then paste the text under **Add key** and enter the code: they are back |
| Open **Projects**, open "4 IDs and public keys" of `online-shop` | Vercel project and team, a Stripe public key, a Google Cloud project |
| Delete `research-agent/.env` in the folder that the terminal names, wait ten seconds, press **Put it back** | The file is there again, with its own keys. The project was connected, so the message says it no longer is |
| Scroll to "On your other devices", press **Create it in…** and choose the folder `blog` | "`.env` already exists there, so it was left as it is": files that exist are never changed |
| Press **Check-up (2)** on `online-shop` | A variable that the example asks for, filled with the Resend key of the same owner; and files the next commit would take along |
| Press **Set up** on `online-shop-new-design`, then **Take its files** | The `.env` files of `online-shop` are created there |
| Press **Connect** on a project | The exact lines, before and after, and any key that stays with the reason |
| Press **Connect** in that window | The project says Connected |
| Press **Undo Connect** | Connected goes away |
| Open **Settings** | Folders, who pays, coding agents (the demo changes none), where to look, checking, recovery file |
| Press **Look for copies** | A made-up chat of Claude Code and a command in Zsh hold a key each |
| Press **Save calendar file** and open it | End dates with reminders, no key |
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
   again. Expect a reply, and "switched to" under "Recent changes" on Home.
7. Turn the key back on, press **Undo Connect**, and compare:

```sh
diff .env ~/env.before && echo identical
```

8. Restart the app once more, then delete `~/env.before`.

## Part 3: two computers

1. On the first computer open **Settings**, press **Share with my devices** and choose your cloud
   drive's folder (or a USB stick). Write down the code.
2. On the second computer install QuotaMesh, do the same, choose the same folder and enter the
   code. Expect "Connected", and all keys within a minute.
3. Change a tag on one computer. Expect it on the other once the cloud drive has carried the file.
4. On **Projects** of the second computer, press **Create it in…** below a project of the first
   one. Expect the same `.env` file.
5. Open a file in the `QuotaMesh Sync` folder with a text editor. Expect nothing readable.
6. Press **Stop sharing** on the second computer. Expect that its keys stay.

## Part 4: command line

| Do | Expect |
| --- | --- |
| `quotamesh list` | Keys with state, owner and projects; values masked |
| `quotamesh scan` | One line per watched folder with the number of keys and files |
| `quotamesh start` while it runs | It says QuotaMesh is busy or already running |
| `quotamesh open` | A new browser tab, signed in |
| `quotamesh check` in a project | Files, lines and variables that would leak or not work; no value. `echo $?` gives 0 or 1 |
| `quotamesh run -- printenv PORT` in a project whose `.env` sets PORT | Its value, also after the file was moved away |
| `quotamesh backup test.qmr` | Asks for a passphrase twice and writes the file |

To try a restore without touching your data, use an empty data folder:

```sh
export QUOTAMESH_DATA_DIR="$(mktemp -d)" QUOTAMESH_KEYCHAIN=off
quotamesh restore test.qmr
quotamesh list
```

On Windows set the two variables with `$env:NAME = "value"`. Delete `test.qmr` and the temporary
folder afterwards, then close that terminal.

## Part 5: things that must be true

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
