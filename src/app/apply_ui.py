"""Job detail, board account (when the job needs it), profile check, fee, start."""

import hashlib
import hmac
import os
import tempfile
from urllib.parse import urlparse

from flask import Response, current_app, jsonify, redirect, render_template_string, request, session, url_for

from app.board_registration import (
    BoardRegistrationError,
    board_config,
    list_records,
    requirement_for_vacancy,
    save_record,
)
from app.document_encryption import DocumentStorageError, read_bytes
from app.document_fit import fit_bounded_copy
from app.document_vault import get_db
from app.media_rules import RRB_SIGNATURE, photo_guidance
from app.fill_fee import (
    FEE_RUPEES,
    FillFeeError,
    checkout_public,
    confirm_razorpay_payment,
    create_fee,
    create_test_order,
    fee_settings,
    record_checkout_event,
    get_application,
    has_paid_fee,
    latest_started_application,
    latest_fee,
    payment_lookup,
    upi_link,
    upi_request,
)
from app.ownership import SlotAccessError, current_user_id, owned_slot_for_session
from app.profile import get_profile
from app.request_guard import issue_csrf_token
from app.runtime_config import pan_application_url
from app.vacancy import get_vacancy


def _store_checkout_error(message):
    text = str(message or "").strip()
    if text:
        session["formbharat_checkout_error"] = text[:240]


def _take_checkout_error():
    return str(session.pop("formbharat_checkout_error", "") or "")


_CHECK_FIELDS = (
    ("name", "Personal Details"),
    ("dob", "Date of birth"),
    ("mobile", "Mobile"),
    ("email", "Email"),
    ("father_name", "Father name"),
    ("address", "Address"),
    ("tenth_roll_number", "10th roll"),
)

JOB_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Job</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>{{ vacancy.title }}</h1>
{% if closed_on %}
<p>ऑनलाइन फॉर्म बंद हो चुका है। आखिरी तारीख {{ closed_on }} थी।</p>
<p>जो फाइल खुलती है वह नोटिस है, फॉर्म नहीं। ऑटो-फिल उसे नहीं भरता।</p>
{% else %}
<p>क्या आप इस फॉर्म को ऑटो-फिल से भरना चाहते हैं?</p>
{% endif %}
</section>
{% if not closed_on %}
<section class="card">
<p>सरकारी साइट अभी नहीं खुलेगी। पहले जाँच होगी, फिर ₹{{ fee }}, फिर फॉर्म। OTP, कैप्चा और Submit आप करेंगे।</p>
<a class="fb-go" id="fb-yes" href="{{ yes_url }}">हाँ, ऑटो-फिल से भरो</a>
</section>
{% if self_url %}
<section class="card">
<p>नहीं पर सिर्फ सरकारी साइट खुलेगी। ऐप उस पर कुछ नहीं लिखेगा।</p>
<a class="fb-go fb-ghost" href="{{ self_url }}" target="_blank" rel="noopener noreferrer">नहीं, मैं खुद भरूँगा</a>
</section>
{% endif %}
{% endif %}
{% if notice_url %}
<section class="card">
<a class="fb-go fb-ghost" href="{{ notice_url }}" target="_blank" rel="noopener noreferrer">नोटिस पढ़ो</a>
</section>
{% endif %}
</div>
</body>
</html>
"""

METHOD_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Fill Method</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>फॉर्म भरने की विधि</h1>
<p class="fb-note">AI सहायता प्रोफाइल की सेव फ़ील्ड दिखाती है। मैन्युअल में आधिकारिक साइट आप खुद भरते हो।</p>
</section>
<a class="fb-go" href="{{ pay_url }}">FormBharat से सहायता (AI)</a>
{% if official_link %}
<a class="fb-go fb-ghost" href="{{ official_link }}" target="_blank" rel="noopener noreferrer">मैं स्वयं भरूँगा</a>
{% endif %}
<p class="fb-note">OTP, CAPTCHA, and final Submit stay with you.</p>
</div>
</body>
</html>
"""

CHECK_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Profile Check</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>आवेदन जारी रखें</h1>
<p class="fb-note">प्रोफाइल जाँच। Jo save hai wahi dikhega. Missing field ko hum pura nahi mante.</p>
</section>
<section class="card">
{% for item in checks %}
<div class="fb-line"><span>{{ item.label }}</span>{% if item.ok %}<b class="ok">उपलब्ध</b>{% else %}<b>missing</b>{% endif %}</div>
{% endfor %}
</section>
<a class="fb-go" href="{{ pay_url }}">आगे बढ़ें · ₹{{ fee }}</a>
<p class="fb-note">ऊपर जो missing है वही कमी है। सब उपलब्ध हो तो आगे ₹{{ fee }} है, फिर फॉर्म भरना।</p>
</div>
</body>
</html>
"""

_RAZORPAY_TEST_CHECKOUT_BLOCK = """
{% if checkout.mode == 'test' %}
<form method="POST" action="{{ checkout_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<button class="fb-go" id="formbharat-create-order" type="submit">₹{{ fee }} टेस्ट चेकआउट खोलें</button>
</form>
{% if checkout.ready %}
<p id="formbharat-order" data-order="{{ checkout.order_id }}" data-amount="{{ checkout.amount }}" data-currency="{{ checkout.currency }}" data-application="{{ checkout.application_id }}">Order {{ checkout.order_id }}</p>
{% if checkout.local %}
<form method="POST" action="{{ local_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="event" value="success">
<button class="fb-go" id="formbharat-local-success" type="submit">टेस्ट भुगतान सफल मानें</button>
</form>
<form method="POST" action="{{ local_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="event" value="cancel">
<button class="fb-go" id="formbharat-local-cancel" type="submit">रद्द करें Cancel</button>
</form>
<form method="POST" action="{{ local_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="event" value="fail">
<button class="fb-go" id="formbharat-local-fail" type="submit">असफल Failed</button>
</form>
{% else %}
<button class="fb-go" id="formbharat-razorpay-checkout" type="button">Razorpay Test Checkout</button>
<script src="https://checkout.razorpay.com/v1/checkout.js"></script>
<script>
document.getElementById("formbharat-razorpay-checkout").onclick = function () {
  var options = {
    key: {{ checkout.key_id|tojson }},
    amount: {{ checkout.amount }},
    currency: {{ checkout.currency|tojson }},
    order_id: {{ checkout.order_id|tojson }},
    name: "FormBharat",
    description: "Fill service fee",
    handler: function (response) {
      fetch({{ verify_url|tojson }}, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-FormBharat-Token": {{ csrf_token|tojson }}},
        body: JSON.stringify({
          razorpay_order_id: response.razorpay_order_id,
          razorpay_payment_id: response.razorpay_payment_id,
          razorpay_signature: response.razorpay_signature
        })
      }).then(function () { window.location.reload(); });
    },
    modal: { ondismiss: function () {
      fetch({{ event_url|tojson }}, {method: "POST", headers: {"Content-Type": "application/x-www-form-urlencoded"}, body: "csrf_token=" + encodeURIComponent({{ csrf_token|tojson }}) + "&event=cancel"});
    }}
  };
  new Razorpay(options).open();
};
</script>
{% endif %}
{% endif %}
{% elif checkout.mode == 'refused' %}
<p class="fb-alert">Live Razorpay is refused. Test mode only.</p>
{% else %}
<p class="fb-note">Razorpay test checkout is not configured.</p>
{% endif %}
"""

PAY_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Payment</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>भुगतान करें Make Payment</h1>
<p class="fb-kicker">Form Filling Service Fee</p>
<p class="fb-rupee">₹{{ fee }}</p>
<p class="fb-note">per application</p>
</section>
<section class="card">
<p class="fb-note">Ye ₹{{ fee }} FormBharat ki filling service hai. Sarkari form ki alag fee official site par aap doge.</p>
<p class="fb-note">OTP, CAPTCHA, and final Submit stay with you.</p>
{% if error %}<p class="fb-alert" id="formbharat-checkout-error">{{ error }}</p>{% endif %}
{% if paid %}
<p class="ok" id="formbharat-pay-state">{{ pay_hi }} {{ pay_en }}</p>
<p class="ok">₹{{ fee }} mil gaya. Ab start-fill khul sakta hai.</p>
<a class="fb-go" href="{{ start_url }}">आगे बढ़ें</a>
{% else %}
<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<label class="fb-choice"><input type="radio" name="method" value="upi" checked> Wallet / UPI / PhonePe</label>
<label class="fb-choice"><input type="radio" name="method" value="card"> Debit/Credit Card</label>
<label class="fb-choice"><input type="radio" name="method" value="netbanking"> Net Banking</label>
<button class="fb-go" id="formbharat-choose-method" type="submit">₹{{ fee }} का भुगतान करें Pay ₹{{ fee }}</button>
</form>
{% if upi %}
<p class="fb-note">UPI ऐप में ₹{{ fee }} खुलेगा। PhonePe यह नहीं बताता कि पैसे आ गए, इसलिए paid खुद नहीं लिखा जाएगा।</p>
<p><a class="fb-go" href="{{ upi }}">UPI से ₹{{ fee }} भेजें</a></p>
{% endif %}
{% if not collectable %}
<p class="fb-note">UPI आईडी या Razorpay चाबी नहीं है। unpaid को paid नहीं लिखा जाएगा।</p>
{% endif %}
<p class="fb-note" id="formbharat-pay-state">{{ pay_hi }} {{ pay_en }}</p>
""" + _RAZORPAY_TEST_CHECKOUT_BLOCK + """
<p class="fb-note">Status: {{ status }}। पुराना शुरू पन्ना तभी खुलता है जब Razorpay paid लिखे। सरकारी साइट पर लिखना नीचे वाले बटन से अभी शुरू होता है।</p>
{% endif %}
<form method="POST" action="{{ fill_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="application_id" value="{{ application_id }}">
<button class="fb-go" id="formbharat-start-fill" type="submit">सरकारी साइट पर भरो</button>
</form>
<p class="fb-note">Edge खुलेगा। सेव प्रोफाइल और दस्तावेज़ वहाँ लिखे जाएँगे। लाइव फोटो, ओटीपी, कैप्चा, पासवर्ड और Submit आप करेंगे। Submit नहीं होगा।</p>
</section>
</div>
</body>
</html>
"""

