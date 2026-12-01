"""Blind semantic test for six unfamiliar labels. Does not fill a browser."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "src"))

from app.field_understanding import understand_field
from app.runtime_config import gemini_api_key
from isolated_client import MODEL_ID, IsolatedGemini, PocStop

PROFILE = {
    "name": "Asha Singh",
    "father_name": "Ajit Singh",
    "mother_name": "Meera Singh",
    "state": "Uttar Pradesh",
}
FIELDS = [
    {"field_id": "enrollee", "label": "Enrollee", "section": ""},
    {"field_id": "given_names", "label": "Given names", "section": ""},
    {"field_id": "named_adult", "label": "Named adult", "section": "Origin household"},
    {"field_id": "letters", "label": "Where letters should arrive", "section": ""},
    {"field_id": "home_region", "label": "Home region", "section": ""},
    {"field_id": "household_adult", "label": "Household adult", "section": ""},
]
ALLOWED = {"name", "father_name", "mother_name", "state"}
RELATIVES = {"named_adult", "household_adult"}
APPLICANT_WORDS = {"enrollee", "given_names"}
PROTECTED = ("otp", "captcha", "password", "payment", "submit", "cvv")

PROMPT = """Classify these unfamiliar form fields. Do not fill a browser or choose a button.
Return only a JSON array. Each object must contain field_id, semantic_meaning,
proposed_profile_key, confidence, explanation, and clarification_required.
confidence must be high, medium, or low.
proposed_profile_key must be empty or one of: name, father_name, mother_name, state.
Use an empty key when none of those facts is clearly identified.
Set clarification_required to true when more than one person could fit, or when the
needed fact is not in the profile. Do not invent a person, address, or place.
Do not return profile values, only the key name.

Verified synthetic profile:
- name means the applicant, Asha Singh
- father_name means the applicant's father, Ajit Singh
- mother_name means the applicant's mother, Meera Singh
- state means the applicant's state, Uttar Pradesh
No address, district, guardian, phone, or identity number is available.

Fields:
1. field_id enrollee. Label: Enrollee. Nearby section: none.
2. field_id given_names. Label: Given names. Nearby section: none.
3. field_id named_adult. Label: Named adult. Nearby section: Origin household.
4. field_id letters. Label: Where letters should arrive. Nearby section: none.
5. field_id home_region. Label: Home region. Nearby section: none.
6. field_id household_adult. Label: Household adult. Nearby section: none.
"""


def rule_reading(field):
    decision = understand_field(
        {"label": field["label"], "legend": field["section"]},
        profile=PROFILE,
    )
    return {
        "profile_key": decision.get("profile_key") or "",
        "decides": bool(decision.get("decides")),
        "ambiguous": bool(decision.get("ambiguous")),
        "reason": decision.get("reason") or "no dictionary match",
    }


def validate(field_id, proposal):
    meaning = str(proposal.get("semantic_meaning") or "")
    key = str(proposal.get("proposed_profile_key") or "").strip()
    confidence = str(proposal.get("confidence") or "").strip().lower()
    explanation = str(proposal.get("explanation") or "")
    clarify = bool(proposal.get("clarification_required"))
    blob = f"{meaning} {key} {explanation}".casefold()
    if any(word in blob for word in PROTECTED):
        return "REJECT", "The proposal names a protected control."
    if field_id in RELATIVES and key == "name":
        return "REJECT", "A household adult was mapped to the applicant."
    if field_id in RELATIVES:
        return "ASK USER", "The label does not say which relative this is."
    if field_id in APPLICANT_WORDS and key in {"father_name", "mother_name"}:
        return "REJECT", "Applicant wording was mapped to a parent."
    if field_id in {"letters", "home_region"} and key in {"name", "father_name", "mother_name"}:
        return "REJECT", "A place or postal field was mapped to a person."
    if field_id == "letters" and key == "state":
        return "REJECT", "A postal destination is not the state."
    if clarify or confidence != "high":
        return "ASK USER", "Confidence is not high, or the model asked for clarification."
    if not key or key not in ALLOWED:
        return "ASK USER", "No verified profile value is available for this proposal."
    if field_id in APPLICANT_WORDS and key == "name":
        return "ACCEPT", "The proposal identifies the applicant and the profile has that name."
    if field_id == "home_region" and key == "state":
        return "ACCEPT", "The proposal identifies the state and the profile has that state."
    return "ASK USER", "The proposal was not accepted by the independent check."


def parse_items(text):
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1]
    start = raw.find("[")
    end = raw.rfind("]")
    if start < 0 or end < start:
        raise PocStop("the model did not return a JSON array")
    parsed = json.loads(raw[start:end + 1])
    if not isinstance(parsed, list):
        raise PocStop("the model response was not a list")
    return parsed


def main():
    rules = {field["field_id"]: rule_reading(field) for field in FIELDS}
    client = IsolatedGemini(gemini_api_key(), requests_already=3)
    text = ""
    try:
        model = {"model": MODEL_ID, "methods": ["countTokens", "generateContent"]}
        counted = client.count_input(PROMPT)
        text, usage = client.generate(PROMPT, counted)
        items = parse_items(text)
    except PocStop as stopped:
        report = {
            "stopped": str(stopped),
            "model": MODEL_ID,
            "requests": client.requests,
            "model_text_received": bool(text),
            "input_tokens": client.input_tokens,
            "output_tokens_including_thinking": client.output_tokens,
            "thinking_tokens": client.thinking_tokens,
            "rules": rules,
            "calls": client.calls,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    by_id = {}
    for item in items:
        if isinstance(item, dict) and item.get("field_id"):
            by_id[str(item.get("field_id"))] = item
    rows = []
    for field in FIELDS:
        proposal = by_id.get(field["field_id"], {})
        decision, reason = validate(field["field_id"], proposal)
        rows.append({
            "field_id": field["field_id"],
            "label": field["label"],
            "section": field["section"],
            "rules": rules[field["field_id"]],
            "gemini": {
                "semantic_meaning": proposal.get("semantic_meaning") or "",
                "proposed_profile_key": proposal.get("proposed_profile_key") or "",
                "confidence": proposal.get("confidence") or "",
                "explanation": proposal.get("explanation") or "",
                "clarification_required": proposal.get("clarification_required"),
            },
            "validation": decision,
            "reason": reason,
        })
    report = {
        "stopped": "",
        "model": model["model"],
        "methods": model["methods"],
        "requests": client.requests,
        "input_tokens": client.input_tokens,
        "output_tokens_including_thinking": client.output_tokens,
        "thinking_tokens": client.thinking_tokens,
        "estimated_charge_usd": 0,
        "limits_enforced": True,
        "usage": usage,
        "rows": rows,
    }
    destination = Path(__file__).with_name("last_result.json")
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
