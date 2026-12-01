"""Isolated Point 3 PoC. The production browser never imports this module.

The bridge can describe a page only as an unread challenge. It has no click,
type, CDP, or submit operation. A network message is not an observation.
"""

_DENIED_TARGETS = ("otp", "password", "payment", "submit")


def observation(page_id, version=1):
    """Sanitized state. Input values are not part of this object."""
    return {
        "page_id": str(page_id or ""),
        "version": int(version),
        "challenge_present": True,
        "changed": False,
        "source": "unreadable_without_control",
    }


def accept_network_message(body):
    """Drop a page, extension, or forged completion claim, including its body."""
    if body:
        del body
    return {"accepted": False, "reason": "network_signal_is_not_human_proof"}


def authorize_resume(snapshot, *, expected_page_id, seen_version):
    """Fail closed. This PoC never treats a message as physical input."""
    if not isinstance(snapshot, dict):
        return {"resume": False, "reason": "invalid_observation", "actions": []}
    hidden = {"otp", "password", "value", "cookie", "authorization", "pin", "cvv"}
    if any(str(key).lower() in hidden for key in snapshot):
        return {"resume": False, "reason": "sensitive_data_rejected", "actions": []}
    if snapshot.get("page_id") != expected_page_id:
        return {"resume": False, "reason": "wrong_page", "actions": []}
    version = snapshot.get("version")
    if not isinstance(version, int) or version == seen_version:
        return {"resume": False, "reason": "stale_observation", "actions": []}
    if snapshot.get("challenge_present") is not False:
        return {"resume": False, "reason": "challenge_present", "actions": []}
    if snapshot.get("source") != "physical_hardware_event":
        return {"resume": False, "reason": "no_physical_proof", "actions": []}
    return {
        "resume": False,
        "reason": "physical_proof_not_established",
        "actions": [],
    }


def action_allowed(action, target):
    """Town on a separate fixture is the only candidate. It is still not run."""
    if action != "type" or target != "Town":
        return False
    if str(target or "").lower() in _DENIED_TARGETS:
        return False
    return True


def town_after(decision, fixture):
    """Leave the separate fixture unchanged unless resume is actually true."""
    if not isinstance(decision, dict) or decision.get("resume") is not True:
        return dict(fixture)
    if decision.get("actions") != [{"action": "type", "target": "Town"}]:
        return dict(fixture)
    updated = dict(fixture)
    updated["Town"] = "Lucknow"
    return updated