OTHER_FILL_PAY_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Payment</title>
</head>
<body>
<div class="container">
<h1>{{ title }}</h1>
<p>जो इस काम में चाहिए वह सेव है। ₹{{ fee }} FormBharat का शुल्क है।</p>
{% if learner_choice %}
<p>राज्य: {{ learner_choice.state }}। जिला: {{ learner_choice.district }}।</p>
<p>गाड़ी: {{ learner_choice.vehicle_label }}। जाँच: {{ learner_choice.auth_label }}।</p>
<p>राज्य, जिला, गाड़ी और जाँच ऐप सरकारी पन्ने पर चुनेगा। OTP, कैप्चा और आखिरी Submit आप करेंगे।</p>
{% endif %}
{% if error %}<p class="fb-alert" id="formbharat-checkout-error">{{ error }}</p>{% endif %}
{% if paid %}
<p class="ok" id="formbharat-pay-state">{{ pay_hi }} {{ pay_en }}</p>
<p class="ok">₹{{ fee }} mil gaya. Ab form bharna shuru ho sakta hai.</p>
{% else %}
<p class="fb-note">Ye ₹{{ fee }} FormBharat ki filling service hai. Sarkari form ki alag fee official site par aap doge.</p>
<p class="fb-note">OTP, CAPTCHA, and final Submit stay with you.</p>
{% if upi %}
<p class="fb-note">UPI ऐप में ₹{{ fee }} खुलेगा। PhonePe यह नहीं बताता कि पैसे आ गए, इसलिए paid खुद नहीं लिखा जाएगा।</p>
<p><a class="fb-go" href="{{ upi }}">UPI से ₹{{ fee }} भेजें</a></p>
{% endif %}
{% if not collectable %}
<p class="fb-note">UPI आईडी या Razorpay चाबी नहीं है। unpaid को paid नहीं लिखा जाएगा।</p>
{% endif %}
<p class="fb-note" id="formbharat-pay-state">{{ pay_hi }} {{ pay_en }}</p>
""" + _RAZORPAY_TEST_CHECKOUT_BLOCK + """
<p class="fb-note">Status: {{ status }}। फॉर्म भरो तभी चलेगा जब Razorpay paid लिखे।</p>
{% endif %}
<form method="POST" action="{{ fill_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="service" value="{{ service }}">
<input type="hidden" name="application_id" value="{{ application_id }}">
<button class="fb-go" id="formbharat-start-fill" type="submit">फॉर्म भरो</button>
</form>
{% if application_status == 'started' %}
<p class="fb-note">यह application पहले शुरू हो चुका है। नया शुल्क नहीं कटेगा और नया application नहीं बनेगा।</p>
<form method="POST" action="{{ fill_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="service" value="{{ service }}">
<input type="hidden" name="application_id" value="{{ again_application_id }}">
<input type="hidden" name="again" value="yes">
<button class="fb-go" id="formbharat-again-fill" type="submit">फिर से भरो</button>
</form>
{% endif %}
<p>Edge में यह पन्ना खुलेगा: {{ form_url }}</p>
<p>{{ pay_note }}</p>
</div>
</body>
</html>
"""

VERIFICATION_BLOCK_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Profile Verification</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>PROFILE VERIFICATION / प्रोफ़ाइल जाँच</h1>
<p><strong>{{ report.overall_en }}</strong></p>
<p>{{ report.overall_hi }}</p>
<p>Assisted Form Filling is paused. FormBharat will not choose a Profile or document value.</p>
<p>सहायता से फॉर्म भरना रुका है। FormBharat स्वयं कोई मान नहीं चुनेगा।</p>
</section>
<section class="card">
{% for item in report.critical %}
<p><strong>{{ item.field_en }} / {{ item.field_hi }}</strong></p>
<p>Profile {{ item.field_en }}: {{ item.profile_value or '—' }}</p>
<p>Document: {{ item.document_label or item.document_type }} ({{ item.document_name }})</p>
<p>Document {{ item.field_en }}: {{ item.document_value or '—' }}</p>
<p>{{ item.reason_en }}</p>
<p>{{ item.reason_hi }}</p>
{% endfor %}
<p><a class="fb-go" href="{{ profile_url }}">Open Profile verification / प्रोफ़ाइल जाँच खोलें</a></p>
<p class="fb-note">You can still view and edit your Profile and Documents.</p>
</section>
</div>
</body>
</html>
"""

FILL_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Fill</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>सरकारी साइट पर लिखा</h1>
<p>{{ filled_count }} खाने भरे। {{ skipped_count }} छोड़े।</p>
<p>Submit नहीं हुआ।</p>
</section>
<section class="card">
{% if not verified %}
<p>सेव प्रोफाइल तैयार नहीं थी, इसलिए खाने खाली रहे। प्रोफाइल सेव करके फिर भरो।</p>
{% endif %}
{% for name in fields %}
<p>{{ name }}</p>
{% endfor %}
{% if attached %}
<p>दस्तावेज़ लगाए: {{ attached }}</p>
{% endif %}
{% if needs_user %}
<p>लाइव फोटो या फाइल चुनना आपके पास रहा: {{ needs_user }}</p>
{% endif %}
<p class="fb-note">लाइव फोटो, ओटीपी, कैप्चा, पासवर्ड और Submit आप करेंगे। paid नहीं लिखा गया।</p>
{% if page_url %}
<p class="fb-note">{{ page_url }}</p>
{% endif %}
{% if challenge_hold %}
<p class="fb-note" id="formbharat-resume-hint"><strong>अभी Edge पर रुकें।</strong> कैप्चा भरें, Generate OTP एक बार दबाएँ, OTP आने पर OTP भरकर Submit OTP दबाएँ। यह पन्ना खुद बदलने दें। <strong>जारी रखो अभी न दबाएँ</strong> — OTP/CAPTCHA पूरा होने से पहले दबाने पर फॉर्म शुरू से खुल जाता है।</p>
{% else %}
<p class="fb-note" id="formbharat-resume-hint"><strong>जरूरी:</strong> सिर्फ Edge की पीली पट्टी का Resume काफी नहीं — Agent यहीं से चलता है। OTP/CAPTCHA हटने के बाद नीचे <strong>जारी रखो</strong> एक बार दबाएँ। RTO/Qualification/गाड़ी आप Edge पर चुनेंगे।</p>
{% endif %}
{% if paused and resume_message %}
<p class="fb-note" id="formbharat-resume-status" style="color:#8a2b00">{{ resume_message }}</p>
{% elif resumed %}
<p class="fb-note" id="formbharat-resume-status">जारी रखा गया — उसी खुली विंडो पर।</p>
{% endif %}
<form method="POST" action="{{ again_url }}" id="formbharat-resume-form">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="resume" value="yes">
{% if application_id %}<input type="hidden" name="application_id" value="{{ application_id }}">{% endif %}
{% if service %}<input type="hidden" name="service" value="{{ service }}">{% endif %}
<button class="fb-go" type="submit" style="font-size:1.15rem;padding:14px 18px">जारी रखो (Resume) — यहीं दबाएँ</button>
</form>
<form method="POST" action="{{ again_url }}">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="again" value="yes">
{% if application_id %}<input type="hidden" name="application_id" value="{{ application_id }}">{% endif %}
{% if service %}<input type="hidden" name="service" value="{{ service }}">{% endif %}
<button class="fb-go" type="submit">खुले पन्ने पर फिर भरो</button>
</form>
<p class="fb-note">Edge खुला रखें। “फिर भरो” तभी जब Edge बंद हो गया हो। Submit नहीं होगा।</p>
</section>
</div>
{% if paused and not challenge_hold %}
<script>
(function () {
  var form = document.getElementById("formbharat-resume-form");
  if (!form) return;
  var slot = (form.querySelector("[name=application_id]") || {}).value || "fill";
  var key = "fb-auto-resume-once-" + slot;
  try {
    if (sessionStorage.getItem(key)) return;
    sessionStorage.setItem(key, "1");
  } catch (e) {}
  setTimeout(function () {
    try { form.submit(); } catch (err) {}
  }, 1800);
})();
</script>
{% endif %}
</body>
</html>
"""

START_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Start Fill</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>फॉर्म भरना शुरू</h1>
<p class="fb-note">भुगतान रिकॉर्ड हो गया है। आगे प्रोफाइल की सेव फ़ील्ड दिखेंगी। Sarkari website par OTP, CAPTCHA, and final Submit stay with you.</p>
</section>
{% if official_link %}
<a class="fb-go" href="{{ official_link }}" target="_blank" rel="noopener noreferrer">Open the official page</a>
{% endif %}
<a class="fb-go" href="{{ personal_url }}">आगे बढ़ें · व्यक्तिगत विवरण</a>
<p class="fb-note">Photo aur signature official page par aap select karoge.</p>
</div>
</body>
</html>
"""

