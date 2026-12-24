# Examples: two ordinary apps

These are plain OpenAI SDK apps. They read `examples/.env` and contain nothing about
QuotaMesh, which is the point: QuotaMesh works with apps as they are.

| Script | What it does |
| --- | --- |
| [`chat_cli.py`](chat_cli.py) | Streaming chat in the terminal, with token counts after each reply. `--once "prompt"` sends one message. `/clear` and `/quit`. |
| [`support_desk.py`](support_desk.py) | A tool call to a local `lookup_order()` function, then a support ticket sorted into `category`, `priority` and `summary` with JSON mode. `--only tools` or `--only triage`. |

## Run them

Install the two packages they use:

```sh
pip install openai python-dotenv       # or, in this repository: pip install -e ".[examples]"
```

Create `examples/.env` (Git ignores it):

```
OPENAI_API_KEY=your key
# OPENAI_MODEL=gpt-4o-mini
```

Then run, from the repository folder:

```sh
python examples/chat_cli.py --once "Say hello in five words"
python examples/support_desk.py
```

## Run them through QuotaMesh

1. Start QuotaMesh: `quotamesh start`.
2. Add the `examples` folder itself, not the whole repository, so the two apps form their
   own project. In the dashboard, or with `quotamesh scan examples`.
3. Say who pays for the project. Add a second OpenAI key with the same owner to see it take
   over when the first one runs out.
4. Click **Connect**. In `examples/.env` your key is replaced by a local project token, and
   `OPENAI_BASE_URL` points to QuotaMesh.
5. Run the same commands as before.

QuotaMesh has to be running while the project is connected. **Undo** gives the file back
exactly as it was.
