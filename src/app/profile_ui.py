from flask import jsonify, render_template_string, request, redirect, url_for
from app.profile import init_db, save_profile, get_profile
from app.request_guard import issue_csrf_token

PROFILE_PAGE = """
<!doctype html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FormBharat - Profile</title>
<style>
body{font-family:Arial,sans-serif;background:#f4f7f6;margin:0;padding:20px}
.container{max-width:700px;margin:auto}
.card{background:white;padding:20px;border-radius:14px;box-shadow:0 2px 8px rgba(0,0,0,.08)}
h1{color:#146c43}
label{display:block;margin-top:14px;margin-bottom:6px;font-weight:bold}
input,select{width:100%;box-sizing:border-box;padding:13px;border:1px solid #ccc;border-radius:8px;font-size:16px}
button{width:100%;margin-top:20px;padding:14px;background:#146c43;color:white;border:0;border-radius:8px;font-size:17px;font-weight:bold}
.success{color:#146c43;font-weight:bold;margin-bottom:12px}
.verify{margin:18px 0;padding:16px;border-radius:12px;border:1px solid #cfe8d9;background:#f7fbf8}
.verify.warn{border-color:#e8c48a;background:#fff8ee}
.verify.block{border-color:#e2a3a3;background:#fff5f5}
.verify h2{margin:0 0 8px;color:#146c43;font-size:20px}
.verify .count{margin:4px 0}
.verify .row{margin-top:12px;padding-top:12px;border-top:1px solid #e4eee8}
.verify a,.verify button.link{display:inline-block;margin:6px 8px 0 0;padding:8px 12px;background:#146c43;color:#fff;border-radius:8px;text-decoration:none;border:0;font-size:14px;width:auto}
.verify .secondary{background:#3d5a4c}
.note{color:#444;font-size:14px}
</style>
</head>
<body>
<div class="container">
<div class="card">
<h1>My Profile</h1>
<p>Apni personal information manage karein</p>
<p class="note">Active Profile only / केवल एक सक्रिय प्रोफ़ाइल। Documents, verification, eligibility और Assisted Form Filling इसी प्रोफ़ाइल से जुड़े हैं।</p>
<p><a id="my-registrations" href="{{ registrations_url }}">My Registrations / मेरी रजिस्ट्रेशन जानकारी</a></p>
<div class="fb-meter">
<p><strong>Bhare hue fields {{ complete }}%</strong></p>
<i style="--fb-fill: {{ complete }}%"></i>
</div>

{% if saved %}
<div class="success">✓ Profile saved successfully</div>
{% endif %}

<section id="profile-verification" class="verify {% if verification.blocked %}block{% elif verification.conflicts %}warn{% endif %}">
<h2>PROFILE VERIFICATION / प्रोफ़ाइल जाँच</h2>
<p><strong>{{ verification.overall_en }}</strong></p>
<p>{{ verification.overall_hi }}</p>
<p class="count">Matched / मेल: {{ verification.matched }} · Conflicts / अंतर: {{ verification.conflicts }} · Review / जाँच: {{ verification.review }}</p>
{% if verification.blocked %}
<p><strong>Name mismatch detected.</strong> Assisted Form Filling is paused until you correct the Profile or the document.</p>
<p>सहायता से फॉर्म भरना तब तक रुकेगा जब तक प्रोफ़ाइल या दस्तावेज़ सही नहीं होता।</p>
{% endif %}
{% for item in verification.checks %}
{% if item.status != 'match' and item.status != 'not_applicable' %}
<div class="row">
<p><strong>{{ item.field_en }} / {{ item.field_hi }} — {{ item.status_en }} / {{ item.status_hi }}</strong></p>
{% if item.field_key %}
<p>Profile {{ item.field_en }}: {{ item.profile_value or '—' }}</p>
<p>Document: {{ item.document_label }} ({{ item.document_name }})</p>
<p>Document {{ item.field_en }}: {{ item.document_value or '—' }}</p>
{% else %}
<p>Document: {{ item.document_label }} ({{ item.document_name }})</p>
{% endif %}
<p>{{ item.reason_en }}</p>
<p>{{ item.reason_hi }}</p>
<p>Action required / आवश्यक कार्रवाई: {{ item.action_en }}</p>
<p>{{ item.action_hi }}</p>
<a href="#profile-name">Edit Profile / प्रोफ़ाइल संपादित करें</a>
<a class="secondary" href="{{ documents_url }}">Replace Document / दस्तावेज़ बदलें</a>
<a class="secondary" href="{{ documents_url }}">Review Document / दस्तावेज़ देखें</a>
</div>
{% endif %}
{% endfor %}
<form method="POST" action="{{ verify_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<button class="secondary" type="submit">Re-run Verification / फिर जाँचें</button>
</form>
</section>

<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">

<h2 class="fb-section fb-sec-personal">Personal Details</h2>
<label>Full Name</label>
<input id="profile-name" name="name" value="{{ profile.name }}" placeholder="Enter your name">

<label>Email</label>
<input name="email" value="{{ profile.email }}" placeholder="Enter email">

<label>Mobile Number</label>
<input name="mobile" value="{{ profile.mobile }}" placeholder="Enter mobile number">

<label>Date of Birth</label>
<input name="dob" type="date" value="{{ profile.dob }}">

<label>Gender</label>
<input name="gender" value="{{ profile.gender }}" placeholder="Male / Female / Other">

<label>Nationality</label>
<input name="nationality" value="{{ profile.nationality }}" placeholder="Nationality">

<h2 class="fb-section fb-sec-category">Category &amp; Other Information</h2>
<label>Category</label>
<input name="category" value="{{ profile.category }}" placeholder="General / OBC / SC / ST / EWS">

<h2 class="fb-section fb-sec-family">Family Details</h2>
<label>Father Name</label>
<input name="father_name" value="{{ profile.father_name }}" placeholder="Father's name">

<label>Mother Name</label>
<input name="mother_name" value="{{ profile.mother_name }}" placeholder="Mother's name">

<label>Guardian Name / अभिभावक</label>
<input name="guardian_name" value="{{ profile.guardian_name }}" placeholder="Only if different from father and mother">
<p>खाली रहने पर guardian नहीं भरा जाता। यह आपका अपना नाम नहीं है।</p>

<h2 class="fb-section fb-sec-address">Address Details</h2>
<label>Address</label>
<input name="address" value="{{ profile.address }}" placeholder="Full address">

<label>State</label>
<input name="state" value="{{ profile.state }}" placeholder="State">

<label>District</label>
<input name="district" value="{{ profile.district }}" placeholder="District">

<label>Pincode</label>
<input name="pincode" value="{{ profile.pincode }}" placeholder="Pincode">

<h2 class="fb-section fb-sec-education">Education Details</h2>
<label>10th Roll Number</label>
<input name="tenth_roll_number" value="{{ profile.tenth_roll_number }}">

<label>10th Passing Year</label>
<input name="tenth_passing_year" value="{{ profile.tenth_passing_year }}">

<label>10th Marks</label>
<input name="tenth_marks" value="{{ profile.tenth_marks }}">

<label>10th Percentage</label>
<input name="tenth_percentage" value="{{ profile.tenth_percentage }}">

<label>12th Roll Number</label>
<input name="twelfth_roll_number" value="{{ profile.twelfth_roll_number }}">

<label>12th Passing Year</label>
<input name="twelfth_passing_year" value="{{ profile.twelfth_passing_year }}">

<label>12th Marks</label>
<input name="twelfth_marks" value="{{ profile.twelfth_marks }}">

<label>12th Percentage</label>
<input name="twelfth_percentage" value="{{ profile.twelfth_percentage }}">

<label>Graduation Degree</label>
<input name="graduation_degree" value="{{ profile.graduation_degree }}">

<label>Graduation Roll Number</label>
<input name="graduation_roll_number" value="{{ profile.graduation_roll_number }}">

<label>Graduation Passing Year</label>
<input name="graduation_passing_year" value="{{ profile.graduation_passing_year }}">

<label>Graduation Marks</label>
<input name="graduation_marks" value="{{ profile.graduation_marks }}">

<label>Graduation Percentage</label>
<input name="graduation_percentage" value="{{ profile.graduation_percentage }}">

<label>Post Graduation Degree</label>
<input name="post_graduation_degree" value="{{ profile.post_graduation_degree }}">

<label>Post Graduation Roll Number</label>
<input name="post_graduation_roll_number" value="{{ profile.post_graduation_roll_number }}">

<label>Post Graduation Passing Year</label>
<input name="post_graduation_passing_year" value="{{ profile.post_graduation_passing_year }}">

<label>Post Graduation Marks</label>
<input name="post_graduation_marks" value="{{ profile.post_graduation_marks }}">

<label>Post Graduation Percentage</label>
<input name="post_graduation_percentage" value="{{ profile.post_graduation_percentage }}">

<label>Diploma Name</label>
<input name="diploma_name" value="{{ profile.diploma_name }}">

<label>Diploma Roll Number</label>
<input name="diploma_roll_number" value="{{ profile.diploma_roll_number }}">

<label>Diploma Passing Year</label>
<input name="diploma_passing_year" value="{{ profile.diploma_passing_year }}">

<label>Diploma Marks</label>
<input name="diploma_marks" value="{{ profile.diploma_marks }}">

<label>Diploma Percentage</label>
<input name="diploma_percentage" value="{{ profile.diploma_percentage }}">

<label>Other Qualification</label>
<input name="other_qualification" value="{{ profile.other_qualification }}">


<label>Country</label>
<select name="country">
<option value="in" {% if profile.country == "in" %}selected{% endif %}>India</option>
<option value="us" {% if profile.country == "us" %}selected{% endif %}>USA</option>
</select>

<button type="submit">Save Changes</button>
</form>
</div>
</div>
</body>
</html>
"""

