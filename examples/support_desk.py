"""Acme Support Desk: an ordinary OpenAI SDK app with a tool call and JSON output.

(a) Tool calling: the model asks for lookup_order(order_id), a local Python function.
(b) Triage: JSON mode turns a ticket into {"category", "priority", "summary"}.

Like ``chat_cli.py`` it reads ``examples/.env`` and contains nothing about QuotaMesh.

    pip install openai python-dotenv
    python examples/support_desk.py
    python examples/support_desk.py --only triage
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

try:
    import openai
    from dotenv import load_dotenv
except ImportError:
    sys.exit("This example needs two packages: pip install openai python-dotenv")

DEFAULT_MODEL = "gpt-4o-mini"
ORDERS = {
    "A-1042": {"status": "shipped", "carrier": "Acme Express", "eta": "Thursday"},
    "A-17": {"status": "processing", "carrier": None, "eta": "next week"},
}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up the status of an Acme order by its id, such as A-1042.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string", "description": "Order id"}},
                "required": ["order_id"],
            },
        },
    }
]
AGENT = (
    "You are Acme's support assistant. Use the lookup_order tool for any order question, "
    "then answer the customer in one or two friendly sentences."
)
QUESTION = "Hi! Where is my order A-1042?"
CATEGORIES = {"billing", "shipping", "technical", "account", "other"}
PRIORITIES = {"low", "medium", "high", "urgent"}
TRIAGE = (
    "You triage Acme support tickets. Reply with only a JSON object with the keys "
    '"category" (one of billing, shipping, technical, account, other), "priority" '
    '(one of low, medium, high, urgent) and "summary" (one sentence, at most 20 words).'
)
TICKET = (
    "I was charged twice for invoice 2291 this month. Please refund the duplicate "
    "payment before Friday, when my rent is due."
)


def lookup_order(order_id: str) -> dict:
    """The local tool. Real code would query an order database."""
    order = ORDERS.get(order_id.strip().upper())
    return {"order_id": order_id, **order} if order else {"order_id": order_id, "error": "unknown"}


class Desk:
    def __init__(self, client: openai.OpenAI, model: str, max_tokens: int):
        self.client, self.model, self.max_tokens = client, model, max_tokens

    def create(self, **params):
        reply = self.client.chat.completions.create(
            model=self.model, max_completion_tokens=self.max_tokens, **params
        )
        return reply.choices[0].message

    def answer_with_tools(self, question: str) -> str:
        messages: list = [
            {"role": "system", "content": AGENT},
            {"role": "user", "content": question},
        ]
        for turn in range(1, 4):
            message = self.create(
                messages=messages, tools=TOOLS, tool_choice="required" if turn == 1 else "auto"
            )
            if not message.tool_calls:
                return message.content or ""
            messages.append(message)
            for call in message.tool_calls:
                try:
                    arguments = json.loads(call.function.arguments or "{}")
                except ValueError:
                    arguments = {}
                if call.function.name == "lookup_order":
                    result = lookup_order(str(arguments.get("order_id", "")))
                else:
                    result = {"error": "unknown tool"}
                print(f"  tool {call.function.name}({json.dumps(arguments)}) -> {result}")
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)}
                )
        return "(no final answer after three tool rounds)"

    def triage(self, ticket: str) -> tuple[dict | None, str]:
        message = self.create(
            messages=[{"role": "system", "content": TRIAGE}, {"role": "user", "content": ticket}],
            response_format={"type": "json_object"},
        )
        try:
            result = json.loads(message.content or "")
        except ValueError:
            return None, "the reply was not JSON"
        if not isinstance(result, dict):
            return None, "the reply was not a JSON object"
        if result.get("category") not in CATEGORIES:
            return None, "category is missing or not one of the allowed values"
        if result.get("priority") not in PRIORITIES:
            return None, "priority is missing or not one of the allowed values"
        if not isinstance(result.get("summary"), str) or not result["summary"].strip():
            return None, "summary is missing"
        return result, ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Acme Support Desk.")
    parser.add_argument("--max-tokens", type=int, default=300, help="reply limit")
    parser.add_argument("--only", choices=["tools", "triage"], help="run one part only")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):  # keep piped output in order with stderr
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
    load_dotenv(Path(__file__).with_name(".env"))
    if not os.environ.get("OPENAI_API_KEY"):
        print("Put OPENAI_API_KEY=... in examples/.env first.", file=sys.stderr)
        return 2
    model = os.environ.get("OPENAI_MODEL") or DEFAULT_MODEL
    desk = Desk(openai.OpenAI(), model, args.max_tokens)
    succeeded = True
    try:
        if args.only in (None, "tools"):
            print(f"Customer: {QUESTION}")
            print(f"Acme ({model}): {desk.answer_with_tools(QUESTION)}\n")
        if args.only in (None, "triage"):
            print(f"Ticket: {TICKET}")
            result, problem = desk.triage(TICKET)
            if result is None:
                print(f"Triage failed: {problem}.", file=sys.stderr)
                succeeded = False
            else:
                print(f"Triage: {result['category']} / {result['priority']} - {result['summary']}")
    except openai.APIStatusError as exc:
        body = exc.body if isinstance(exc.body, dict) else {}
        message = body.get("message") or exc.message
        print(f"The request failed with HTTP {exc.status_code}: {message}", file=sys.stderr)
        return 1
    except openai.APIConnectionError:
        print(f"Cannot reach {desk.client.base_url}. Is it running?", file=sys.stderr)
        return 1
    return 0 if succeeded else 1


if __name__ == "__main__":
    sys.exit(main())