ACCOUNT_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Board Account</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<p class="fb-kicker">{{ vacancy.title }}</p>
<h1>{{ board.account_name_hi }}</h1>
<p class="fb-note">{{ board.account_name_en }} · {{ board.board_name_hi }}</p>
<p class="fb-note">Yeh kadam isi bharti ke liye hai. Alag se board choose nahi karna.</p>
</section>
{% if error %}<p class="fb-alert">{{ error }}</p>{% endif %}
{% if saved %}
<section class="card">
<p class="ok">Is profile par {{ board.account_name_en }} save hai.</p>
{% if saved.registration_number %}<p>Number: {{ saved.registration_number }}</p>{% endif %}
<p class="fb-note">Saved number is user-confirmed, not independently verified.</p>
<a class="fb-go" href="{{ check_url }}">आगे बढ़ें · प्रोफाइल जाँच</a>
</section>
{% endif %}
{% if step == "need" %}
<section class="card">
<h2>पंजीकरण की आवश्यकता</h2>
<p>इस भर्ती के लिए {{ board.account_name_hi }} आवश्यक है।</p>
<p class="fb-note">This job requires {{ board.account_name_en }}.</p>
<p class="fb-note">Official site: {{ board.portal_home }}</p>
<p class="fb-note">{{ board.edit_warning_hi }}</p>
<a class="fb-go" href="{{ ask_url }}">आगे बढ़ें</a>
</section>
{% elif step == "ask" %}
<section class="card">
<h2>{{ board.account_name_hi }}</h2>
<p>क्या आपके पास {{ board.account_name_hi }} है?</p>
<p>सेव नंबर हो तो ऐप वही भरेगा। आपके पास हो और सेव न हो तो आप नंबर लिखोगे। बिल्कुल न हो तो प्रोफाइल और दस्तावेज़ से नया बनेगा, फिर फॉर्म।</p>
{% if saved %}
<p class="ok">ऐप में सेव नंबर है। आगे वही भरेगा।</p>
<a class="fb-go" href="{{ check_url }}">आगे बढ़ें · प्रोफाइल जाँच</a>
{% else %}
<a class="fb-go" href="{{ existing_url }}">हाँ, मेरे पास है</a>
<a class="fb-go fb-ghost" href="{{ new_url }}">नहीं, प्रोफाइल से नया बनाओ</a>
{% endif %}
<a class="fb-go fb-ghost" href="{{ board.portal_url }}" target="_blank" rel="noopener noreferrer">अकाउंट वाली साइट खोलें</a>
{% if board.board == "rrb" %}
<p>यह SSC One Time Registration नहीं है। साइट rrbapply.gov.in है।</p>
{% endif %}
</section>
{% elif step == "portal" %}
<section class="card">
<h2>आधिकारिक पोर्टल खोलें</h2>
<p>वेबसाइट खोलें। लॉगिन और पासवर्ड आप खुद रखोगे। FormBharat पासवर्ड सेव नहीं करता।</p>
<a class="fb-go" href="{{ board.portal_url }}" target="_blank" rel="noopener noreferrer">वेबसाइट खोलें</a>
<p class="fb-note">{{ board.portal_home }}</p>
<a class="fb-go" href="{{ existing_url }}">आगे बढ़ें · नंबर लिखें</a>
</section>
{% elif step == "existing" %}
<section class="card">
<h2>अकाउंट विवरण दर्ज करें</h2>
<p class="fb-note">नंबर लिखना वैकल्पिक है। बिना सेव भी आवेदन जारी रह सकता है।</p>
<p class="fb-note">Official page par jo number dikha, wahi yahan likho. Password, OTP, CAPTCHA yahan nahi.</p>
<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="account_path" value="existing">
<label for="registration_number">{{ board.account_name_en }} number</label>
<input id="registration_number" name="registration_number" autocomplete="off">
<label class="fb-check"><input type="checkbox" name="consent" value="yes"> Number is profile par save karo. Saved number is user-confirmed, not independently verified. Password, OTP, CAPTCHA, Aadhaar save nahi honge.</label>
<button class="fb-go" type="submit">सेव करें और आगे बढ़ें</button>
</form>
<a class="fb-go" href="{{ check_url }}">बिना नंबर सेव आगे बढ़ें</a>
</section>
{% elif step == "new" %}
<section class="card">
<h2>तैयारी जाँच</h2>
<p>Photograph — {% if photo_ready %}सेव है{% else %}missing{% endif %}</p>
<p>हस्ताक्षर — {% if sign_ready %}सेव है{% else %}missing{% endif %}</p>
<p>FormBharat in saved fields ko {{ board.account_name_hi }} ke liye taiyar karta hai. Khali field yahin se bhar nahi mante.</p>
{% for row in profile_rows %}
<div class="fb-line"><span>{{ row.label }}</span>{% if row.ok %}<b class="ok">{{ row.value }}</b>{% else %}<b>profile me missing</b>{% endif %}</div>
{% endfor %}
<p class="fb-note">आगे OTP और CAPTCHA आप डालोगे।</p>
<a class="fb-go" href="/profile">प्रोफाइल में जो missing है, वहाँ भरो</a>
<a class="fb-go" href="{{ profile_url }}">आगे बढ़ें · प्रोफाइल जानकारी</a>
</section>
{% elif step == "profile" %}
<section class="card">
<h2>प्रोफाइल डेटा की समीक्षा</h2>
<p>Aapki profile se yeh jaankari {{ board.account_name_hi }} ke liye taiyar hai.</p>
{% for row in profile_rows %}
<div class="fb-line"><span>{{ row.label }}</span>{% if row.ok %}<b class="ok">{{ row.value }}</b>{% else %}<b>missing</b>{% endif %}</div>
{% endfor %}
<a class="fb-go" href="{{ progress_url }}">आगे बढ़ें · Auto-Fill स्थिति</a>
</section>
{% elif step == "progress" %}
<section class="card">
<h2>आधिकारिक पोर्टल और सहायता</h2>
<p>{{ ready_count }} / {{ profile_rows|length }} profile fields saved hain. Missing ko bhara hua nahi maante.</p>
{% for row in profile_rows %}
<div class="fb-line"><span>{{ row.label }}</span>{% if row.ok %}<b class="ok">तैयार</b>{% else %}<b>missing</b>{% endif %}</div>
{% endfor %}
<p class="fb-note">OTP aur CAPTCHA is list me nahi hain. Woh aap daloge.</p>
<a class="fb-go" href="{{ handoff_url }}">आगे बढ़ें — OTP और CAPTCHA आप डालोगे</a>
</section>
{% elif step == "handoff" %}
<section class="card">
<h2>OTP और CAPTCHA आपके पास</h2>
<p>Official page par aap hi OTP daloge. Aap hi CAPTCHA daloge. FormBharat OTP nahi bhejta, CAPTCHA solve nahi karta, aur password ya Aadhaar save nahi karta.</p>
<p class="fb-note">Final Submit bhi official page par aap karoge. App yeh nahi kahega ki {{ board.account_name_en }} ban chuka hai jab tak aap number khud na likho.</p>
<ol>
{% for item in board.steps_hi %}
<li>{{ item }}</li>
{% endfor %}
</ol>
{% for item in board.portal_only %}
<p class="fb-note">{{ item.label_hi }}</p>
{% endfor %}
<a class="fb-go" href="{{ board.portal_url }}" target="_blank" rel="noopener noreferrer">आधिकारिक साइट खोलें</a>
<p class="fb-note">{{ board.portal_home }}</p>
<a class="fb-go" href="{{ outcome_url }}">नंबर मिल गया — सेव की अनुमति</a>
</section>
{% elif step == "outcome" %}
<section class="card">
<h2>परिणाम</h2>
<p>क्या आधिकारिक पेज पर {{ board.account_name_hi }} बन गया?</p>
<p class="fb-note">हाँ तभी नंबर सेव होगा। नहीं चुनने पर कुछ सेव नहीं होता।</p>
<a class="fb-go" href="{{ save_url }}">हाँ, नंबर सेव करूँ</a>
<a class="fb-go" href="{{ portal_url }}">नहीं, पोर्टल फिर खोलें</a>
</section>
{% elif step == "save" %}
<section class="card">
<h2>क्या नंबर सेव करें?</h2>
<p>{{ board.account_name_hi }} banane ke baad FormBharat save karne ki anumati mangta hai. Na kahe to kuchh save nahi hoga.</p>
<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<input type="hidden" name="account_path" value="new">
<label for="registration_number">{{ board.account_name_en }} number</label>
<input id="registration_number" name="registration_number" autocomplete="off">
<label class="fb-check"><input type="checkbox" name="consent" value="yes"> Haan, is profile par number save karo. Saved number is user-confirmed, not independently verified.</label>
<button class="fb-go" type="submit">हाँ, सेव करें</button>
</form>
<a class="fb-go" href="{{ check_url }}">नहीं, सेव मत करो</a>
</section>
{% elif step == "saved" %}
<section class="card">
<h2>सेव किए गए खाते</h2>
{% if saved_records %}
{% for item in saved_records %}
<p><strong>{{ item.board }}</strong> — {% if item.registration_number %}{{ item.registration_number }}{% else %}number hidden{% endif %}</p>
<p class="fb-note">user-confirmed, not independently verified.</p>
{% endfor %}
{% else %}
<p>Is profile par abhi koi number save nahi hai.</p>
{% endif %}
<a class="fb-go" href="{{ check_url }}">आगे बढ़ें · प्रोफाइल जाँच</a>
</section>
{% endif %}
<p class="fb-note">Edge me jo khana bhar sakta hai, app likhega. OTP, CAPTCHA, password, live photo aur Submit aap karenge. Official home: {{ board.portal_home }}</p>
{% if board.board == "rrb" %}
<p class="fb-note">This is not an SSC One Time Registration. Use rrbapply.gov.in.</p>
{% endif %}
</div>
</body>
</html>
"""

WALK_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat {{ title }}</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<h1>{{ title }}</h1>
<p class="fb-note">Yeh aapki saved profile hai. Sarkari site par yahi fields aapke saamne aati hain. Khali field ko bhara hua nahi maante.</p>
</section>
<section class="card">
{% for line in lines %}
<div class="fb-line"><span>{{ line }}</span></div>
{% endfor %}
</section>
<a class="fb-go" href="{{ prev_url }}">पिछला</a>
{% if extra_url %}
<a class="fb-go" href="{{ extra_url }}">{{ extra_label }}</a>
{% endif %}
<a class="fb-go" href="{{ next_url }}">{{ next_label }}</a>
</div>
</body>
</html>
"""

