"""Choose a key for an old ``qm/<name>`` route, and explain why none is usable."""

import hashlib
import os
from datetime import UTC, datetime

from quotamesh.engine.select import candidates, quota_key

# Why a key was skipped, and what to do about it.
REASONS = {
    "no_credentials": ("No key is saved for this service.", "add_key", "Add a key"),
    "disabled": ("The route or this key is turned off.", "turn_on", "Turn the key on"),
    "expired": ("This key's expiry date has passed.", "replace_key", "Replace the key"),
    "invalid": ("The service rejected this key.", "replace_key", "Replace the key"),
    "unusable": (
        "The account has no credit or is not allowed.",
        "check_account",
        "Add credit to the account",
    ),
    "trial_blocked": (
        "This route does not allow trial keys.",
        "connect_project",
        "Connect the project in the dashboard instead",
    ),
    "paid_blocked": (
        "This route does not allow paid keys.",
        "connect_project",
        "Connect the project in the dashboard instead",
    ),
    "missing_secret": (
        "The environment variable for this key is not set.",
        "set_variable",
        "Set the variable, or paste the key in the dashboard",
    ),
    "cooldown": ("This key is rate limited for this model.", "wait", "Wait until recovery_at"),
    "exhausted": ("This key's quota is used up.", "wait", "Wait until recovery_at"),
    "degraded": ("The service or model failed a moment ago.", "wait", "Wait until recovery_at"),
    "cap_reached": (
        "The route reached its spending limit.",
        "wait",
        "Wait for the next UTC day or month",
    ),
    "unknown_price": (
        "A spending limit needs both token prices.",
        "connect_project",
        "Connect the project in the dashboard instead",
    ),
    "unknown_spend": (
        "The cost of an earlier request is unknown, so the limit cannot be measured.",
        "wait",
        "Wait for the next UTC day or month",
    ),
    "accounting_unavailable": (
        "Paid use could not be recorded, so paid keys are paused.",
        "check_storage",
        "Free some disk space, then restart QuotaMesh",
    ),
}


def explained(decision):
    """One decision with its reason in words, for the caller of a blocked route."""
    reason = REASONS.get(decision["skip_reason"])
    if reason is None:
        return decision | {"explanation": "This key can be used.", "recovery_action": None}
    text, code, label = reason
    return decision | {"explanation": text, "recovery_action": {"code": code, "label": label}}


def decision_snapshot(app, slug="default"):
    """Decisions, the route and its keys at one moment. Never serialize the keys."""
    now = datetime.now(UTC)
    profile, targets, credentials, states, usage = app.state.store.routing_snapshot(now, slug)
    for credential in credentials:
        credential["secret_available"] = bool(
            credential["secret_value"] or os.environ.get(credential["env_name"] or "")
        )
    identities = {}
    for credential in credentials:
        secret = credential["secret_value"] or os.environ.get(credential["env_name"] or "", "")
        if secret:
            identity = (
                credential["provider_id"],
                credential["base_url"],
                hashlib.sha256(secret.encode()).digest(),
            )
            identities.setdefault(identity, []).append(credential)
    # Legacy/environment aliases of one physical key cannot bypass its observed blocks.
    for aliases in identities.values():
        if len(aliases) < 2:
            continue
        groups = {quota_key(c) for c in aliases}
        blocked = [
            (model, state)
            for (group, model), state in list(states.items())
            if group in groups
            and state.get("status") in {"COOLDOWN", "EXHAUSTED"}
            and (state.get("until") is None or datetime.fromisoformat(state["until"]) > now)
        ]
        for model, state in sorted(blocked, key=lambda item: item[1].get("until") or "9999"):
            for group in groups:
                states[(group, model)] = state
        status = next(
            (c["status"] for c in aliases if c["status"] in {"INVALID", "UNUSABLE"}), None
        )
        if status:
            for c in aliases:
                c["status"] = status
    decisions = (
        candidates(profile, targets, credentials, states, usage, now, app.state.degraded)
        if profile
        else []
    )
    if app.state.accounting_failed:
        for decision in decisions:
            if decision["plan_type"] in {"PAID", "UNKNOWN"}:
                decision.update(eligible=False, skip_reason="accounting_unavailable")
    return decisions, profile, {c["id"]: c for c in credentials}
