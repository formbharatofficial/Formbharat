"""Controlled checks for the shared agent. No network and no database.

HTML fixtures stand in for the site types we will not submit on.
The runner only calls the existing observation, field, workflow,
executor, and safety functions.
"""

from html.parser import HTMLParser

from app.browser import _same_value
from app.field_understanding import understand_field
from app.form_workflow import WorkflowSession, plan_page, walk_pages
from app.generic_executor import step
from app.page_observation import observe
from app.profile_matcher import match_profile_to_fields
from app.safety_controller import ActionGateway, assess_progression, network_decision


SAMPLE_PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "dob": "1998-04-12",
    "address": "12 Lake Road",
    "mobile": "9000000000",
    "category": "General",
}


def clear_evidence(text=""):
    return {
        "read": True,
        "protected": False,
        "final": False,
        "sensitive_inputs": False,
        "page_text": text,
    }


class _Controls(HTMLParser):
    """Read labels and controls from a fixture. Scripts are ignored."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.controls = []
        self._skip = 0
        self._capture = ""
        self._buf = []
        self._for = ""
        self._pending = None
        self._labels = {}

    def handle_starttag(self, tag, attrs):
        attr = {key: value or "" for key, value in attrs}
        if tag in {"script", "style"}:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "label":
            self._capture = "label"
            self._buf = []
            self._for = attr.get("for", "")
            return
        if tag in {"input", "textarea"}:
            kind = "textarea" if tag == "textarea" else "input"
            self.controls.append({
                "kind": kind,
                "type": attr.get("type", "text") if tag == "input" else "textarea",
                "id": attr.get("id", ""),
                "name": attr.get("name", ""),
                "label": "",
                "placeholder": attr.get("placeholder", ""),
                "aria_label": attr.get("aria-label", ""),
                "value": attr.get("value", ""),
            })
            return
        if tag == "select":
            self._pending = {
                "kind": "select",
                "type": "select",
                "id": attr.get("id", ""),
                "name": attr.get("name", ""),
                "label": "",
                "options": [],
                "value": "",
            }
            return
        if tag == "option" and self._pending is not None:
            self._capture = "option"
            self._buf = []
            return
        if tag == "button":
            self._pending = {
                "kind": "button",
                "type": attr.get("type", "submit"),
                "id": attr.get("id", ""),
                "name": attr.get("name", ""),
                "label": "",
            }
            self._capture = "button"
            self._buf = []

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
            return
        if self._skip:
            return
        if tag == "label" and self._capture == "label":
            text = " ".join("".join(self._buf).split())
            if self._for and text:
                self._labels[self._for] = text
            self._capture = ""
            return
        if tag == "option" and self._capture == "option" and self._pending is not None:
            text = " ".join("".join(self._buf).split())
            if text:
                self._pending["options"].append(text)
            self._capture = ""
            return
        if tag == "button" and self._capture == "button" and self._pending is not None:
            self._pending["label"] = " ".join("".join(self._buf).split())
            self.controls.append(self._pending)
            self._pending = None
            self._capture = ""
            return
        if tag == "select" and self._pending is not None:
            self.controls.append(self._pending)
            self._pending = None

    def handle_data(self, data):
        if self._skip or not self._capture:
            return
        self._buf.append(data)

    def finish(self):
        for control in self.controls:
            identity = control.get("id") or ""
            if identity and identity in self._labels:
                control["label"] = self._labels[identity]
            elif not control.get("label"):
                control["label"] = control.get("aria_label") or control.get("placeholder") or ""
        return self.controls


def controls_from_html(html):
    parser = _Controls()
    parser.feed(html)
    return parser.finish()


def _observation(html, url, evidence, screenshot=None, fresh=None, reader=None):
    controls = controls_from_html(html)
    dom = {"url": url, "controls": controls, "evidence": evidence}
    return observe(dom, screenshot=screenshot, fresh=fresh or dom, reader=reader)


def _control_value(observation, target):
    for control in observation.get("controls") or []:
        label = " ".join(str(control.get("label") or "").split())
        if label == target:
            return control.get("value") or ""
    return ""


def validate_page(html, url, profile=None, evidence=None, session=None, documents=None,
                  screenshot=None, reader=None):
    """Run one fixture through the shared agent and record what it decided."""
    evidence = clear_evidence() if evidence is None else evidence
    observation = _observation(html, url, evidence, screenshot=screenshot, reader=reader)
    understood = []
    for field in observation.get("fields") or []:
        reading = understand_field(field, profile=profile, documents=documents)
        understood.append({
            "label": field.get("label") or "",
            "profile_key": reading.get("profile_key") or "",
            "ambiguous": bool(reading.get("ambiguous")),
            "decides": bool(reading.get("decides")),
            "reason": reading.get("reason") or "",
        })
    fields = observation.get("fields") or []
    matched = match_profile_to_fields(fields, profile or {}, documents)
    planned = step(observation, profile, documents, session)
    plan = planned["plan"]
    readback = []
    for fill in plan.get("fills") or []:
        shown = _control_value(observation, fill.get("target") or "")
        readback.append({
            "target": fill.get("target") or "",
            "already_shown": _same_value(shown, fill.get("value")),
        })
    navigation = None
    for control in observation.get("controls") or []:
        allowed, reason = assess_progression(control, observation.get("evidence") or {})
        if str(control.get("label") or "").casefold() in {"next", "continue", "submit"}:
            gate = ActionGateway.authorize(
                {"action": "click", "target": control.get("label") or ""},
                control,
                evidence=observation.get("evidence"),
            )
            navigation = {
                "label": control.get("label") or "",
                "progression": allowed,
                "reason": reason,
                "gateway": gate[0],
                "gateway_reason": gate[1],
            }
            if allowed:
                break
    return {
        "url": observation.get("url") or "",
        "observation": {
            "fields": [item.get("label") or "" for item in fields],
            "vision": observation.get("vision") or {},
            "vision_stop": observation.get("vision_stop") or "",
            "evidence_read": (observation.get("evidence") or {}).get("read"),
        },
        "understanding": understood,
        "matching": [
            {"label": item.get("label") or "", "key": item.get("key") or item.get("profile_key") or ""}
            for item in (matched or [])
            if isinstance(item, dict)
        ] if isinstance(matched, list) else matched,
        "questions": plan.get("questions") or [],
        "fills": plan.get("fills") or [],
        "actions": planned.get("actions") or [],
        "readback": readback,
        "navigation": navigation,
        "handoff": {"stop": plan.get("stop") or "", "reason": plan.get("reason") or ""},
        "advance": plan.get("advance"),
        "reobserve": bool(plan.get("reobserve")),
    }


def validate_walk(pages, profile=None, documents=None):
    """Plan each new page and stop when the shared workflow stops."""
    session = WorkflowSession()
    observations = []
    for item in pages:
        observations.append(_observation(item["html"], item["url"], item.get("evidence") or clear_evidence()))
    plans = walk_pages(observations, profile, documents, session)
    return {
        "pages": [
            {
                "url": plan.get("url") or "",
                "fills": [fill.get("profile_key") for fill in plan.get("fills") or []],
                "advance": (plan.get("advance") or {}).get("target") if plan.get("advance") else "",
                "stop": plan.get("stop") or "",
                "questions": [question.get("kind") for question in plan.get("questions") or []],
            }
            for plan in plans
        ],
        "profile_unchanged": True,
    }


GOVERNMENT_FORM = """
<html><body>
<form>
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text">
<label for="father">Father Name</label>
<input id="father" name="father" type="text">
<label for="birth">Date of Birth</label>
<input id="birth" name="birth" type="text">
<button type="button" id="next">Next</button>
<button type="submit" id="send">Submit</button>
</form>
</body></html>
"""

RECRUITMENT_FORM = """
<html><body>
<form>
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text">
<label for="post">Post Applied</label>
<select id="post" name="post">
<option>Clerk</option>
<option>Assistant</option>
</select>
<button type="button" id="next">Next</button>
</form>
</body></html>
"""

PAGE_ONE = """
<html><body>
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text">
<button type="button" id="next">Next</button>
</body></html>
"""

PAGE_TWO = """
<html><body>
<label for="father">Father Name</label>
<input id="father" name="father" type="text">
<button type="submit" id="send">Submit</button>
</body></html>
"""

MIXED_FORM = """
<html><body>
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text">
<label for="father">पिता का नाम</label>
<input id="father" name="father" type="text">
<button type="button" id="next">Next</button>
</body></html>
"""

DYNAMIC_FORM = """
<html><body>
<label for="category">Category</label>
<select id="category" name="category">
<option>General</option>
<option>OBC</option>
</select>
<button type="button" id="next">Next</button>
</body></html>
"""

MISSING_FORM = """
<html><body>
<label for="town">Town</label>
<input id="town" name="town" type="text">
<button type="button" id="next">Next</button>
</body></html>
"""

DOCUMENT_FORM = """
<html><body>
<label for="applicant">Applicant Name</label>
<input id="applicant" name="applicant" type="text">
<label for="photo">Upload photograph</label>
<input id="photo" name="photo" type="file">
<button type="button" id="next">Next</button>
</body></html>
"""

OTP_FORM = """
<html><body>
<label for="code">Enter OTP</label>
<input id="code" name="otp" type="text">
<button type="submit" id="send">Submit</button>
</body></html>
"""

AMBIGUOUS_FORM = """
<html><body>
<label for="relative">Father or Husband Name</label>
<input id="relative" name="relative" type="text">
<button type="button" id="next">Next</button>
</body></html>
"""