_PROGRESS_FIELDS = (
    "name",
    "email",
    "mobile",
    "dob",
    "gender",
    "nationality",
    "category",
    "father_name",
    "mother_name",
    "guardian_name",
    "address",
    "state",
    "district",
    "pincode",
    "tenth_roll_number",
    "tenth_passing_year",
    "tenth_marks",
    "tenth_percentage",
    "twelfth_roll_number",
    "twelfth_passing_year",
    "twelfth_marks",
    "twelfth_percentage",
    "graduation_degree",
    "graduation_roll_number",
    "graduation_passing_year",
    "graduation_marks",
    "graduation_percentage",
    "post_graduation_degree",
    "post_graduation_roll_number",
    "post_graduation_passing_year",
    "post_graduation_marks",
    "post_graduation_percentage",
    "diploma_name",
    "diploma_roll_number",
    "diploma_passing_year",
    "diploma_marks",
    "diploma_percentage",
    "other_qualification",
)


REGISTRATIONS_PAGE = """
<!doctype html>
<html lang="{{ lang }}">
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{% if lang == 'en' %}My Registrations{% else %}मेरी रजिस्ट्रेशन जानकारी{% endif %}</title>
<style>
body{font-family:Arial,sans-serif;background:#f4f7f6;margin:0;padding:16px}
.container{max-width:430px;margin:auto}
.card{background:white;padding:16px;border-radius:14px;box-shadow:0 2px 8px rgba(0,0,0,.08);margin-bottom:12px}
h1{color:#146c43;font-size:1.4rem}
label{display:block;margin-top:12px;font-weight:bold}
input[type=text]{width:100%;box-sizing:border-box;padding:13px;border:1px solid #ccc;border-radius:8px;font-size:16px}
button{width:100%;margin-top:12px;padding:14px;background:#146c43;color:white;border:0;border-radius:8px;font-size:16px;font-weight:bold}
.check{font-weight:normal}
.note{color:#5d7088}
.warn{background:#fff4e0;border-radius:12px;padding:10px}
a{color:#146c43}
</style>
</head>
<body>
<div class="container" data-profile="{{ profile_slot }}">
<p><a href="{{ profile_url }}">{% if lang == 'en' %}Profile{% else %}प्रोफाइल{% endif %}</a>
· <a href="{{ switch_hi }}">हिन्दी</a>
· <a href="{{ switch_en }}">English</a></p>
<section class="card">
<h1 id="my-registrations-title">{% if lang == 'en' %}My Registrations{% else %}मेरी रजिस्ट्रेशन जानकारी{% endif %}</h1>
<p class="note">{% if lang == 'en' %}Each card is a separate registration. A number saved for one board is never used for another board. SSC One Time Registration and the RRB Candidate Account cannot be interchanged.{% else %}हर कार्ड अलग रजिस्ट्रेशन है। एक बोर्ड का नंबर दूसरे बोर्ड के लिए नहीं चलेगा। SSC की One Time Registration और RRB का Candidate Account आपस में नहीं बदल सकते।{% endif %}</p>
<p class="note">{% if lang == 'en' %}A saved number is user-confirmed. FormBharat does not check it on the official portal.{% else %}सेव नंबर आपकी पुष्टि है। FormBharat इसे आधिकारिक पोर्टल पर जाँचता नहीं।{% endif %}</p>
{% if notice == 'saved' %}<p class="note">{% if lang == 'en' %}Saved for this board only.{% else %}सिर्फ इस बोर्ड के लिए सेव हुआ।{% endif %}</p>{% endif %}
{% if notice == 'deleted' %}<p class="note">{% if lang == 'en' %}Deleted.{% else %}मिटा दिया।{% endif %}</p>{% endif %}
{% if notice == 'consent' %}<p class="warn">{% if lang == 'en' %}Nothing was saved. Tick the permission box first.{% else %}कुछ सेव नहीं हुआ। पहले अनुमति का बॉक्स चुनें।{% endif %}</p>{% endif %}
{% if notice == 'confirm' %}<p class="warn">{% if lang == 'en' %}Nothing changed. Tick the confirmation box.{% else %}कुछ नहीं बदला। पुष्टि का बॉक्स चुनें।{% endif %}</p>{% endif %}
{% if notice == 'blocked' %}<p class="warn">{% if lang == 'en' %}This old record is blocked and was not changed.{% else %}यह पुराना रिकॉर्ड रुका हुआ है और बदला नहीं गया।{% endif %}</p>{% endif %}
{% if notice == 'error' %}<p class="warn">{% if lang == 'en' %}The record was not saved.{% else %}रिकॉर्ड सेव नहीं हुआ।{% endif %}</p>{% endif %}
</section>
{% for card in cards %}
<article class="card" data-board="{{ card.board }}" data-record-type="{{ card.record_type }}" data-state="{{ card.state }}">
<h2>{% if lang == 'en' %}{{ card.board_name_en }}{% else %}{{ card.board_name_hi }}{% endif %}</h2>
<p>{% if lang == 'en' %}{{ card.account_name_en }}{% else %}{{ card.account_name_hi }}{% endif %}</p>
<p class="note">{{ card.record_type }}</p>
{% if card.portal_url %}<p><a href="{{ card.portal_url }}" target="_blank" rel="noopener noreferrer">{% if lang == 'en' %}Official page{% else %}आधिकारिक पेज{% endif %}</a></p>{% endif %}
{% if card.state == 'missing' %}
<p data-state="missing">{% if lang == 'en' %}No number saved.{% else %}कोई नंबर सेव नहीं है।{% endif %}</p>
{% elif card.state == 'blocked' %}
<p class="warn" data-state="blocked">{% if lang == 'en' %}An older record is stored, but its number is hidden and cannot be shown or replaced here.{% else %}पुराना रिकॉर्ड है, पर उसका नंबर छिपा है। यहाँ नहीं दिखेगा और बदलेगा नहीं।{% endif %}</p>
{% elif card.state == 'saved' %}
<p data-state="saved">{% if lang == 'en' %}Saved number{% else %}सेव नंबर{% endif %}: <span class="saved-number">{{ card.number }}</span></p>
<p class="note">{% if lang == 'en' %}User-confirmed. Not verified by the portal.{% else %}आपकी पुष्टि। पोर्टल ने जाँच नहीं की।{% endif %}</p>
{% endif %}
<p class="note">{% if lang == 'en' %}FormBharat stores this number only for {{ card.board_name_en }} forms. You can replace or delete it later.{% else %}FormBharat यह नंबर केवल {{ card.board_name_hi }} के फॉर्म के लिए रखेगा। बाद में बदल या मिटा सकते हैं।{% endif %}</p>
{% if card.state == 'missing' or card.state == 'saved' %}
<form method="POST" action="{{ action_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="lang" value="{{ lang }}">
<input type="hidden" name="board" value="{{ card.board }}">
<input type="hidden" name="action" value="save">
<label for="number-{{ card.board }}">{% if lang == 'en' %}Registration number{% else %}रजिस्ट्रेशन नंबर{% endif %}</label>
<input id="number-{{ card.board }}" name="registration_number" type="text" autocomplete="off" inputmode="text">
<label class="check"><input type="checkbox" name="consent" value="yes"> {% if lang == 'en' %}I allow FormBharat to store this number for this board only.{% else %}मैं अनुमति देता हूँ कि FormBharat यह नंबर सिर्फ इस बोर्ड के लिए सेव करे।{% endif %}</label>
{% if card.state == 'saved' %}
<label class="check"><input type="checkbox" name="confirm_replace" value="yes"> {% if lang == 'en' %}Replace the saved number.{% else %}सेव नंबर बदलें।{% endif %}</label>
{% endif %}
<button type="submit">{% if card.state == 'saved' %}{% if lang == 'en' %}Replace{% else %}बदलें{% endif %}{% else %}{% if lang == 'en' %}Save{% else %}सेव करें{% endif %}{% endif %}</button>
</form>
{% endif %}
{% if card.record_id %}
<form method="POST" action="{{ action_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="lang" value="{{ lang }}">
<input type="hidden" name="board" value="{{ card.board }}">
<input type="hidden" name="record_id" value="{{ card.record_id }}">
<input type="hidden" name="action" value="delete">
<label class="check"><input type="checkbox" name="confirm_delete" value="yes"> {% if lang == 'en' %}Delete this board's record.{% else %}इस बोर्ड का रिकॉर्ड मिटाएँ।{% endif %}</label>
<button type="submit">{% if lang == 'en' %}Delete{% else %}मिटाएँ{% endif %}</button>
</form>
{% endif %}
</article>
{% endfor %}
</div>
</body>
</html>
"""