DONE_PAGE = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FormBharat Application</title>
</head>
<body>
<div class="container">
<section class="card fb-hero">
<p class="fb-rupee">✓</p>
<h1>आवेदन</h1>
<p>{{ message }}</p>
</section>
<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<button class="fb-go" type="submit">मेरे आवेदन में सेव करें</button>
</form>
{% if official_link %}
<a class="fb-go" href="{{ official_link }}" target="_blank" rel="noopener noreferrer">आधिकारिक साइट खोलें</a>
{% endif %}
<a class="fb-go" href="/applications">मेरे आवेदन</a>
</div>
</body>
</html>
"""


def _require_login():
    if current_user_id() is None:
        return redirect(url_for("account_page"))
    return None


def _slot():
    try:
        return owned_slot_for_session()
    except SlotAccessError:
        return None


def _verification_block(slot):
    from app.profile_document_verification import filling_gate

    report = filling_gate(slot)
    if not report:
        return None
    return render_template_string(
        VERIFICATION_BLOCK_PAGE,
        report=report,
        profile_url=url_for("profile_page") + "#profile-verification",
    ), 409


def _board_for_vacancy(vacancy):
    requirement = requirement_for_vacancy(vacancy)
    if requirement.get("state") != "required":
        return None
    return board_config(requirement["board"])


def _http_url(value):
    text = str(value or "").strip()
    if text.startswith("https://") or text.startswith("http://"):
        return text
    return ""


def _closed_on(vacancy):
    """Return a past last date as dd/mm/yyyy. An open or undated form stays blank."""
    from datetime import date

    end = str((vacancy or {}).get("application_end") or "").strip()[:10]
    parts = end.split("-")
    if len(parts) != 3 or any(not part.isdigit() for part in parts):
        return ""
    year, month, day = (int(part) for part in parts)
    try:
        ended = date(year, month, day)
    except ValueError:
        return ""
    if ended >= date.today():
        return ""
    return f"{day:02d}/{month:02d}/{year}"


def _notice_url(vacancy):
    link = _http_url((vacancy or {}).get("official_link"))
    if link and ".pdf" in urlparse(link).path.lower():
        return link
    return ""


def _form_page_url(vacancy):
    """Use the form page. A notice PDF is not a form, so the board portal is used."""
    link = _http_url((vacancy or {}).get("official_link"))
    if link and ".pdf" not in urlparse(link).path.lower():
        return link
    board = _board_for_vacancy(vacancy)
    if board:
        return _http_url(board.get("portal_url"))
    return ""


def _browser_failure_text(error):
    """Page text for a browser crash. The same detail is in diagnostics/browser_errors.log."""
    detail = " ".join(str(error or "").split())[:300]
    if not detail:
        detail = type(error).__name__
    return (
        f"Edge बंद हो गया। {type(error).__name__}: {detail} "
        "पूरी लाइन repo की diagnostics/browser_errors.log में है।"
    )


def _agent_session_running(slot):
    """True while this profile still has a live browser in this process."""
    try:
        sessions = current_app.extensions.get("local_browser_sessions") or {}
    except RuntimeError:
        return False
    browser = sessions.get(slot)
    if browser is None:
        return False
    alive = getattr(browser, "_browser_alive", None)
    if not callable(alive):
        return True
    try:
        return bool(alive())
    except Exception:
        return True


def _claim_plain_fill(application_id, slot, *, vacancy_id=None, form_key=""):
    """Start once. A started application with no live Edge session reopens.

    A browser that is still open keeps the existing refusal, so two agents
    are not started for the same profile at the same time. Reopen does not
    create a fee or a new application and does not issue a second start token.
    """
    from app.fill_fee import claim_agent_start

    try:
        granted = claim_agent_start(
            application_id,
            slot,
            vacancy_id=vacancy_id,
            form_key=form_key,
        ) or {}
        return granted.get("start_nonce"), False
    except FillFeeError as error:
        if "already started" not in str(error).casefold():
            raise
        if _agent_session_running(slot):
            raise
        claim_agent_start(
            application_id,
            slot,
            vacancy_id=vacancy_id,
            form_key=form_key,
            continue_existing=True,
        )
        return None, True


def _site_fill(
    slot,
    url,
    again=False,
    resume=False,
    learner_choice=None,
    application_id=None,
    vacancy_id=None,
    form_key="",
    start_nonce=None,
    continue_existing=False,
):
    from app.browser import BrowserSession
    from app.fill_fee import claim_agent_start
    from app.rendered_assist import run_local_assist

    reopen = bool(continue_existing or again or resume)
    if resume:
        action = "resume"
    elif again:
        action = "reread"
    else:
        action = "open"
    payload = {
        "profile_id": slot,
        "url": url,
        "action": action,
        "application_id": application_id,
        "vacancy_id": vacancy_id,
        "form_key": form_key,
        "continue_existing": reopen,
    }
    if start_nonce:
        payload["start_nonce"] = start_nonce
    elif not again and not reopen:
        granted = claim_agent_start(
            application_id,
            slot,
            vacancy_id=vacancy_id,
            form_key=form_key,
        )
        payload["start_nonce"] = granted.get("start_nonce")
    if learner_choice:
        payload["learner_choice"] = learner_choice
    try:
        return run_local_assist(
            payload,
            current_app.extensions.setdefault("local_browser_sessions", {}),
            BrowserSession,
        )
    except Exception as error:
        if isinstance(error, SlotAccessError):
            raise
        if isinstance(error, ValueError):
            raise
        if "playwright" in type(error).__module__:
            from app.safety_controller import append_browser_error_log

            append_browser_error_log("assist", url, error)
            print(f"Form page failed: {type(error).__name__}: {error}", flush=True)
            sessions = current_app.extensions.get("local_browser_sessions") or {}
            browser = sessions.pop(slot, None)
            if browser is not None and callable(getattr(browser, "close", None)):
                try:
                    browser.close()
                except Exception:
                    pass
            raise ValueError(_browser_failure_text(error)) from error
        raise


def _challenge_hold(result):
    """True while the person still has to finish OTP, CAPTCHA, or Generate OTP.

    Auto-pressing जारी रखो on that page re-enters the live Edge tab and the
    government form opens again from the start.
    """
    if not isinstance(result, dict):
        return False
    blob = " ".join(
        str(result.get(key) or "")
        for key in ("reason", "message", "pause_reason")
    ).casefold()
    return any(token in blob for token in ("otp", "captcha"))


def _shown_page_url(result, fallback):
    """Prefer the open page over the official start URL.

    The start URL stays stateSelection.do for the whole licence flow, so the
    status page was still showing that address after Edge had moved on.
    """
    live = ""
    if isinstance(result, dict):
        live = str(result.get("live_url") or "")
    if live.startswith("http://") or live.startswith("https://"):
        return live
    return fallback


def _fill_page(result, page_url, again_url, application_id="", service=""):
    review = result.get("review") if isinstance(result, dict) else {}
    proposed = review.get("proposed") if isinstance(review, dict) else []
    names = []
    for item in proposed or []:
        if isinstance(item, dict):
            names.append(str(item.get("profile_key") or item.get("field") or ""))
    attachments = result.get("attachments") if isinstance(result, dict) else []
    attached = 0
    needs_user = 0
    for item in attachments or []:
        if not isinstance(item, dict):
            continue
        if item.get("status") == "attached":
            attached += 1
        elif item.get("status") == "needs_user":
            needs_user += 1
    return render_template_string(
        FILL_PAGE,
        filled_count=int(result.get("filled_count") or 0),
        skipped_count=int(result.get("skipped_count") or 0),
        verified=bool(result.get("verified_profile")),
        fields=[name for name in names if name],
        attached=attached,
        needs_user=needs_user,
        page_url=page_url,
        again_url=again_url,
        application_id=application_id or "",
        service=service or "",
        csrf_token=issue_csrf_token(),
        paused=bool(result.get("paused")),
        resumed=bool(result.get("resumed")),
        resume_message=str(result.get("message") or ""),
        challenge_hold=_challenge_hold(result),
    )


def _next_after_job(vacancy_id, vacancy):
    if _board_for_vacancy(vacancy) is None:
        return url_for("apply_check", vacancy_id=vacancy_id)
    return url_for("apply_account", vacancy_id=vacancy_id, path="ask")


def _saved_board_record(profile_id, board):
    if profile_id is None:
        return None
    try:
        records = list_records(profile_id)
    except BoardRegistrationError:
        return None
    for record in records:
        if record.get("board") == board:
            return record
    return None


def _profile_rows(profile, board):
    rows = []
    for field in board.get("fields") or []:
        value = str(profile.get(field["key"]) or "").strip()
        rows.append({
            "label": field["label_hi"],
            "value": value,
            "ok": bool(value),
        })
    return rows


def _signature_bytes(profile_id):
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT storage_path FROM documents
            WHERE profile_id = ? AND lower(doc_type) IN ('signature', 'sign')
            ORDER BY id DESC LIMIT 1
            """,
            (profile_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None or not row["storage_path"]:
        return None
    try:
        return read_bytes(row["storage_path"])
    except (OSError, DocumentStorageError):
        return b""


def _documents(profile_id):
    types = set()
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT doc_type FROM documents WHERE profile_id = ?",
            (profile_id,),
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        types.add(str(row[0] or "").strip().lower())
    return types


_AADHAAR_DOC = (("aadhaar", "aadhar"), "आधार")
_PHOTO_DOC = (("photo", "photograph"), "फोटो")
_SIGN_DOC = (("sign",), "हस्ताक्षर")


def _service(key, title, fields, docs=(), number=""):
    return {
        "key": key,
        "title": title,
        "fields": fields,
        "docs": docs,
        "number": number,
    }


_PAN_FIELDS = (
    ("name", "नाम"),
    ("father_name", "पिता का नाम"),
    ("dob", "जन्म तिथि"),
    ("gender", "लिंग"),
    ("mobile", "मोबाइल"),
    ("email", "ईमेल"),
    ("address", "पता"),
)
_PERSON = (
    ("name", "नाम"),
    ("dob", "जन्म तिथि"),
    ("gender", "लिंग"),
    ("mobile", "मोबाइल"),
)
_HOME = (("address", "पता"), ("state", "राज्य"), ("district", "ज़िला"))
_LICENCE_FIELDS = (
    ("name", "नाम"),
    ("dob", "जन्म तिथि"),
    ("mobile", "मोबाइल"),
    ("address", "पता"),
    ("state", "राज्य"),
    ("father_name", "पिता का नाम"),
)
_PASSPORT_FIELDS = (
    ("name", "नाम"),
    ("dob", "जन्म तिथि"),
    ("gender", "लिंग"),
    ("mobile", "मोबाइल"),
    ("email", "ईमेल"),
    ("address", "पता"),
    ("father_name", "पिता का नाम"),
    ("mother_name", "माता का नाम"),
)


def _form_flows():
    person_home = _PERSON + _HOME
    return {
        "pan": {
            "title": "PAN कार्ड",
            "url": pan_application_url(),
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया PAN", _PAN_FIELDS, (_AADHAAR_DOC, _PHOTO_DOC, _SIGN_DOC)),
                _service("correction", "PAN में सुधार", _PAN_FIELDS, (_AADHAAR_DOC,), "पुराना PAN नंबर"),
                _service("reprint", "PAN दोबारा", (("name", "नाम"), ("dob", "जन्म तिथि"), ("mobile", "मोबाइल")), (), "PAN नंबर"),
            ),
        },
        "ration": {
            "title": "राशन कार्ड",
            "url": "https://nfsa.gov.in/portal/state_portals",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया राशन कार्ड", person_home, (_AADHAAR_DOC,)),
                _service("member", "सदस्य जोड़ना", (("name", "नाम"), ("dob", "जन्म तिथि")), (_AADHAAR_DOC,), "राशन कार्ड नंबर"),
                _service("correction", "राशन कार्ड में सुधार", (("name", "नाम"), ("address", "पता"), ("state", "राज्य")), (_AADHAAR_DOC,), "राशन कार्ड नंबर"),
            ),
        },
        "voter": {
            "title": "वोटर कार्ड",
            "url": "https://voters.eci.gov.in/",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया वोटर कार्ड", person_home, (_PHOTO_DOC, _AADHAAR_DOC)),
                _service("correction", "वोटर कार्ड में सुधार", (("name", "नाम"), ("dob", "जन्म तिथि"), ("address", "पता")), (), "वोटर नंबर"),
                _service("shift", "वोटर का पता बदलना", _HOME, (), "वोटर नंबर"),
            ),
        },
        "licence": {
            "title": "ड्राइविंग लाइसेंस",
            "url": "https://sarathi.parivahan.gov.in/sarathiservice/stateSelection.do",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और आखिरी Submit आप करेंगे।",
            "services": (
                _service("learner", "लर्नर लाइसेंस", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC)),
                _service("driving", "ड्राइविंग लाइसेंस", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC)),
                _service("renewal", "लाइसेंस रिन्यू", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC), "पुराना लाइसेंस नंबर"),
                _service("duplicate", "डुप्लीकेट लाइसेंस", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC), "पुराना लाइसेंस नंबर"),
                _service("address", "पते में बदलाव", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC), "पुराना लाइसेंस नंबर"),
                _service("idp", "इंटरनेशनल ड्राइविंग परमिट", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC), "पुराना लाइसेंस नंबर"),
                _service("replace", "लाइसेंस बदलना", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC), "पुराना लाइसेंस नंबर"),
                _service("add-class", "गाड़ी की श्रेणी जोड़ना", _LICENCE_FIELDS, (_PHOTO_DOC, _SIGN_DOC), "पुराना लाइसेंस नंबर"),
            ),
        },
        "passport": {
            "title": "पासपोर्ट",
            "url": "https://www.passportindia.gov.in/psp/Apply",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया पासपोर्ट", _PASSPORT_FIELDS, (_PHOTO_DOC,)),
                _service("reissue", "पासपोर्ट दोबारा", _PASSPORT_FIELDS, (_PHOTO_DOC,), "पुराना पासपोर्ट नंबर"),
            ),
        },
        "shram": {
            "title": "श्रम कार्ड",
            "url": "https://www.eshram.gov.in/",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया श्रम कार्ड", person_home, (_AADHAAR_DOC,)),
                _service("update", "श्रम कार्ड में सुधार", (("name", "नाम"), ("mobile", "मोबाइल"), ("address", "पता")), (_AADHAAR_DOC,), "श्रम कार्ड नंबर"),
            ),
        },
        "ayushman": {
            "title": "आयुष्मान कार्ड",
            "url": "https://nha.gov.in/Ayushman-Card",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया आयुष्मान कार्ड", _PERSON + (("address", "पता"), ("state", "राज्य")), (_AADHAAR_DOC,)),
                _service("correction", "आयुष्मान कार्ड में सुधार", (("name", "नाम"), ("dob", "जन्म तिथि"), ("address", "पता")), (_AADHAAR_DOC,)),
            ),
        },
        "kisan": {
            "title": "किसान सम्मान निधि",
            "url": "https://www.pmkisan.gov.in/",
            "pay_note": "नाम वाले खाने भरे जाएँगे। OTP, कैप्चा और Submit आप करेंगे।",
            "services": (
                _service("new", "नया किसान पंजीकरण", person_home, (_AADHAAR_DOC,)),
                _service("update", "किसान जानकारी में सुधार", (("name", "नाम"), ("mobile", "मोबाइल"), ("address", "पता"), ("state", "राज्य")), (_AADHAAR_DOC,)),
            ),
        },
    }


