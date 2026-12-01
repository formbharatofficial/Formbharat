"""Deterministic phase planner for FormBharatAgent orchestration.

Chooses the next workflow phase from boolean state flags. Never invents
profile values or drives the browser — only returns what to do next.
"""

PHASES = frozenset({
    "understand_form",
    "check_eligibility",
    "prepare_application",
    "fill_application",
    "verify_application",
    "user_handoff",
    "done",
})


def _truthy(state, key):
    return bool((state or {}).get(key))


def next_step(state: dict) -> dict:
    """Return the next phase from orchestration state.

    Expected state keys:
      has_observation, page_protected, profile_ready, eligibility_done,
      filled, verified, handoff_required, stop_reason
    """
    state = state if isinstance(state, dict) else {}

    if _truthy(state, "page_protected") or _truthy(state, "handoff_required"):
        reason = str(state.get("stop_reason") or "").strip() or "protected_or_handoff"
        return {
            "phase": "user_handoff",
            "reason": reason,
            "needs_user": True,
            "protected": _truthy(state, "page_protected"),
        }

    if not _truthy(state, "has_observation"):
        return {
            "phase": "understand_form",
            "reason": "observation_required",
            "needs_user": False,
            "protected": False,
        }

    if not _truthy(state, "profile_ready"):
        return {
            "phase": "prepare_application",
            "reason": "profile_missing",
            "needs_user": True,
            "protected": False,
        }

    if not _truthy(state, "eligibility_done"):
        return {
            "phase": "check_eligibility",
            "reason": "eligibility_pending",
            "needs_user": False,
            "protected": False,
        }

    if not _truthy(state, "filled"):
        return {
            "phase": "fill_application",
            "reason": "ready_to_fill",
            "needs_user": False,
            "protected": False,
        }

    if not _truthy(state, "verified"):
        return {
            "phase": "verify_application",
            "reason": "filled_awaiting_verify",
            "needs_user": False,
            "protected": False,
        }

    return {
        "phase": "done",
        "reason": "verified_complete",
        "needs_user": False,
        "protected": False,
    }
