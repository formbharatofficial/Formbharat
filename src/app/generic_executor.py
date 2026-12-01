"""Reusable page step for any supported form.

The step uses the shared field reading and the shared question plan.
It does not know a learner-licence script or a site URL.
An optional semantic proposer may name a profile key. It cannot emit a browser action.
"""

from app.browser import _same_value
from app.form_workflow import plan_page


def choose_page(urls, current="", learner=False):
    """Pick the open page. Only the learner walk may prefer its own site."""
    open_urls = [str(url or "") for url in urls or []]
    if learner:
        preferred = [
            url for url in open_urls
            if "sarathi" in url.lower() or "parivahan" in url.lower()
        ]
        if preferred:
            return preferred[-1]
    if current and current in open_urls:
        return current
    return open_urls[-1] if open_urls else current


def _shown_value(fields, target):
    for item in fields or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("label") or "") == target:
            if "value" not in item:
                return None
            return item.get("value")
    return None


def browser_actions(plan, fields=None):
    """Turn one page plan into type, select, re-read, or Next actions.

    A missing answer does not hide fills that are already verified.
    It does block Next.     A protected page still produces no profile or Next action.
    A validated registration field is the only typed field that can remain.
    """
    if not isinstance(plan, dict):
        return []
    stop = str(plan.get("stop") or "")
    if stop and stop not in {"need_answer", "protected"}:
        return []
    fields = fields or []
    actions = []
    for fill in plan.get("fills") or []:
        if fill.get("source") == "registration":
            if stop == "protected" or stop in {"", "need_answer"}:
                record_id = fill.get("record_id")
                target = str(fill.get("target") or "")
                if isinstance(record_id, int) and record_id > 0 and target:
                    actions.append({
                        "action": "type",
                        "target": target,
                        "source": "registration",
                        "record_id": record_id,
                        "profile_key": "",
                    })
            continue
        if stop == "protected":
            continue
        if not fill.get("profile_key") and fill.get("source") != "session":
            continue
        target = str(fill.get("target") or "")
        field_kind = ""
        field_type = ""
        for item in fields:
            if not isinstance(item, dict):
                continue
            if str(item.get("label") or "") != target:
                continue
            field_kind = str(item.get("kind") or "").lower()
            field_type = str(item.get("type") or "").lower()
            break
        if field_kind == "select" or field_type == "select":
            kind = "select"
        elif field_type in {"radio", "checkbox"}:
            kind = "check"
        else:
            kind = "type"
        value = fill.get("value") or ""
        if _same_value(_shown_value(fields, target), value, fold=(kind == "select")):
            continue
        action = {
            "action": kind,
            "target": target,
            "value": value,
            "source": fill.get("source") or "",
        }
        if kind == "type":
            action["profile_key"] = fill.get("profile_key") or ""
        actions.append(action)
    if stop and stop != "need_answer":
        return actions
    if plan.get("reobserve"):
        actions.append({"action": "reobserve"})
        return actions
    if stop:
        return actions
    if plan.get("advance"):
        actions.append(dict(plan["advance"]))
    return actions


def step(observation, profile=None, documents=None, session=None, proposer=None, board_context=None, registration_identity=None):
    """One consistent step: understand, ask or fill, then a safe move."""
    from app.gemini_semantic_provider import enabled_provider

    # Explicit proposer (FormBharatAgent / AI-first) wins; else optional env provider.
    chosen = proposer if proposer is not None else enabled_provider()
    plan = plan_page(
        observation,
        profile,
        documents,
        session,
        proposer=chosen,
        board_context=board_context,
        registration_identity=registration_identity,
    )
    fields = observation.get("fields") if isinstance(observation, dict) else []
    return {"plan": plan, "actions": browser_actions(plan, fields)}
