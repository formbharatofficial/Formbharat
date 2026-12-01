"""Offline Sarathi UP pilot evidence + field report writer.

Does not open a live government site. Builds the field-by-field report from
existing Universal Engine mapping + fill gates. Live CAPTCHA/OTP stays Pending.
"""

import json
from pathlib import Path

from app.field_understanding import name_piece_of, understand_field
from app.fill_semantics import accept_fill_value
from app.profile_parts import written_value
from app.source_resolver import resolve_field_source


# Synthetic shape only — mirrors test fixtures; not live credentials.
PROFILE = {
    "name": "SHIV SINGH",
    "father_name": "RAMESH KUMAR",
    "gender": "male",
    "dob": "1994-04-13",
    "mobile": "9015085550",
    "email": "user@example.com",
    "state": "Uttar Pradesh",
    "district": "Fatehpur",
    "pincode": "22641",  # incomplete 5-digit — must stay skipped
    "address": "VILLAGE-SAIDPUR, POST-DAMPUR",
}

PROFILE_COMPLETE_PIN = dict(PROFILE)
PROFILE_COMPLETE_PIN["pincode"] = "226410"

# Logical pilot fields requested in acceptance criteria.
PILOT_FIELDS = [
    ("state", "licenceFromState", "select", "State"),
    ("name_first", "fname", "text", "First Name"),
    ("name_last", "lname", "text", "Last Name"),
    ("father_first", "swdfName", "text", "First Name"),
    ("father_last", "swdlName", "text", "Last Name"),
    ("gender", "gender1", "radio", "Male"),
    ("dob", "dateOfBirth", "text", "Date of Birth"),
    ("address", "presHouseNo", "text", "House No"),
    ("district", "presDistrict", "select", "District"),
    ("pin", "presPinCode", "text", "Pin Code"),
    ("mobile", "mobileNumber", "text", "Mobile Number"),
    ("email", "email", "email", "Email"),
    ("rto", "licenceFromRTO", "select", "RTO"),
    ("qual", "eduQual", "select", "Qualification"),
    ("cov", "cov", "checkbox", "COV"),
]

REPORT_PATH = Path(__file__).resolve().parents[2] / "sarathi-pilot-field-report.json"


def _row(logical, control_id, status, note, profile_key=""):
    return {
        "logical": logical,
        "control_id": control_id,
        "profile_key": profile_key,
        "status": status,
        "note": note,
        # Never embed profile values.
    }


def build_pilot_report(profile=None):
    profile = profile if isinstance(profile, dict) else PROFILE
    fields = []
    for logical, control_id, control_type, label in PILOT_FIELDS:
        box = {
            "id": control_id,
            "name": control_id,
            "type": control_type,
            "label": label,
        }
        if logical in {"rto", "qual", "cov"}:
            src = resolve_field_source(box, profile=profile)
            fields.append(_row(
                logical, control_id, "skipped",
                src.get("reason") or "no verified profile key — user/site choice",
                profile_key="",
            ))
            continue
        if logical == "pin":
            src = resolve_field_source(box, profile=profile)
            if not src.get("value_available"):
                fields.append(_row(
                    logical, control_id, "skipped",
                    "incomplete pincode rejected — not invented",
                    profile_key=src.get("profile_key") or "pincode",
                ))
                continue
        reading = understand_field(box, profile=profile)
        key = str(reading.get("profile_key") or "")
        if not key:
            fields.append(_row(logical, control_id, "pending", reading.get("reason") or "unmapped"))
            continue
        value = written_value(key, profile.get(key), box)
        ok, reason = accept_fill_value(key, value, box) if value else (False, "empty")
        src = resolve_field_source(box, profile=profile)
        if src.get("status") == "ready" and ok:
            piece = name_piece_of(box) or reading.get("name_piece") or ""
            fields.append(_row(
                logical, control_id, "ready_offline",
                f"mapped+gated piece={piece or '-'}",
                profile_key=key,
            ))
        elif src.get("status") in {"missing", "blocked"} or not ok:
            fields.append(_row(
                logical, control_id, "skipped",
                reason or src.get("reason") or "not ready",
                profile_key=key,
            ))
        else:
            fields.append(_row(
                logical, control_id, "pending",
                src.get("reason") or "uncertain",
                profile_key=key,
            ))

    ready = sum(1 for item in fields if item["status"] == "ready_offline")
    skipped = sum(1 for item in fields if item["status"] == "skipped")
    pending = sum(1 for item in fields if item["status"] == "pending")
    return {
        "pilot": "sarathi_up",
        "mode": "offline_engine_evidence",
        "live_browser": False,
        "live_pending_reason": (
            "Live Sarathi UP page requires user OTP/CAPTCHA; automation must hand off. "
            "No Final Submit / Payment attempted. Offline field mapping evidence recorded."
        ),
        "safety": {
            "otp": "user_controlled",
            "captcha": "user_controlled",
            "payment": "user_controlled",
            "final_submit": "user_controlled",
        },
        "counts": {"ready_offline": ready, "skipped": skipped, "pending": pending},
        "fields": fields,
        "notes": [
            "Incomplete 5-digit pin stays skipped",
            "RTO / qualification / COV skipped without verified keys",
            "Father boxes never accept applicant name key",
            "No PII values stored in this report",
        ],
    }


def test_sarathi_pilot_offline_report_written():
    report = build_pilot_report(PROFILE)
    assert report["counts"]["ready_offline"] >= 8
    pin = next(item for item in report["fields"] if item["logical"] == "pin")
    assert pin["status"] == "skipped"
    rto = next(item for item in report["fields"] if item["logical"] == "rto")
    assert rto["status"] == "skipped"
    father = next(item for item in report["fields"] if item["logical"] == "father_first")
    assert father["status"] == "ready_offline"
    assert father["profile_key"] == "father_name"
    # Complete pin becomes ready.
    complete = build_pilot_report(PROFILE_COMPLETE_PIN)
    pin_ok = next(item for item in complete["fields"] if item["logical"] == "pin")
    assert pin_ok["status"] == "ready_offline"
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    assert REPORT_PATH.exists()
    loaded = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    blob = json.dumps(loaded)
    assert PROFILE["name"] not in blob
    assert PROFILE["mobile"] not in blob
    assert "22641" not in blob
