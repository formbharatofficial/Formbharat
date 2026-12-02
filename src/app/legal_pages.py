"""Public Privacy and Terms pages for FormBharat.

These drafts are operator-facing product notices for launch readiness.
They are not a substitute for counsel-reviewed legal documents.
"""

from flask import render_template_string


_PAGE = """
<!doctype html>
<html lang="hi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · FormBharat</title>
<style>
body{font-family:system-ui,Segoe UI,sans-serif;margin:0;background:#f6f8fb;color:#10243e;line-height:1.55}
main{max-width:720px;margin:0 auto;padding:24px 16px 64px}
a{color:#0a3d91}
.card{background:#fff;border:1px solid #d7e0ec;border-radius:14px;padding:20px}
.note{color:#52657d;font-size:.95rem}
h1{font-size:1.45rem;margin:0 0 .6rem}
h2{font-size:1.05rem;margin:1.4rem 0 .45rem}
ul{padding-left:1.2rem}
</style>
</head>
<body>
<main>
<p><a href="/">← FormBharat</a> · <a href="/account">Account</a></p>
<section class="card">
<h1>{{ title }}</h1>
<p class="note">{{ disclaimer }}</p>
{{ body|safe }}
</section>
</main>
</body>
</html>
"""


_PRIVACY_BODY = """
<h2>कौन-सा डेटा रखा जाता है</h2>
<ul>
<li>अकाउंट: ईमेल, नाम, मोबाइल (सत्यापित चैनल उपलब्ध होने तक वैसा ही संग्रहित)।</li>
<li>प्रोफ़ाइल स्लॉट और दस्तावेज़ जो आप स्वयं अपलोड करते हैं।</li>
<li>स्थानीय आवेदन ट्रैकर रिकॉर्ड (सरकारी पोर्टल का आधिकारिक सिंक नहीं)।</li>
</ul>
<h2>कैसे सुरक्षित रखा जाता है</h2>
<ul>
<li>दस्तावेज़ और संवेदनशील टेक्स्ट एन्क्रिप्शन कुंजी से सील हो सकते हैं (FBDOC1 / FBTEXT1)।</li>
<li>OTP, CAPTCHA, पासवर्ड और final Submit उपयोगकर्ता के नियंत्रण में रहते हैं।</li>
<li>API कुंजी और व्यक्तिगत दस्तावेज़ सामग्री लॉग में नहीं भेजी जानी चाहिए।</li>
</ul>
<h2>आपके अधिकार</h2>
<ul>
<li>अपना प्रोफ़ाइल और दस्तावेज़ समीक्षा/अपडेट कर सकते हैं।</li>
<li>खाता हटाने या डेटा निर्यात का अनुरोध <code>/api/account/export</code> और <code>/api/account/delete</code> से (साइन-इन आवश्यक)।</li>
<li>खोई एन्क्रिप्शन कुंजी से पुराना ciphertext वापस नहीं आता।</li>
</ul>
<h2>तृतीय पक्ष</h2>
<ul>
<li>सहायता प्राप्त फॉर्म भरने पर सरकारी वेबसाइट आपके ब्राउज़र में खुलती है; FormBharat उनके OTP/CAPTCHA/Submit नहीं भरता।</li>
<li>ईमेल रीसेट केवल तब जब संचालक ने सत्यापित सेंडर जोड़ा हो।</li>
</ul>
"""


_TERMS_BODY = """
<h2>सेवा क्या है</h2>
<ul>
<li>FormBharat स्थानीय प्रोफ़ाइल/दस्तावेज़ और सहायता प्राप्त फॉर्म भरने का उपकरण है।</li>
<li>यह सरकारी पोर्टल का आधिकारिक भाग नहीं है और MeitY अनुमोदन का दावा नहीं करता।</li>
</ul>
<h2>उपयोगकर्ता नियंत्रण</h2>
<ul>
<li>OTP, CAPTCHA, पासवर्ड, आवश्यक सहमति और final Submit हमेशा आप करते हैं।</li>
<li>आप अंतिम समीक्षा के बाद ही आवेदन जमा करते हैं।</li>
</ul>
<h2>सीमाएँ</h2>
<ul>
<li>सभी सरकारी वेबसाइटों पर सफल autofill की गारंटी नहीं है।</li>
<li>वैकेंसी सूची संचालक/स्थानीय कैटलॉग हो सकती है; लाइव सरकारी फ़ीड का दावा केवल प्रमाण होने पर।</li>
<li>भुगतान और शुल्क अलग नियमों के अधीन हैं; Live भुगतान संचालक अनुमोदन के बिना नहीं चलता।</li>
</ul>
<h2>स्वीकृति</h2>
<p>अकाउंट बनाते समय आप स्वीकार करते हैं कि आपने Privacy और Terms पढ़े, और गलत डेटा या अनधिकृत पोर्टल उपयोग की जिम्मेदारी आपकी है।</p>
"""


def register_legal_routes(app):
    @app.get("/privacy")
    def privacy_page():
        return render_template_string(
            _PAGE,
            title="Privacy Policy",
            disclaimer=(
                "यह FormBharat उत्पाद सूचना है। यह वकील द्वारा प्रमाणित कानूनी राय नहीं है। "
                "सार्वजनिक लॉन्च से पहले संचालक counsel समीक्षा करवाएँ।"
            ),
            body=_PRIVACY_BODY,
        )

    @app.get("/terms")
    def terms_page():
        return render_template_string(
            _PAGE,
            title="Terms of Use",
            disclaimer=(
                "यह उपयोग की शर्तों का मसौदा है। यह वकील द्वारा प्रमाणित अनुबंध नहीं है। "
                "सार्वजनिक लॉन्च से पहले संचालक counsel समीक्षा करवाएँ।"
            ),
            body=_TERMS_BODY,
        )