def _registration_language():
    choice = str(request.args.get("lang") or request.form.get("lang") or "hi").strip().lower()
    return "en" if choice == "en" else "hi"


def _registration_cards(slot):
    from app.board_registration import list_board_configs, list_records

    saved = {item["board"]: item for item in list_records(slot)}
    cards = []
    for board in list_board_configs():
        record = saved.get(board["board"])
        number = ""
        record_id = None
        if record is None:
            state = "missing"
        elif record.get("number_storage") == "legacy_plaintext_blocked" or not record.get("number_readable"):
            state = "blocked"
            record_id = record.get("id")
        else:
            state = "saved"
            number = record.get("registration_number") or ""
            record_id = record.get("id")
        cards.append({
            "board": board["board"],
            "record_type": board["record_type"],
            "board_name_hi": board["board_name_hi"],
            "board_name_en": board["board_name_en"],
            "account_name_hi": board["account_name_hi"],
            "account_name_en": board["account_name_en"],
            "portal_url": board.get("portal_url") or "",
            "state": state,
            "number": number,
            "record_id": record_id,
        })
    return cards


def _registration_action(slot, language):
    from app.board_registration import BoardRegistrationError, delete_record, save_record

    action = str(request.form.get("action") or "").strip().lower()
    board = str(request.form.get("board") or "").strip().lower()
    if action == "delete":
        if request.form.get("confirm_delete") != "yes":
            return "confirm"
        try:
            record_id = int(request.form.get("record_id") or "")
        except (TypeError, ValueError):
            return "error"
        try:
            delete_record(slot, record_id)
        except BoardRegistrationError:
            return "error"
        return "deleted"
    if action != "save":
        return "error"
    if request.form.get("consent") != "yes":
        return "consent"
    cards = {card["board"]: card for card in _registration_cards(slot)}
    current = cards.get(board)
    if current is None:
        return "error"
    if current["state"] == "blocked":
        return "blocked"
    if current["state"] == "saved" and request.form.get("confirm_replace") != "yes":
        return "confirm"
    try:
        save_record(slot, {
            "board": board,
            "account_path": "existing",
            "registration_number": request.form.get("registration_number"),
            "consent": True,
            "consent_language": language,
            "replace": current["state"] == "saved",
        })
    except BoardRegistrationError as error:
        if error.code == "legacy_plaintext":
            return "blocked"
        return "error"
    return "saved"