def _flow(form_key):
    return _form_flows().get(form_key)


def _flow_choice(form_key, service_key):
    flow = _flow(form_key)
    if flow is None:
        return None
    for service in flow["services"]:
        if service["key"] == service_key:
            return service
    return None


_LEARNER_STATES = (
    "Andhra Pradesh",
    "Arunachal Pradesh",
    "Assam",
    "Bihar",
    "Chhattisgarh",
    "Goa",
    "Gujarat",
    "Haryana",
    "Himachal Pradesh",
    "Jharkhand",
    "Karnataka",
    "Kerala",
    "Madhya Pradesh",
    "Maharashtra",
    "Manipur",
    "Meghalaya",
    "Mizoram",
    "Nagaland",
    "Odisha",
    "Punjab",
    "Rajasthan",
    "Sikkim",
    "Tamil Nadu",
    "Telangana",
    "Tripura",
    "Uttar Pradesh",
    "Uttarakhand",
    "West Bengal",
    "Andaman and Nicobar",
    "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu",
    "Delhi",
    "Jammu and Kashmir",
    "Ladakh",
    "Lakshadweep",
    "Puducherry",
)
_LEARNER_VEHICLES = (
    ("mcwog", "बिना गियर की बाइक"),
    ("mcwg", "गियर वाली बाइक"),
    ("lmv", "कार"),
)
_LEARNER_AUTH = (
    ("aadhaar", "आधार से जाँच"),
    ("sarathi", "सारथी मोबाइल से जाँच"),
)


def _learner_questions(form_key, service_key):
    return form_key == "licence" and service_key == "learner"


def _learner_label(pairs, key):
    for item_key, label in pairs:
        if item_key == key:
            return label
    return ""


def _saved_learner_choice():
    saved = session.get("learner_choices")
    if not isinstance(saved, dict):
        return {}
    choice = saved.get("learner")
    return dict(choice) if isinstance(choice, dict) else {}


def _save_learner_choice(form):
    state = str(form.get("learner_state") or "").strip()
    district = " ".join(str(form.get("learner_district") or "").split())
    vehicle = str(form.get("learner_vehicle") or "").strip()
    auth = str(form.get("learner_auth") or "").strip()
    if state not in _LEARNER_STATES or not 2 <= len(district) <= 40:
        return False
    if not _learner_label(_LEARNER_VEHICLES, vehicle):
        return False
    if not _learner_label(_LEARNER_AUTH, auth):
        return False
    saved = session.get("learner_choices")
    saved = dict(saved) if isinstance(saved, dict) else {}
    saved["learner"] = {
        "state": state,
        "district": district,
        "vehicle": vehicle,
        "auth": auth,
        "category": "General",
        "licence": "Applicant does not hold any Driving",
        "service": "Apply for Learner Licence",
    }
    session["learner_choices"] = saved
    return True


def _saved_number(form_key, service_key):
    saved = session.get("form_numbers")
    if not isinstance(saved, dict):
        return ""
    bucket = saved.get(form_key)
    if not isinstance(bucket, dict):
        return ""
    return str(bucket.get(service_key) or "").strip()


def _save_number(form_key, service_key, value):
    saved = session.get("form_numbers")
    saved = dict(saved) if isinstance(saved, dict) else {}
    bucket = saved.get(form_key)
    bucket = dict(bucket) if isinstance(bucket, dict) else {}
    bucket[service_key] = str(value or "").strip()
    saved[form_key] = bucket
    session["form_numbers"] = saved


def _has_doc(docs, tokens):
    return any(any(token in item for token in tokens) for item in docs)


def _service_checks(profile, docs, form_key, choice):
    items = []
    for key, label in choice["fields"]:
        items.append({"label": label, "ok": bool(str(profile.get(key) or "").strip())})
    for tokens, label in choice["docs"]:
        items.append({"label": label, "ok": _has_doc(docs, tokens)})
    if choice["number"]:
        items.append({
            "label": choice["number"],
            "ok": len(_saved_number(form_key, choice["key"])) >= 4,
        })
    return items


def _checks(profile, docs):
    items = []
    for key, label in _CHECK_FIELDS:
        items.append({"label": label, "ok": bool(str(profile.get(key) or "").strip())})
    items.append({"label": "Photograph", "ok": any("photo" in item or "photograph" in item for item in docs)})
    items.append({"label": "Signature", "ok": any("sign" in item for item in docs)})
    items.append({
        "label": "Aadhaar / Other ID",
        "ok": any("aadhaar" in item or "aadhar" in item or "id" in item for item in docs),
    })
    return items


