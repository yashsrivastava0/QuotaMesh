"""Acme terminal chat: an ordinary OpenAI SDK app.

It reads its key from the ``.env`` beside it, as many projects do, and contains nothing about
QuotaMesh. Connect this folder in QuotaMesh and it keeps working on whichever key of the same
owner still has credit, without any change here.

    pip install openai python-dotenv
    python examples/chat_cli.py
    python examples/chat_cli.py --once "Say hello in five words"

Settings in ``examples/.env``: OPENAI_API_KEY, and optionally OPENAI_MODEL (default
gpt-4o-mini). Commands: /clear, /help, /quit.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

try:
    import openai
    from dotenv import load_dotenv
except ImportError:
    sys.exit("This example needs two packages: pip install openai python-dotenv")

DEFAULT_MODEL = "gpt-4o-mini"
HELP = "Commands: /clear forgets the conversation, /quit exits."
HINTS = {
    401: "The key was not accepted.",
    402: "There is no credit left.",
    429: "A rate limit or quota is reached.",
}


def explain(exc: openai.APIStatusError) -> str:
    """The message of whoever answered, with a hint for the usual cases."""
    body = exc.body if isinstance(exc.body, dict) else {}
    hint = HINTS.get(exc.status_code, f"HTTP {exc.status_code}.")
    return f"{hint} {body.get('message') or exc.message}"


class Chat:
    def __init__(self, client: openai.OpenAI, model: str, max_tokens: int):
        self.client, self.model, self.max_tokens = client, model, max_tokens
        self.history: list[dict[str, str]] = []

    def ask(self, prompt: str, prefix: str = "") -> bool:
        self.history.append({"role": "user", "content": prompt})
        try:
            reply, footer = self.stream(prefix)
        except openai.APIStatusError as exc:
            problem = explain(exc)
        except openai.APIConnectionError:
            problem = f"Cannot reach {self.client.base_url}. Is it running, and are you online?"
        except openai.APIError as exc:  # an error event after the reply had started
            problem = f"\n[stream interrupted: {exc.message}]"
        except KeyboardInterrupt:  # closing the stream also stops the request
            problem = "\n[cancelled]"
        else:
            self.history.append({"role": "assistant", "content": reply})
            print(footer)
            return True
        self.history.pop()
        print(problem, file=sys.stderr)
        return False

    def stream(self, prefix: str) -> tuple[str, str]:
        reply: list[str] = []
        usage = None
        chunks = self.client.chat.completions.create(
            model=self.model,
            messages=self.history,
            max_completion_tokens=self.max_tokens,
            stream=True,
            stream_options={"include_usage": True},
        )
        with chunks:
            for chunk in chunks:
                for choice in chunk.choices:  # the usage chunk has no choices
                    text = choice.delta.content
                    if text:
                        print(prefix + text if not reply else text, end="", flush=True)
                        reply.append(text)
                usage = chunk.usage or usage
        print()
        tokens = f"{usage.prompt_tokens}/{usage.completion_tokens}" if usage else "?/?"
        return "".join(reply), f"  tokens in/out {tokens}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Chat with an OpenAI model.")
    parser.add_argument("--once", metavar="PROMPT", help="send one prompt, print the reply, exit")
    parser.add_argument("--max-tokens", type=int, default=512, help="reply limit")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):  # model output may not fit a legacy console codepage
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
    load_dotenv(Path(__file__).with_name(".env"))
    if not os.environ.get("OPENAI_API_KEY"):
        print("Put OPENAI_API_KEY=... in examples/.env first.", file=sys.stderr)
        return 2
    # The SDK reads OPENAI_API_KEY and, when it is set, OPENAI_BASE_URL.
    chat = Chat(openai.OpenAI(), os.environ.get("OPENAI_MODEL") or DEFAULT_MODEL, args.max_tokens)
    if args.once is not None:
        return 0 if chat.ask(args.once) else 1
    print(f"Chatting with {chat.model}. {HELP}")
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line in {"/quit", "/exit"}:
            return 0
        if line == "/clear":
            chat.history.clear()
            print("Conversation cleared.")
        elif line.startswith("/"):
            print(HELP)
        elif line:
            chat.ask(line, prefix="assistant> ")


if __name__ == "__main__":
    sys.exit(main())