def _filled_percent(profile):
    filled = sum(
        1
        for key in _PROGRESS_FIELDS
        if str(profile.get(key) or "").strip()
    )
    return round(100 * filled / len(_PROGRESS_FIELDS))


def register_profile_ui(app):
    init_db()
    from app.ownership import (
        SlotAccessError,
        assert_slot_access,
        current_user_id,
        guard_response,
        owned_slot_for_session,
    )

    def profile_id_from_path(profile_id):
        try:
            return int(profile_id)
        except (TypeError, ValueError):
            raise ValueError("profile_id must be an integer between 1 and 5")

    def selected_slot():
        if current_user_id() is None:
            raise SlotAccessError("Login is required.")
        return owned_slot_for_session()

    @app.route("/profile", methods=["GET", "POST"])
    def profile_page():
        try:
            slot = selected_slot()
        except SlotAccessError as error:
            logged_in = current_user_id() is not None
            return render_template_string(
                """
                <p>{{ message }}</p>
                {% if logged_in %}
                <p>पुरानी प्रोफ़ाइल जोड़ने या Active Profile देखने के लिए Account खोलें। नये खाली प्रोफ़ाइल स्लॉट My Profile से बनते हैं जब स्लॉट खाली हो।</p>
                <p><a href="{{ account_url }}">Account</a> · <a href="/">Home</a></p>
                {% else %}
                <p>फिर से लॉग इन करें। Login के बाद My Profile उसी अकाउंट की Active Profile खोलेगा।</p>
                <p><a href="{{ account_url }}">Login / Account</a></p>
                {% endif %}
                """,
                message=str(error),
                logged_in=logged_in,
                account_url="/account",
            ), 403
        if request.method == "POST":
            save_profile({
                "name": request.form.get("name", ""),
                "email": request.form.get("email", ""),
                "mobile": request.form.get("mobile", ""),
                "dob": request.form.get("dob", ""),
                "address": request.form.get("address", ""),
                "country": request.form.get("country", "in"),
                "father_name": request.form.get("father_name", ""),
                "mother_name": request.form.get("mother_name", ""),
                "guardian_name": request.form.get("guardian_name", ""),
                "gender": request.form.get("gender", ""),
                "nationality": request.form.get("nationality", ""),
                "category": request.form.get("category", ""),
                "state": request.form.get("state", ""),
                "district": request.form.get("district", ""),
                "pincode": request.form.get("pincode", ""),
                "tenth_roll_number": request.form.get("tenth_roll_number", ""),
                "tenth_passing_year": request.form.get("tenth_passing_year", ""),
                "tenth_marks": request.form.get("tenth_marks", ""),
                "tenth_percentage": request.form.get("tenth_percentage", ""),
                "twelfth_roll_number": request.form.get("twelfth_roll_number", ""),
                "twelfth_passing_year": request.form.get("twelfth_passing_year", ""),
                "twelfth_marks": request.form.get("twelfth_marks", ""),
                "twelfth_percentage": request.form.get("twelfth_percentage", ""),
                "graduation_degree": request.form.get("graduation_degree", ""),
                "graduation_roll_number": request.form.get("graduation_roll_number", ""),
                "graduation_passing_year": request.form.get("graduation_passing_year", ""),
                "graduation_marks": request.form.get("graduation_marks", ""),
                "graduation_percentage": request.form.get("graduation_percentage", ""),

                "post_graduation_degree": request.form.get("post_graduation_degree", ""),
                "post_graduation_roll_number": request.form.get("post_graduation_roll_number", ""),
                "post_graduation_passing_year": request.form.get("post_graduation_passing_year", ""),
                "post_graduation_marks": request.form.get("post_graduation_marks", ""),
                "post_graduation_percentage": request.form.get("post_graduation_percentage", ""),
                "diploma_name": request.form.get("diploma_name", ""),
                "diploma_roll_number": request.form.get("diploma_roll_number", ""),
                "diploma_passing_year": request.form.get("diploma_passing_year", ""),
                "diploma_marks": request.form.get("diploma_marks", ""),
                "diploma_percentage": request.form.get("diploma_percentage", ""),
                "other_qualification": request.form.get("other_qualification", ""),
            }, slot)
            from app.verified_profile import save_verified_profile
            from app.profile_document_verification import reverify_profile_documents
            save_verified_profile(get_profile(slot), slot, verified=True)
            reverify_profile_documents(slot)
            return redirect(url_for("profile_page", saved=1) + "#profile-verification")

        profile = get_profile(slot)
        from app.profile_document_verification import latest_report
        return render_template_string(
            PROFILE_PAGE,
            profile=profile,
            saved=request.args.get("saved") == "1",
            csrf_token=issue_csrf_token(),
            complete=_filled_percent(profile),
            registrations_url=url_for("profile_registrations"),
            documents_url=url_for("document_vault_page") if "document_vault_page" in app.view_functions else "/documents",
            verify_url=url_for("profile_reverify"),
            verification=latest_report(slot),
        )

    @app.route("/profile/verify", methods=["POST"])
    def profile_reverify():
        try:
            slot = selected_slot()
        except SlotAccessError as error:
            return render_template_string(
                "<p>{{ message }}</p><p><a href='/account'>Account</a></p>",
                message=str(error),
            ), 403
        from app.profile_document_verification import reverify_profile_documents
        reverify_profile_documents(slot)
        return redirect(url_for("profile_page") + "#profile-verification")

    @app.route("/api/profile/verification", methods=["GET"])
    def profile_verification_api():
        try:
            slot = selected_slot()
        except SlotAccessError as error:
            return jsonify({"success": False, "error": str(error)}), 403
        from app.profile_document_verification import latest_report
        report = latest_report(slot)
        return jsonify({"success": True, "profile_id": slot, "verification": report})

    @app.route("/profile/registrations", methods=["GET", "POST"])
    def profile_registrations():
        try:
            slot = selected_slot()
        except SlotAccessError as error:
            return render_template_string(
                "<p>{{ message }}</p><p><a href='/account'>Account</a></p>",
                message=str(error),
            ), 403
        language = _registration_language()
        notice = ""
        if request.method == "POST":
            notice = _registration_action(slot, language)
            return redirect(url_for(
                "profile_registrations",
                lang=language,
                notice=notice,
            ))
        return render_template_string(
            REGISTRATIONS_PAGE,
            lang=language,
            cards=_registration_cards(slot),
            notice=str(request.args.get("notice") or "") if request.args.get("notice") in {
                "saved", "deleted", "consent", "confirm", "blocked", "error",
            } else "",
            csrf_token=issue_csrf_token(),
            profile_slot=slot,
            profile_url=url_for("profile_page"),
            action_url=url_for("profile_registrations"),
            switch_hi=url_for("profile_registrations", lang="hi"),
            switch_en=url_for("profile_registrations", lang="en"),
        )

    @app.route("/api/profile/<profile_id>", methods=["GET"])
    def get_profile_api(profile_id):
        try:
            selected = profile_id_from_path(profile_id)
            denied = guard_response(selected)
            if denied is not None:
                return denied
            saved_profile = get_profile(selected)
            return jsonify({
                "success": True,
                "profile": saved_profile
            })
        except ValueError as error:
            return jsonify({
                "success": False,
                "error": str(error)
            }), 400
        except Exception:
            return jsonify({
                "success": False,
                "error": "Request could not be completed"
            }), 500

    @app.route("/api/profile/<profile_id>", methods=["POST"])
    def save_profile_api(profile_id):
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({
                "success": False,
                "error": "Invalid or missing JSON data"
            }), 400

        try:
            parsed_profile_id = profile_id_from_path(profile_id)
            denied = guard_response(parsed_profile_id)
            if denied is not None:
                return denied
            save_profile(data, parsed_profile_id)
            return jsonify({
                "success": True,
                "message": "Profile saved successfully",
                "profile": get_profile(parsed_profile_id)
            })
        except ValueError as error:
            return jsonify({
                "success": False,
                "error": str(error)
            }), 400
        except Exception as error:
            from app.document_encryption import DocumentStorageError

            if isinstance(error, DocumentStorageError):
                return jsonify({
                    "success": False,
                    "error": str(error),
                }), 503
            return jsonify({
                "success": False,
                "error": "Request could not be completed"
            }), 500