def register_apply_routes(app):
    def _other_form(form_key):
        item = _flow(form_key)
        if item is None:
            return None
        return {"key": form_key, "title": item["title"], "url": item["url"]}

    def _service_menu(form):
        flow = _flow(form["key"])
        return render_template_string(
            """
<!DOCTYPE html>
<html lang="hi">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>FormBharat</title></head>
<body>
<div class="container">
<h1>{{ title }}</h1>
<p>कौन सा काम करना है?</p>
<p>एक काम चुनो। सरकारी साइट अभी नहीं खुलेगी। जो इस काम में चाहिए वही जाँच होगी। बाकी सेव प्रोफाइल वहीं रहेगी। पूरा हुआ तो ₹20 के बाद फॉर्म भरा जाएगा।</p>
{% for item in services %}
<a class="fb-go" href="{{ item.href }}">{{ item.title }}</a>
{% endfor %}
</div>
</body>
</html>
            """,
            title=flow["title"],
            services=[
                {
                    "title": service["title"],
                    "href": url_for(
                        "other_fill_check", form_key=form["key"], service=service["key"]
                    ),
                }
                for service in flow["services"]
            ],
        )

    def _service_flow(form, choice):
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        if request.method == "POST" and choice["number"]:
            _save_number(form["key"], choice["key"], request.form.get("record_number"))
        ask_learner = _learner_questions(form["key"], choice["key"])
        if request.method == "POST" and ask_learner:
            _save_learner_choice(request.form)
        picked = _saved_learner_choice() if ask_learner else {}
        learner_ready = not ask_learner or bool(
            picked.get("state") and picked.get("district")
            and picked.get("vehicle") and picked.get("auth")
        )
        checks = _service_checks(
            get_profile(slot), _documents(slot), form["key"], choice
        )
        ready = all(item["ok"] for item in checks)
        if request.path.endswith("/pay"):
            if not ready or not learner_ready:
                return redirect(url_for(
                    "other_fill_check", form_key=form["key"], service=choice["key"]
                ))
            try:
                open_fee = create_fee(None, slot, "upi", form_key=form["key"])
            except FillFeeError:
                open_fee = latest_fee(0, slot, form["key"])
            settings = fee_settings()
            checkout = checkout_public(open_fee)
            token = issue_csrf_token()
            started_application = latest_started_application(slot, form_key=form["key"])
            return render_template_string(
                OTHER_FILL_PAY_PAGE,
                title=choice["title"],
                fee=FEE_RUPEES,
                upi=upi_link(open_fee) if open_fee else upi_request(choice["title"]),
                fill_url=url_for("other_fill_site", form_key=form["key"]),
                service=choice["key"],
                form_url=form["url"],
                pay_note=_flow(form["key"])["pay_note"],
                application_id=(open_fee or {}).get("application_id") or "",
                again_application_id=(
                    (started_application or {}).get("id")
                    or (open_fee or {}).get("application_id")
                    or ""
                ),
                application_status=(
                    (started_application or {}).get("status")
                    or (
                        (get_application(open_fee["application_id"]) or {}).get("status")
                        if open_fee and open_fee.get("application_id")
                        else ""
                    )
                ),
                paid=has_paid_fee(0, slot, form["key"]),
                collectable=settings["collectable"],
                status=(open_fee or {}).get("status", "unpaid"),
                checkout=checkout,
                pay_hi=checkout["hi"],
                pay_en=checkout["en"],
                checkout_url=url_for(
                    "other_fill_checkout", form_key=form["key"], service=choice["key"]
                ),
                local_url=url_for(
                    "other_fill_checkout_local", form_key=form["key"], service=choice["key"]
                ),
                event_url=url_for(
                    "other_fill_checkout_event", form_key=form["key"], service=choice["key"]
                ),
                verify_url=url_for("fill_fee_razorpay"),
                learner_choice={
                    "state": picked.get("state", ""),
                    "district": picked.get("district", ""),
                    "vehicle_label": _learner_label(_LEARNER_VEHICLES, picked.get("vehicle")),
                    "auth_label": _learner_label(_LEARNER_AUTH, picked.get("auth")),
                } if ask_learner and learner_ready else None,
                csrf_token=token,
                error=_take_checkout_error(),
            )
        return render_template_string(
            """
<!DOCTYPE html>
<html lang="hi">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>FormBharat</title></head>
<body>
<div class="container">
<h1>{{ title }}</h1>
{% if ready and ask_learner and not learner_ready %}
<p>जो इस काम में चाहिए वह सेव है। राज्य, गाड़ी और जाँच का तरीका चुनो। उसके बाद ₹{{ fee }} है।</p>
{% elif ready %}
<p>जो इस काम में चाहिए वह सेव है। आगे ₹{{ fee }} है, फिर फॉर्म भरा जाएगा।</p>
{% else %}
<p>अभी ₹{{ fee }} नहीं कटेगा। नीचे जो सेव नहीं है, वही इस काम के लिए चाहिए। बाकी प्रोफाइल सेव रहती है, यहाँ नहीं दिखती।</p>
{% endif %}
<section class="card">
{% for item in checks %}
<div class="fb-line"><span>{{ item.label }}</span>{% if item.ok %}<b class="ok">सेव है</b>{% else %}<b>सेव नहीं</b>{% endif %}</div>
{% endfor %}
</section>
{% if choice.number and not number_ok %}
<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<label>{{ choice.number }}</label>
<input name="record_number" autocomplete="off">
<button class="fb-go" type="submit">नंबर सेव करो</button>
</form>
{% endif %}
{% if ask_learner and ready %}
<form method="POST">
<input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<label>राज्य</label>
<select name="learner_state" required>
<option value="">चुनो</option>
{% for name in states %}
<option value="{{ name }}" {% if picked.state == name %}selected{% endif %}>{{ name }}</option>
{% endfor %}
</select>
<label>जिला</label>
<input name="learner_district" value="{{ picked.district or '' }}" autocomplete="off" required>
<p>कौन सी गाड़ी सीखनी है?</p>
{% for item in vehicles %}
<label class="fb-choice"><input type="radio" name="learner_vehicle" value="{{ item.key }}" {% if picked.vehicle == item.key %}checked{% endif %} required> {{ item.label }}</label>
{% endfor %}
<p>जाँच किससे होगी?</p>
{% for item in auths %}
<label class="fb-choice"><input type="radio" name="learner_auth" value="{{ item.key }}" {% if picked.auth == item.key %}checked{% endif %} required> {{ item.label }}</label>
{% endfor %}
<button class="fb-go" type="submit">ये तीन बातें सेव करो</button>
</form>
{% endif %}
{% if ready and learner_ready %}
<a class="fb-go" href="{{ pay_url }}">आगे बढ़ें · ₹{{ fee }}</a>
{% elif not ready %}
<a class="fb-go" href="/profile">प्रोफाइल खोलो</a>
<a class="fb-go fb-ghost" href="/documents">दस्तावेज़ खोलो</a>
{% endif %}
</div>
</body>
</html>
            """,
            title=choice["title"],
            ready=ready,
            checks=checks,
            choice=choice,
            number_ok=len(_saved_number(form["key"], choice["key"])) >= 4,
            fee=FEE_RUPEES,
            pay_url=url_for("other_fill_pay", form_key=form["key"], service=choice["key"]),
            ask_learner=ask_learner,
            learner_ready=learner_ready,
            states=_LEARNER_STATES,
            vehicles=[{"key": key, "label": label} for key, label in _LEARNER_VEHICLES],
            auths=[{"key": key, "label": label} for key, label in _LEARNER_AUTH],
            picked=picked,
            csrf_token=issue_csrf_token(),
        )

    @app.route("/other-fill/<form_key>")
    def other_fill_ask(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        return _service_menu(form)

    @app.route("/other-fill/<form_key>/check", methods=["GET", "POST"])
    def other_fill_check(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        choice = _flow_choice(form_key, str(request.values.get("service") or ""))
        if choice is None:
            return redirect(url_for("other_fill_ask", form_key=form_key))
        return _service_flow(form, choice)

    @app.route("/other-fill/<form_key>/pay")
    def other_fill_pay(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        choice = _flow_choice(form_key, str(request.args.get("service") or ""))
        if choice is None:
            return redirect(url_for("other_fill_ask", form_key=form_key))
        return _service_flow(form, choice)

    def _other_fill_pay_redirect(form_key, service=""):
        args = {}
        if service:
            args["service"] = service
        return redirect(url_for("other_fill_pay", form_key=form_key, **args))

    @app.post("/other-fill/<form_key>/checkout")
    def other_fill_checkout(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        service = str(request.args.get("service") or request.form.get("service") or "")
        choice = _flow_choice(form_key, service)
        if choice is None:
            return redirect(url_for("other_fill_ask", form_key=form_key))
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        fee = latest_fee(0, slot, form_key)
        if fee is None:
            try:
                fee = create_fee(None, slot, "upi", form_key=form_key)
            except FillFeeError as exc:
                _store_checkout_error(exc)
                return _other_fill_pay_redirect(form_key, choice["key"])
        try:
            create_test_order(fee["id"])
        except FillFeeError as exc:
            _store_checkout_error(exc)
            return _other_fill_pay_redirect(form_key, choice["key"])
        return _other_fill_pay_redirect(form_key, choice["key"])

    @app.post("/other-fill/<form_key>/checkout-event")
    def other_fill_checkout_event(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        service = str(request.args.get("service") or request.form.get("service") or "")
        choice = _flow_choice(form_key, service)
        if choice is None:
            return redirect(url_for("other_fill_ask", form_key=form_key))
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        fee = latest_fee(0, slot, form_key) if slot is not None else None
        if fee is not None:
            try:
                record_checkout_event(fee["id"], request.form.get("event"))
            except FillFeeError:
                pass
        return _other_fill_pay_redirect(form_key, choice["key"])

    @app.post("/other-fill/<form_key>/checkout-local")
    def other_fill_checkout_local(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        service = str(request.args.get("service") or request.form.get("service") or "")
        choice = _flow_choice(form_key, service)
        if choice is None:
            return redirect(url_for("other_fill_ask", form_key=form_key))
        gate = _require_login()
        if gate is not None:
            return gate
        if os.environ.get("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", "").strip() != "1":
            return jsonify({"success": False, "error": "Local test checkout is not enabled."}), 404
        slot = _slot()
        fee = latest_fee(0, slot, form_key) if slot is not None else None
        if fee is None:
            return _other_fill_pay_redirect(form_key, choice["key"])
        event = str(request.form.get("event") or "")
        try:
            if event == "success":
                record_checkout_event(fee["id"], "verifying")
                payment_id = f"pay_local_{fee['id']}"
                secret = os.environ.get("FORMBHARAT_RAZORPAY_KEY_SECRET", "").strip()
                signature = hmac.new(
                    secret.encode("utf-8"),
                    f"{fee.get('provider_order_id')}|{payment_id}".encode("utf-8"),
                    hashlib.sha256,
                ).hexdigest()
                confirm_razorpay_payment(
                    fee.get("provider_order_id"),
                    payment_id,
                    signature,
                    lookup=payment_lookup,
                )
            elif event in {"cancel", "fail"}:
                record_checkout_event(fee["id"], event)
        except FillFeeError:
            pass
        return _other_fill_pay_redirect(form_key, choice["key"])

    @app.route("/rrb-flow")
    def rrb_flow_sheet():
        from pathlib import Path
        sheet = Path(__file__).resolve().parents[2] / "FormBharat_UI_References" / "RRB_screen_flow.html"
        return sheet.read_text(encoding="utf-8")

    @app.route("/job/<int:vacancy_id>")
    def job_page(vacancy_id):
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return render_template_string(
                "<p>Vacancy not found.</p><p><a href='/vacancies'>Jobs</a></p>"
            ), 404
        notice_url = _notice_url(vacancy)
        form_url = _http_url(vacancy.get("official_link"))
        return render_template_string(
            JOB_PAGE,
            vacancy=vacancy,
            yes_url=_next_after_job(vacancy_id, vacancy),
            closed_on=_closed_on(vacancy),
            notice_url=notice_url,
            self_url="" if notice_url else form_url,
            fee=FEE_RUPEES,
        )

    @app.route("/apply/<int:vacancy_id>/account", methods=["GET", "POST"])
    def apply_account(vacancy_id):
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page"))
        board = _board_for_vacancy(vacancy)
        if board is None:
            return redirect(url_for("apply_check", vacancy_id=vacancy_id))
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        error = ""
        if request.method == "POST":
            path = str(request.form.get("account_path") or "").strip().lower()
            if path not in {"existing", "new"}:
                error = "account_path is not supported"
            elif request.form.get("consent") != "yes":
                error = "Number tabhi save hoga jab aap haan karo."
            else:
                try:
                    save_record(slot, {
                        "board": board["board"],
                        "account_path": path,
                        "registration_number": request.form.get("registration_number"),
                        "consent": True,
                        "consent_language": "hi",
                        "replace": True,
                    })
                    return redirect(url_for("apply_account", vacancy_id=vacancy_id, path="saved"))
                except BoardRegistrationError as exc:
                    error = str(exc)
            step = "save" if path == "new" else "existing"
        else:
            step = str(request.args.get("path") or "ask").strip().lower()
            if step not in {"need", "ask", "portal", "existing", "new", "profile", "progress", "handoff", "outcome", "save", "saved"}:
                step = "ask"
        docs = _documents(slot)
        rows = _profile_rows(get_profile(slot), board)
        records = []
        try:
            records = [
                item for item in list_records(slot)
                if item.get("board") == board["board"]
            ]
        except BoardRegistrationError:
            records = []
        return render_template_string(
            ACCOUNT_PAGE,
            vacancy=vacancy,
            board=board,
            step=step,
            error=error,
            saved=_saved_board_record(slot, board["board"]),
            saved_records=records,
            profile_rows=rows,
            ready_count=sum(1 for row in rows if row["ok"]),
            photo_ready=any("photo" in item for item in docs),
            sign_ready=any("sign" in item for item in docs),
            csrf_token=issue_csrf_token(),
            check_url=url_for("apply_check", vacancy_id=vacancy_id),
            ask_url=url_for("apply_account", vacancy_id=vacancy_id, path="ask"),
            portal_url=url_for("apply_account", vacancy_id=vacancy_id, path="portal"),
            existing_url=url_for("apply_account", vacancy_id=vacancy_id, path="existing"),
            new_url=url_for("apply_account", vacancy_id=vacancy_id, path="new"),
            outcome_url=url_for("apply_account", vacancy_id=vacancy_id, path="outcome"),
            profile_url=url_for("apply_account", vacancy_id=vacancy_id, path="profile"),
            progress_url=url_for("apply_account", vacancy_id=vacancy_id, path="progress"),
            handoff_url=url_for("apply_account", vacancy_id=vacancy_id, path="handoff"),
            save_url=url_for("apply_account", vacancy_id=vacancy_id, path="save"),
        )

    @app.route("/apply/<int:vacancy_id>/check")
    def apply_check(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page"))
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        profile = get_profile(slot)
        return render_template_string(
            CHECK_PAGE,
            vacancy=vacancy,
            checks=_checks(profile, _documents(slot)),
            method_url=url_for("apply_method", vacancy_id=vacancy_id),
            pay_url=url_for("apply_pay", vacancy_id=vacancy_id),
            fee=FEE_RUPEES,
        )

    @app.route("/apply/<int:vacancy_id>/method")
    def apply_method(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page"))
        if _slot() is None:
            return redirect(url_for("profile_page"))
        return render_template_string(
            METHOD_PAGE,
            official_link=vacancy.get("official_link") or "",
            pay_url=url_for("apply_pay", vacancy_id=vacancy_id),
        )

    @app.route("/apply/<int:vacancy_id>/pay", methods=["GET", "POST"])
    def apply_pay(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page"))
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        error = _take_checkout_error()
        fee = latest_fee(vacancy_id, slot)
        if request.method == "POST":
            try:
                fee = create_fee(vacancy_id, slot, request.form.get("method"))
            except FillFeeError as exc:
                error = str(exc)
        settings = fee_settings()
        checkout = checkout_public(fee)
        return render_template_string(
            PAY_PAGE,
            vacancy=vacancy,
            fee=FEE_RUPEES,
            csrf_token=issue_csrf_token(),
            paid=has_paid_fee(vacancy_id, slot),
            collectable=settings["collectable"],
            upi=upi_link(fee) if fee else upi_request(f"FormBharat vacancy {vacancy_id}"),
            status=(fee or {}).get("status", "unpaid"),
            start_url=url_for("apply_start", vacancy_id=vacancy_id),
            fill_url=url_for("apply_fill", vacancy_id=vacancy_id),
            checkout_url=url_for("apply_checkout", vacancy_id=vacancy_id),
            local_url=url_for("apply_checkout_local", vacancy_id=vacancy_id),
            event_url=url_for("apply_checkout_event", vacancy_id=vacancy_id),
            verify_url=url_for("fill_fee_razorpay"),
            application_id=(fee or {}).get("application_id") or "",
            checkout=checkout,
            pay_hi=checkout["hi"],
            pay_en=checkout["en"],
            error=error,
        )

    @app.post("/apply/<int:vacancy_id>/checkout")
    def apply_checkout(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        if slot is None or get_vacancy(vacancy_id) is None:
            return redirect(url_for("vacancies_page"))
        fee = latest_fee(vacancy_id, slot)
        if fee is None:
            try:
                fee = create_fee(vacancy_id, slot, "upi")
            except FillFeeError as exc:
                _store_checkout_error(exc)
                return redirect(url_for("apply_pay", vacancy_id=vacancy_id))
        try:
            create_test_order(fee["id"])
        except FillFeeError as exc:
            _store_checkout_error(exc)
            return redirect(url_for("apply_pay", vacancy_id=vacancy_id))
        return redirect(url_for("apply_pay", vacancy_id=vacancy_id))

    @app.post("/apply/<int:vacancy_id>/checkout-event")
    def apply_checkout_event(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        fee = latest_fee(vacancy_id, slot) if slot is not None else None
        if fee is not None:
            try:
                record_checkout_event(fee["id"], request.form.get("event"))
            except FillFeeError:
                pass
        return redirect(url_for("apply_pay", vacancy_id=vacancy_id))

    @app.post("/apply/<int:vacancy_id>/checkout-local")
    def apply_checkout_local(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        if os.environ.get("FORMBHARAT_RAZORPAY_LOCAL_CHECKOUT", "").strip() != "1":
            return jsonify({"success": False, "error": "Local test checkout is not enabled."}), 404
        slot = _slot()
        fee = latest_fee(vacancy_id, slot) if slot is not None else None
        if fee is None:
            return redirect(url_for("apply_pay", vacancy_id=vacancy_id))
        event = str(request.form.get("event") or "")
        try:
            if event == "success":
                record_checkout_event(fee["id"], "verifying")
                payment_id = f"pay_local_{fee['id']}"
                secret = os.environ.get("FORMBHARAT_RAZORPAY_KEY_SECRET", "").strip()
                signature = hmac.new(
                    secret.encode("utf-8"),
                    f"{fee.get('provider_order_id')}|{payment_id}".encode("utf-8"),
                    hashlib.sha256,
                ).hexdigest()
                confirm_razorpay_payment(
                    fee.get("provider_order_id"),
                    payment_id,
                    signature,
                    lookup=payment_lookup,
                )
            elif event in {"cancel", "fail"}:
                record_checkout_event(fee["id"], event)
        except FillFeeError:
            pass
        return redirect(url_for("apply_pay", vacancy_id=vacancy_id))

    @app.route("/apply/<int:vacancy_id>/fill", methods=["POST"])
    def apply_fill(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page"))
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        blocked = _verification_block(slot)
        if blocked is not None:
            return blocked
        page_url = _form_page_url(vacancy)
        if not page_url:
            return render_template_string(
                "<p>इस नोटिस पर फॉर्म का पन्ना नहीं है।</p>"
            ), 400
        try:
            from app.fill_fee import claim_agent_start
            again = request.form.get("again") == "yes"
            resume = request.form.get("resume") == "yes"
            application_id = request.form.get("application_id")
            start_nonce = None
            continue_existing = False
            if again or resume:
                claim_agent_start(
                    application_id, slot, vacancy_id=vacancy_id, continue_existing=True,
                )
                continue_existing = True
            else:
                # A started application whose Edge window is gone reopens.
                # A browser that is still open stays refused.
                start_nonce, continue_existing = _claim_plain_fill(
                    application_id, slot, vacancy_id=vacancy_id,
                )
            result = _site_fill(
                slot,
                page_url,
                again=again,
                resume=resume,
                application_id=application_id,
                vacancy_id=vacancy_id,
                start_nonce=start_nonce,
                continue_existing=continue_existing,
            )
        except SlotAccessError as error:
            return render_template_string("<p>{{ message }}</p>", message=str(error)), 403
        except ValueError as error:
            message = str(error)
            if "only a form page" in message.casefold():
                from app.rendered_assist import _BROWSER_ERROR_MESSAGE

                message = _BROWSER_ERROR_MESSAGE
            return render_template_string(
                "<p>{{ message }}</p><p>Submit नहीं हुआ। नया application शुरू नहीं हुआ।</p>",
                message=message,
            ), 400
        if isinstance(result, dict) and result.get("blocked"):
            return render_template_string(
                VERIFICATION_BLOCK_PAGE,
                report=result.get("verification") or {},
                profile_url=url_for("profile_page") + "#profile-verification",
            ), 409
        return _fill_page(
            result,
            _shown_page_url(result, page_url),
            url_for("apply_fill", vacancy_id=vacancy_id),
            application_id=application_id,
        )

    @app.route("/other-fill/<form_key>/fill", methods=["POST"])
    def other_fill_site(form_key):
        form = _other_form(form_key)
        if form is None:
            return redirect(url_for("other_forms_page"))
        gate = _require_login()
        if gate is not None:
            return gate
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        blocked = _verification_block(slot)
        if blocked is not None:
            return blocked
        service = str(request.form.get("service") or "")
        learner_choice = None
        if form_key == "licence" and service == "learner":
            learner_choice = _saved_learner_choice()
            if not learner_choice.get("state"):
                return redirect(url_for(
                    "other_fill_check", form_key=form_key, service="learner"
                ))
        try:
            from app.fill_fee import claim_agent_start
            again = request.form.get("again") == "yes"
            resume = request.form.get("resume") == "yes"
            application_id = request.form.get("application_id")
            start_nonce = None
            continue_existing = False
            if again or resume:
                claim_agent_start(
                    application_id, slot, form_key=form_key, continue_existing=True,
                )
                continue_existing = True
            else:
                # A started application whose Edge window is gone reopens.
                # A browser that is still open stays refused.
                start_nonce, continue_existing = _claim_plain_fill(
                    application_id, slot, form_key=form_key,
                )
            result = _site_fill(
                slot,
                form["url"],
                again=again,
                resume=resume,
                learner_choice=learner_choice,
                application_id=application_id,
                form_key=form_key,
                start_nonce=start_nonce,
                continue_existing=continue_existing,
            )
        except SlotAccessError as error:
            return render_template_string("<p>{{ message }}</p>", message=str(error)), 403
        except ValueError as error:
            message = str(error)
            if "only a form page" in message.casefold():
                from app.rendered_assist import _BROWSER_ERROR_MESSAGE

                message = _BROWSER_ERROR_MESSAGE
            return render_template_string(
                "<p>{{ message }}</p><p>Submit नहीं हुआ। नया application शुरू नहीं हुआ।</p>",
                message=message,
            ), 400
        if isinstance(result, dict) and result.get("blocked"):
            return render_template_string(
                VERIFICATION_BLOCK_PAGE,
                report=result.get("verification") or {},
                profile_url=url_for("profile_page") + "#profile-verification",
            ), 409
        return _fill_page(
            result,
            _shown_page_url(result, form["url"]),
            url_for("other_fill_site", form_key=form_key),
            application_id=application_id,
            service=service,
        )

    @app.route("/apply/<int:vacancy_id>/start")
    def apply_start(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page"))
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page"))
        if not has_paid_fee(vacancy_id, slot):
            return redirect(url_for("apply_pay", vacancy_id=vacancy_id))
        return render_template_string(
            START_PAGE,
            vacancy=vacancy,
            official_link=vacancy.get("official_link") or "",
            personal_url=url_for("apply_personal", vacancy_id=vacancy_id),
        )

    def _walk(vacancy_id):
        gate = _require_login()
        if gate is not None:
            return gate, None, None
        vacancy = get_vacancy(vacancy_id)
        if vacancy is None:
            return redirect(url_for("vacancies_page")), None, None
        slot = _slot()
        if slot is None:
            return redirect(url_for("profile_page")), None, None
        if not has_paid_fee(vacancy_id, slot):
            return redirect(url_for("apply_pay", vacancy_id=vacancy_id)), None, None
        return None, vacancy, slot

    def _show_walk(vacancy, title, lines, prev_url, next_url, next_label, extra_url="", extra_label=""):
        return render_template_string(
            WALK_PAGE,
            title=title,
            lines=lines,
            prev_url=prev_url,
            next_url=next_url,
            next_label=next_label,
            extra_url=extra_url,
            extra_label=extra_label,
        )

    @app.route("/apply/<int:vacancy_id>/personal")
    def apply_personal(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        profile = get_profile(slot)
        lines = []
        for key, label in (
            ("name", "नाम"),
            ("father_name", "पिता का नाम"),
            ("mother_name", "माता का नाम"),
            ("dob", "जन्म तिथि"),
            ("gender", "लिंग"),
            ("address", "पता"),
        ):
            value = str(profile.get(key) or "").strip()
            lines.append(label + " — " + (value or "missing"))
        return _show_walk(
            vacancy,
            "व्यक्तिगत विवरण",
            lines,
            url_for("apply_start", vacancy_id=vacancy_id),
            url_for("apply_education", vacancy_id=vacancy_id),
            "आगे बढ़ें · शिक्षा",
        )

    @app.route("/apply/<int:vacancy_id>/education")
    def apply_education(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        profile = get_profile(slot)
        lines = []
        for key, label in (
            ("tenth_roll_number", "10वीं रोल"),
            ("tenth_passing_year", "10वीं वर्ष"),
            ("twelfth_roll_number", "12वीं रोल"),
            ("twelfth_passing_year", "12वीं वर्ष"),
            ("graduation_degree", "स्नातक"),
            ("graduation_passing_year", "स्नातक वर्ष"),
        ):
            value = str(profile.get(key) or "").strip()
            lines.append(label + " — " + (value or "missing"))
        return _show_walk(
            vacancy,
            "शैक्षणिक योग्यता",
            lines,
            url_for("apply_personal", vacancy_id=vacancy_id),
            url_for("apply_photo", vacancy_id=vacancy_id),
            "आगे बढ़ें · फोटो और हस्ताक्षर",
        )

    @app.route("/apply/<int:vacancy_id>/photo")
    def apply_photo(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        saved = _signature_bytes(slot)
        lines, ready = photo_guidance(vacancy.get("registration_board"), saved)
        extra_url = ""
        extra_label = ""
        if ready:
            extra_url = url_for("apply_signature_copy", vacancy_id=vacancy_id)
            extra_label = "दस्तखत की कॉपी डाउनलोड करो"
        return _show_walk(
            vacancy,
            "फोटो और हस्ताक्षर",
            lines,
            url_for("apply_education", vacancy_id=vacancy_id),
            url_for("apply_verify", vacancy_id=vacancy_id),
            "आगे बढ़ें · OTP और CAPTCHA",
            extra_url,
            extra_label,
        )

    @app.route("/apply/<int:vacancy_id>/signature-copy")
    def apply_signature_copy(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        if str(vacancy.get("registration_board") or "").strip().lower() != "rrb":
            return redirect(url_for("apply_photo", vacancy_id=vacancy_id))
        saved = _signature_bytes(slot)
        if not saved:
            return redirect(url_for("apply_photo", vacancy_id=vacancy_id))
        handle = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        handle.close()
        try:
            checked = fit_bounded_copy(saved, handle.name, **RRB_SIGNATURE)
            if not checked.get("ok"):
                return redirect(url_for("apply_photo", vacancy_id=vacancy_id))
            payload = open(handle.name, "rb").read()
        finally:
            if os.path.exists(handle.name):
                os.remove(handle.name)
        return Response(
            payload,
            mimetype="image/jpeg",
            headers={"Content-Disposition": "attachment; filename=rrb-signature.jpg"},
        )

    @app.route("/apply/<int:vacancy_id>/verify")
    def apply_verify(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        lines = [
            "OTP aap official page par daloge.",
            "CAPTCHA aap official page par daloge.",
            "FormBharat OTP nahi bhejta aur CAPTCHA solve nahi karta.",
            "Final Submit bhi aap karoge.",
        ]
        return _show_walk(
            vacancy,
            "OTP और CAPTCHA",
            lines,
            url_for("apply_photo", vacancy_id=vacancy_id),
            url_for("apply_review", vacancy_id=vacancy_id),
            "आगे बढ़ें · अंतिम समीक्षा",
        )

    @app.route("/apply/<int:vacancy_id>/review")
    def apply_review(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        profile = get_profile(slot)
        docs = _documents(slot)
        lines = []
        for key, label in (("name", "Personal"), ("dob", "Date of birth"), ("tenth_roll_number", "Education")):
            lines.append(label + " — " + ("saved" if str(profile.get(key) or "").strip() else "missing"))
        lines.append("Photo — " + ("saved" if any("photo" in item for item in docs) else "missing"))
        lines.append("Signature — " + ("saved" if any("sign" in item for item in docs) else "missing"))
        lines.append("Sarkari site par Submit abhi nahi hua.")
        return _show_walk(
            vacancy,
            "अंतिम समीक्षा",
            lines,
            url_for("apply_verify", vacancy_id=vacancy_id),
            url_for("apply_done", vacancy_id=vacancy_id),
            "आगे बढ़ें · आवेदन सेव",
        )

    @app.route("/apply/<int:vacancy_id>/done", methods=["GET", "POST"])
    def apply_done(vacancy_id):
        stopped, vacancy, slot = _walk(vacancy_id)
        if stopped is not None:
            return stopped
        from app.application_tracker import (
            create_application,
            init_application_tracker_db,
            list_applications,
        )

        init_application_tracker_db()
        message = "Yeh sarkari site par submit nahi hua. Local list me draft tab banega jab aap save karo."
        if request.method == "POST":
            already = any(
                item.get("vacancy_id") == vacancy_id
                for item in list_applications(slot)
            )
            if not already:
                create_application(
                    slot,
                    vacancy.get("title") or "Application",
                    vacancy.get("organization") or "",
                    vacancy_id,
                    "draft",
                    "Prepared in FormBharat. Government submit stays with the user.",
                )
            message = "FormBharat me draft save ho gaya. Sarkari site par Submit aap karoge."
        return render_template_string(
            DONE_PAGE,
            message=message,
            csrf_token=issue_csrf_token(),
            official_link=vacancy.get("official_link") or "",
        )

    @app.post("/api/fill-fee/razorpay")
    def fill_fee_razorpay():
        if current_user_id() is None:
            return jsonify({"success": False, "error": "Login is required."}), 403
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"success": False, "error": "Invalid or missing JSON data"}), 400
        try:
            fee = confirm_razorpay_payment(
                data.get("razorpay_order_id"),
                data.get("razorpay_payment_id"),
                data.get("razorpay_signature"),
                lookup=payment_lookup,
            )
        except FillFeeError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        return jsonify({
            "success": True,
            "fee_id": fee["id"],
            "status": fee["status"],
            "agent_started": False,
        })
