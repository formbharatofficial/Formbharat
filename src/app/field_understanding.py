"""One bilingual reading of what a form box is asking.

Hindi, English, and Hinglish meet through Unicode cleanup and a phonetic
transliteration, not a separate list for every spelling. The label is read
with its row, section, and chosen relation. A model may suggest a key.
The profile and document ownership still decide whether a value is usable.
Father, mother, guardian, spouse, applicant, date of birth, the two
address kinds, category, and an identity number are never guessed.
"""

import re
import unicodedata


_SENSITIVE_KEYS = {
    "name", "father_name", "mother_name", "guardian_name", "representative_name",
    "dob", "address", "residence_address", "office_address", "category",
    "pan_number", "aadhaar_number", "aadhaar_name", "mobile_country_code",
}
_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
}
_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
}
_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "c", "छ": "ch", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l", "क़": "k",
    "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f", "य़": "y",
}
_ANALYZER = {
    "name": "name",
    "father_name": "father_name",
    "mother_name": "mother_name",
    "guardian_name": "guardian",
    "spouse": "spouse",
    "dob": "dob",
    "address": "address",
    "category": "category",
    "pan_number": "pan_number",
    "aadhaar_number": "aadhaar_number",
}
_IDENTITY_DOCUMENT = {"pan_number": "pan", "aadhaar_number": "aadhaar"}


def transliterate(value):
    """Devanagari and Latin become one readable Latin string."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    digits = str.maketrans("०१२३४५६७८९", "0123456789")
    text = text.translate(digits)
    out = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in _CONSONANTS:
            base = _CONSONANTS[char]
            index += 1
            vowel = "a"
            if index < len(text) and text[index] == "़":
                index += 1
            if index < len(text) and text[index] == "्":
                vowel = ""
                index += 1
            elif index < len(text) and text[index] in _MATRAS:
                vowel = _MATRAS[text[index]]
                index += 1
            out.append(base + vowel)
            if index < len(text) and text[index] in {"ं", "ँ"}:
                out.append("n")
                index += 1
            continue
        if char in _VOWELS:
            out.append(_VOWELS[char])
            index += 1
            continue
        out.append(char)
        index += 1
    latin = "".join(out).lower().replace("_", " ").replace("-", " ")
    latin = latin.replace("/", " ")
    for source, target in (
        ("aa", "a"), ("ii", "i"), ("ee", "i"), ("uu", "u"), ("oo", "u"),
        ("ai", "e"), ("au", "o"), ("ph", "f"), ("bh", "b"), ("th", "t"),
        ("dh", "d"), ("kh", "k"), ("gh", "g"), ("ch", "c"), ("sh", "s"),
        ("w", "v"), ("z", "j"),
    ):
        latin = latin.replace(source, target)
    latin = re.sub(r"(.)\1+", r"\1", latin)
    return latin


def _tokens(value):
    latin = transliterate(value)
    tokens = []
    for token in re.split(r"[^a-z0-9]+", latin):
        if len(token) > 3 and token.endswith("a"):
            token = token[:-1]
        if token:
            tokens.append(token)
    return tokens


def _stem_set(*words):
    """Every accepted spelling becomes the same phonetic tokens the box uses."""
    found = set()
    for word in words:
        found.update(_tokens(word))
    return frozenset(found)


def _piece_lookup():
    mapping = {}
    for word, piece in (
        ("first", "first"), ("pehla", "first"), ("pahla", "first"), ("pahal", "first"),
        ("middle", "middle"), ("madhya", "middle"), ("madhy", "middle"), ("mady", "middle"),
        ("last", "last"), ("antim", "last"), ("surname", "last"), ("upnam", "last"),
        ("full", "full"), ("pura", "full"), ("pur", "full"),
    ):
        for token in _tokens(word):
            mapping[token] = piece
    # Portal ids/names such as fname/lname must map as whole tokens. Do not
    # register underscore forms like first_name — _tokens would also add
    # bare "name" and steal every name field as a name-piece.
    for token, piece in (
        ("fname", "first"),
        ("firstname", "first"),
        ("givenname", "first"),
        ("mname", "middle"),
        ("middlename", "middle"),
        ("lname", "last"),
        ("lastname", "last"),
        ("familyname", "last"),
        ("fullname", "full"),
        ("newfullname", "full"),
    ):
        mapping[token] = piece
    return mapping


_FILLERS = _stem_set(
    "of", "the", "a", "an", "and", "or", "for", "to", "in", "on",
    "as", "per", "according", "matriculation", "matric", "certificate", "verify",
    "ka", "ki", "ke", "no", "number", "nambar", "num", "details", "detail",
    "ji", "shri", "sri", "sahab", "s", "o", "d", "w",
)
_NAME_WORDS = _stem_set("name", "naam", "nam")
_PIECE_WORDS = _piece_lookup()
_APPLICANT = _stem_set(
    "applicant", "candidate", "self", "student", "pupil",
    "avedak", "umidvar", "ummidvar", "aavedak",
    "अभ्यर्थी", "उम्मीदवार", "abhyarthi",
)
_FATHER = _stem_set(
    "father", "dad", "papa", "pit", "pita", "pitaji", "pitashri", "pitashree",
)
_MOTHER = _stem_set(
    "mother", "mom", "mummy", "mata", "mataji", "amma", "mat",
)
_GUARDIAN = _stem_set(
    "guardian", "gardian", "abhibhavak", "abhibhavk", "abibavak",
    "संरक्षक",
)
_SPOUSE = _stem_set(
    "spouse", "husband", "wife", "pati", "patni",
)
_REPRESENTATIVE = _stem_set("representative")
_UNSETTLED = _stem_set(
    "relation", "relative", "rista", "rishta", "sambandh", "samband",
)
_BIRTH = _stem_set("birth", "born", "janm", "janma", "dob", "janmadin")
_DATE = _stem_set("date", "tarikh", "tithi", "titi")
_ADDRESS = _stem_set("address", "pata", "patta", "pat", "address", "निवास")
_ADDRESS_EXTRA = _stem_set(
    "residential", "postal", "house", "street", "locality", "स्थान",
)
_PERMANENT = _stem_set("permanent", "stayi", "sthayi", "sthaayi")
_CORRESPONDENCE = _stem_set(
    "correspondence", "correspond", "mailing", "communication",
    "patrachar", "patracar",
)
# Present/current address is the usual single address box on many forms.
# Keep it out of correspondence so one saved address can fill it.
_CURRENT = _stem_set("present", "current", "vartaman")
_CATEGORY = _stem_set(
    "category", "caste", "jaati", "jati", "varg", "shreni", "shrenee", "sreni",
)
_CATEGORY_WITH = _stem_set("social")
_GENDER = _stem_set("gender", "sex", "ling", "female", "male", "लिंग")
_PAN = _stem_set("pan", "pannumber", "pannum")
_AADHAAR = _stem_set("aadhaar", "aadhar", "adhar", "adar", "uid", "uidai")
_GENERIC_ID = _stem_set(
    "pehchan", "pehchaan", "pahacan", "identification", "identity",
)
_DATE_EXTRA = _stem_set("dd", "mm", "yy", "yyyy")
_STATE = _stem_set("state", "rajya", "राज्य")
_DISTRICT = _stem_set("district", "jila", "जिला", "zilla")


def _empty(reason="", confidence="low"):
    return {
        "concept": "",
        "person": "",
        "address_kind": "",
        "name_piece": "",
        "profile_key": "",
        "confidence": confidence,
        "reason": reason,
        "ambiguous": False,
        "decides": False,
        "analyzer_purpose": "",
        "match_confidence": confidence,
    }


def _decision(concept, profile_key="", reason="", ambiguous=False, person="", address_kind="", name_piece="", match_confidence="high"):
    analyzer = ""
    if not (ambiguous and concept == "person_name" and not person):
        analyzer = _ANALYZER.get(profile_key or person, "")
    return {
        "concept": concept,
        "person": person,
        "address_kind": address_kind,
        "name_piece": name_piece,
        "profile_key": "" if ambiguous else profile_key,
        "confidence": "low" if ambiguous else "high",
        "reason": reason,
        "ambiguous": ambiguous,
        "decides": True,
        "analyzer_purpose": analyzer,
        "match_confidence": "blocked" if match_confidence == "blocked" else ("low" if ambiguous else "high"),
    }


def _hit(tokens, stems):
    return any(token in stems for token in tokens)


_CONTACT_CHOICES = {"email", "e-mail", "phone", "mobile", "telephone", "call"}


def _option_labels(field):
    labels = []
    for option in (field or {}).get("options") or []:
        if isinstance(option, dict):
            text = str(option.get("label") or option.get("value") or "").strip()
        else:
            text = str(option or "").strip()
        if text and text not in labels:
            labels.append(text)
    return labels


def _postal_code(tokens):
    """A ZIP or PIN code. A street or postal address is not one."""
    if _hit(tokens, _stem_set("zip", "zipcode", "pincode", "postcode")):
        return True
    return _hit(tokens, _stem_set("pin", "postal", "post")) and _hit(tokens, _stem_set("code"))


def _contact_preference(field, profile):
    """Email/phone radios are one preference. The first option is not assumed."""
    if str((field or {}).get("type") or (field or {}).get("kind") or "").lower() != "radio":
        return None
    labels = _option_labels(field)
    if not labels:
        own = " ".join(str((field or {}).get("label") or "").split())
        if own.casefold() in _CONTACT_CHOICES:
            labels = [own]
    folded = [label.casefold() for label in labels]
    if not folded or any(label not in _CONTACT_CHOICES for label in folded):
        return None
    chosen = ""
    if isinstance(profile, dict):
        chosen = " ".join(str(profile.get("contact_preference") or "").split())
    if chosen and chosen.casefold() in set(folded):
        return _decision("choice", "contact_preference")
    return _decision(
        "choice",
        "contact_preference",
        reason="the contact preference was not chosen",
    )


_RELATIVE_ROLES = frozenset(
    {"father", "mother", "guardian", "spouse", "representative"},
)


def _people(tokens):
    found = set()
    joined = " ".join(tokens)
    if _hit(tokens, _FATHER) or re.search(r"(?:^| )s o(?: |$)", joined):
        found.add("father")
    if _hit(tokens, _MOTHER) or re.search(r"(?:^| )d o(?: |$)", joined):
        found.add("mother")
    if _hit(tokens, _GUARDIAN):
        found.add("guardian")
    if _hit(tokens, _SPOUSE) or re.search(r"(?:^| )w o(?: |$)", joined):
        found.add("spouse")
    if _hit(tokens, _APPLICANT):
        found.add("applicant")
    if _hit(tokens, _REPRESENTATIVE):
        found.add("representative")
    return found


def _people_in_text(text):
    """Person cues from a caption zone; not gated by short-label cleanliness."""
    return _people(_tokens(text))


def _relative_roles_in_text(*texts):
    found = set()
    for text in texts:
        found |= _people_in_text(text) & _RELATIVE_ROLES
    return found


def _label_pins_one_relative(own_text, attribute_text):
    """True when the box label itself names exactly one relative, not the applicant."""
    zone = _people_in_text(own_text) | _people_in_text(attribute_text)
    relatives = zone & _RELATIVE_ROLES
    return len(relatives) == 1 and "applicant" not in zone


def _applicant_and_relative_conflict(own_text, attribute_text, row_text, section_text, relation_text=""):
    """Both applicant and relative cues across zones — ambiguous unless the label pins one relative."""
    if _label_pins_one_relative(own_text, attribute_text):
        return False
    context = set()
    for text in (own_text, attribute_text, row_text, section_text, relation_text):
        context |= _people_in_text(text)
    relatives = context & _RELATIVE_ROLES
    if "applicant" in context and relatives:
        return True
    if len(relatives) > 1 and not _label_pins_one_relative(own_text, attribute_text):
        return True
    return False


def _name_piece(tokens):
    for token in tokens:
        if token in _PIECE_WORDS:
            return _PIECE_WORDS[token]
    return ""


def name_piece_of(field):
    """Which part of a saved name this box asks for, from its own words."""
    if isinstance(field, str):
        return _name_piece(_tokens(field))
    if not isinstance(field, dict):
        return ""
    # Prefer exact portal id tokens (fname/lname/swdfName) over shared labels
    # like "First Name" that appear on both applicant and relation rows.
    for attr in ("id", "name"):
        raw = re.sub(r"[^a-z0-9]", "", str(field.get(attr) or "").casefold())
        if not raw:
            continue
        portal_pieces = {
            "fname": "first",
            "firstname": "first",
            "mname": "middle",
            "middlename": "middle",
            "lname": "last",
            "lastname": "last",
            "fullname": "full",
            "newfullname": "full",
            "swdfname": "first",
            "swdlname": "last",
            "swdmmname": "middle",
            "swdmname": "full",
            "swdmfname": "first",
            "swdmlname": "last",
        }
        if raw in portal_pieces:
            return portal_pieces[raw]
        # swdfName / swdlName style: ends with fname/lname/mname.
        for suffix, piece in (("fname", "first"), ("lname", "last"), ("mname", "middle")):
            if raw.endswith(suffix) and raw != suffix:
                return piece
    own = " ".join(str(field.get(key) or "") for key in ("label", "placeholder", "aria_label", "id", "name"))
    return _name_piece(_tokens(own))


def is_person_choice(value):
    """True when a relation option names one person in any accepted spelling."""
    people = _people(_tokens(value))
    return len(people & {"father", "mother", "guardian", "spouse"}) == 1 and "applicant" not in people


def person_caption(value):
    """True when a row or section caption names a person or relation."""
    tokens = _tokens(value)
    if _hit(tokens, _UNSETTLED):
        return True
    return bool(_people(tokens) & {"father", "mother", "guardian", "spouse", "applicant"})


def _zone(field, keys):
    if not isinstance(field, dict):
        return ""
    return " ".join(str(field.get(key) or "") for key in keys)


def _clean(tokens, allowed):
    if not tokens:
        return False
    return all(
        token in allowed or token in _FILLERS or token.isdigit()
        for token in tokens
    )


def _explicit_people(tokens):
    """People named by a short label, not by a sentence that merely mentions them."""
    found = set()
    joined = " ".join(tokens)
    if re.search(r"(?:^| )s o(?: |$)", joined):
        found.add("father")
    if re.search(r"(?:^| )d o(?: |$)", joined):
        found.add("mother")
    if re.search(r"(?:^| )w o(?: |$)", joined):
        found.add("spouse")
    allowed = (
        _NAME_WORDS | set(_PIECE_WORDS) | _APPLICANT | _FATHER | _MOTHER
        | _GUARDIAN | _SPOUSE | _REPRESENTATIVE | _UNSETTLED
    )
    if not _clean(tokens, allowed):
        return found
    return found | _people(tokens)


def _saved(profile, key):
    if not isinstance(profile, dict):
        return None
    value = str(profile.get(key) or "").strip()
    return value or ""


def _document_confirms(documents, doc_type, profile_id):
    if documents is None:
        return True
    for item in documents:
        if not isinstance(item, dict):
            continue
        if str(item.get("doc_type") or "").strip().lower() != doc_type:
            continue
        if "verified" in item and not item.get("verified"):
            continue
        owner = item.get("profile_id")
        if profile_id is not None and owner is not None and owner != profile_id:
            continue
        return True
    return False


def _person_key(person):
    return {
        "applicant": "name",
        "father": "father_name",
        "mother": "mother_name",
        "guardian": "guardian_name",
        "representative": "representative_name",
    }.get(person, "")


def understand_field(field, model_hint=None, profile=None, documents=None):
    """Read one box. Return a decision both filling pipelines can share.

    ``decides`` means this box is one of the sensitive questions. An empty
    ``profile_key`` then means the value stays blank and ``reason`` says why.
    A model hint cannot create a person, date, address kind, category, or
    identity number that the box itself does not confirm.
    """
    if not isinstance(field, dict):
        return _empty("the field could not be read")
    # Portal control ids that Indian LL / Sarathi pages use without a readable label.
    portal_id = re.sub(r"[^a-z0-9]", "", str(field.get("id") or field.get("name") or "").casefold())
    if portal_id.startswith("gender") or portal_id in {"sex", "sex1", "sex2", "sex3"}:
        return _decision("choice", "gender")
    # Relation name boxes share "First Name"/"Last Name" labels with the
    # applicant row — id prefix swd*/rel* must force father_name, never name.
    if portal_id.startswith("swd") or portal_id.startswith("relname") or portal_id in {
        "swdfname", "swdlname", "swdmmname", "swdmname", "swdmfname", "swdmlname",
    }:
        if portal_id == "relationtype":
            pass
        else:
            piece_rel = name_piece_of(field) or ""
            return _decision(
                "person_name",
                "father_name",
                person="father",
                name_piece=piece_rel,
                reason="sarathi_relation_name_id",
            )
    portal_aliases = {
        "swdmname": ("person_name", "father_name", "father"),
        "swdfname": ("person_name", "father_name", "father"),
        "swdlname": ("person_name", "father_name", "father"),
        "swdmmname": ("person_name", "father_name", "father"),
        "swdmfname": ("person_name", "father_name", "father"),
        "swdmlname": ("person_name", "father_name", "father"),
        "dateofbirth": ("date", "dob", "applicant"),
        "placeofbirth": ("place", "district", ""),
        "age": ("date", "dob", "applicant"),
        "preshouseno": ("address", "address", ""),
        "presstreet": ("address", "address", ""),
        "preslocation": ("address", "address", ""),
        "permhouseno": ("address", "address", ""),
        "permstreet": ("address", "address", ""),
        "permlocation": ("address", "address", ""),
        "presdistrict": ("place", "district", ""),
        "permdistrict": ("place", "district", ""),
        "pressubdistrict": ("place", "district", ""),
        "permsubdistrict": ("place", "district", ""),
        "presstate": ("place", "state", ""),
        "permstate": ("place", "state", ""),
        "licencefromstate": ("place", "state", ""),
        "prespincode": ("place", "pincode", ""),
        "permpincode": ("place", "pincode", ""),
        "pincode": ("place", "pincode", ""),
        "pincode1": ("place", "pincode", ""),
        "newfullname": ("person_name", "name", "applicant"),
        "fname": ("person_name", "name", "applicant"),
        "mname": ("person_name", "name", "applicant"),
        "lname": ("person_name", "name", "applicant"),
        "mobilenumber": ("contact", "mobile", ""),
        "altmobilenumber": ("contact", "mobile", ""),
        "applmobileno": ("contact", "mobile", ""),
        "relationtype": ("choice", "father_name", "father"),
    }
    # RTO / vehicle / alternate-licence / free-text marks: never invent.
    if portal_id in {
        "licencefromrto",
        "rto",
        "rtooffice",
        "rtoflag",
        "ekycrtoflag",
        "eduqual",
        "qualification",
        "dldateofbirth",
        "lldateofbirth",
        "entercdlnumber",
        "enterllnumber",
        "dlno",
        "llno",
        "reflicencenumber",
        "identificationmarks1",
        "identificationmarks2",
        "idmark1",
        "idmark2",
        "bloodgroup",
    }:
        return _empty("no verified profile key for this portal control")
    if portal_id in portal_aliases:
        concept, key, person = portal_aliases[portal_id]
        if portal_id == "relationtype":
            # Relation dropdown: prefer Father when father_name is saved.
            if isinstance(profile, dict) and _saved(profile, "father_name"):
                return _decision("choice", "father_name", person="father", reason="relation_father")
            return _empty("the relation was not chosen")
        piece_early = name_piece_of(field)
        return _decision(concept, key, person=person or "", name_piece=piece_early)
    own_text = _zone(field, ("label", "placeholder", "aria_label"))
    attribute_text = _zone(field, ("id", "name"))
    row_text = _zone(field, ("group", "row"))
    section_text = _zone(field, ("legend", "section"))
    relation_text = _zone(field, ("relation",))
    own = _tokens(own_text)
    attributes = _tokens(attribute_text)
    row = _tokens(row_text)
    section = _tokens(section_text)
    relation = _tokens(relation_text)
    combined = own + attributes + row + section + relation
    piece = _name_piece(own or attributes)
    own_people = _explicit_people(own)
    attribute_people = _explicit_people(attributes)
    row_people = _explicit_people(row)
    section_people = _explicit_people(section)
    relation_people = _people(relation) & {"father", "mother", "guardian", "spouse"}
    name_tokens = _NAME_WORDS | set(_PIECE_WORDS)
    name_allowed = name_tokens | _APPLICANT | _FATHER | _MOTHER | _GUARDIAN | _SPOUSE | _REPRESENTATIVE
    name_field = (
        (_clean(own, name_allowed) and (_hit(own, name_tokens) or bool(_name_piece(own))))
        or (_clean(attributes, name_allowed) and (_hit(attributes, name_tokens) or bool(_name_piece(attributes))))
    )
    relative_only = (
        not name_field
        and _clean(own or attributes, name_allowed)
        and len((own_people | attribute_people) & {"father", "mother", "guardian", "spouse"}) == 1
    )
    if relative_only:
        name_field = True
    hint = str(model_hint or "").strip()

    def reject_hint(reason):
        if hint in _SENSITIVE_KEYS:
            decision = _decision("model", reason=reason, ambiguous=True, match_confidence="low")
            decision["analyzer_purpose"] = ""
            return decision
        return None

    if _hit(combined, _stem_set("otp", "captcha", "password", "pasword")):
        return _empty()
    if str(field.get("type") or "").lower() == "checkbox" and _hit(
        own, _stem_set("agree", "agreement", "consent", "terms", "declaration")
    ):
        return _decision(
            "choice",
            reason="consent was not confirmed",
            ambiguous=True,
        )
    preference = _contact_preference(field, profile)
    if preference is not None:
        return preference

    pan_text = own_text + " " + attribute_text
    pan_phrase = "permanent acount number" in transliterate(pan_text) or "पैन" in pan_text
    if _hit(own, _PAN) or _hit(attributes, _PAN) or pan_phrase:
        if not _document_confirms(documents, "pan", field.get("profile_id")):
            return _decision(
                "identity_number",
                reason="no verified document owned by this profile confirms the PAN",
                ambiguous=True,
                match_confidence="low",
            )
        if profile is not None and not _saved(profile, "pan_number"):
            return _decision(
                "identity_number",
                reason="the saved profile has no PAN",
                ambiguous=True,
                match_confidence="low",
            )
        return _decision("identity_number", "pan_number", person="", name_piece=piece)

    if _hit(own, _AADHAAR) or _hit(attributes, _AADHAAR):
        asks_for_name = _hit(own, _NAME_WORDS) and not _hit(
            own, _stem_set("number", "num", "nambar", "no")
        )
        if asks_for_name:
            if isinstance(profile, dict) and _saved(profile, "aadhaar_name"):
                return _decision(
                    "person_name", "aadhaar_name", person="applicant", name_piece=piece
                )
            return _decision(
                "person_name",
                reason="the name on the identity document was not saved separately from the number",
                ambiguous=True,
                person="applicant",
                name_piece=piece,
            )
        if not _document_confirms(documents, "aadhaar", field.get("profile_id")):
            return _decision(
                "identity_number",
                reason="no verified document owned by this profile confirms the Aadhaar number",
                ambiguous=True,
                match_confidence="low",
            )
        if profile is not None and not _saved(profile, "aadhaar_number"):
            return _decision(
                "identity_number",
                reason="the saved profile has no Aadhaar number",
                ambiguous=True,
                match_confidence="low",
            )
        return _decision("identity_number", "aadhaar_number")

    generic_id = (
        _hit(own, _GENERIC_ID)
        or (_hit(own, _stem_set("id")) and _hit(own, _stem_set("number", "num", "nambar", "nanbar")))
        or (_hit(own, _stem_set("pahacan", "pehchan")) and _hit(own, _stem_set("sanky", "sankhya", "number", "nanbar")))
    )
    if generic_id and _clean(own, _GENERIC_ID | _stem_set("id", "number", "num", "nambar", "nanbar", "sanky", "sankhya", "pahacan")):
        return _decision(
            "identity_number",
            reason="the identity document was not named, so the number was not guessed",
            ambiguous=True,
            match_confidence="low",
        )

    relatives = set()
    for people in (own_people, attribute_people, row_people, section_people):
        relatives |= people & _RELATIVE_ROLES
    relatives |= _relative_roles_in_text(own_text, attribute_text, row_text, section_text)
    relatives |= relation_people
    if len(relatives) > 1 or (relatives and _hit(own + row + section, _UNSETTLED) and not relation_people):
        rejected = reject_hint("more than one person is named, so none was chosen")
        return rejected or _decision(
            "person_name",
            reason="more than one person is named, so none was chosen",
            ambiguous=True,
            name_piece=piece,
        )
    if "spouse" in relatives and name_field:
        return _decision(
            "person_name",
            reason="a spouse was named, so the applicant was not used",
            ambiguous=True,
            person="spouse",
            name_piece=piece,
            match_confidence="blocked",
        )
    if _hit(own + row + relation, _UNSETTLED) and not relatives and name_field:
        rejected = reject_hint("the relation was not chosen")
        return rejected or _decision(
            "person_name",
            reason="the relation was not chosen",
            ambiguous=True,
            name_piece=piece,
        )

    # "Full Name as per Records" on LL / identity forms is the relative's name
    # once Relation is chosen — never default to the applicant.
    # Do not require name_field: "records" is outside the name-token allowlist.
    records_name = (
        (_hit(own, _NAME_WORDS) or _hit(own, set(_PIECE_WORDS)))
        and (
            _hit(own, _stem_set("record", "records"))
            or "as per record" in transliterate(own_text)
            or "name as per" in transliterate(own_text)
        )
    )
    if records_name:
        if len(relatives) == 1:
            person = next(iter(relatives))
            return _decision(
                "person_name",
                _person_key(person),
                person=person,
                name_piece=piece or "full",
                reason="name_as_per_records_relative",
            )
        if relation_people:
            person = next(iter(relation_people))
            return _decision(
                "person_name",
                _person_key(person),
                person=person,
                name_piece=piece or "full",
                reason="name_as_per_records_relative",
            )
        return _decision(
            "person_name",
            reason="relation name as per records needs a chosen relation",
            ambiguous=True,
            name_piece=piece or "full",
        )

    if name_field and _applicant_and_relative_conflict(
        own_text, attribute_text, row_text, section_text, relation_text
    ):
        rejected = reject_hint("both the applicant and a relative were named")
        return rejected or _decision(
            "person_name",
            reason="both the applicant and a relative were named",
            ambiguous=True,
            name_piece=piece,
        )

    person = ""
    named_people = own_people | attribute_people | row_people | section_people | relation_people
    context_people = set()
    for text in (own_text, attribute_text, row_text, section_text):
        context_people |= _people_in_text(text)
    context_people |= relation_people
    context_relatives = context_people & _RELATIVE_ROLES
    if len(relatives) == 1 and name_field:
        person = next(iter(relatives))
    elif name_field and "applicant" in named_people:
        person = "applicant"
    elif name_field and len(context_relatives) == 1 and "applicant" not in context_people:
        person = next(iter(context_relatives))
    elif name_field and not context_relatives:
        person = "applicant"
    elif name_field and context_relatives:
        rejected = reject_hint("the person for this name was not clear from context")
        return rejected or _decision(
            "person_name",
            reason="the person for this name was not clear from context",
            ambiguous=True,
            name_piece=piece,
        )

    if person:
        key = _person_key(person)
        if person == "representative":
            saved = _saved(profile, "representative_name") if isinstance(profile, dict) else ""
            if not saved:
                return _decision(
                    "person_name",
                    reason="a representative was named, so the applicant was not used",
                    ambiguous=True,
                    person="representative",
                    name_piece=piece,
                )
            return _decision(
                "person_name",
                "representative_name",
                person="representative",
                name_piece=piece,
            )
        if person == "guardian" and isinstance(profile, dict):
            guardian = _saved(profile, "guardian_name")
            applicant = _saved(profile, "name")
            if not guardian:
                return _decision(
                    "person_name",
                    reason="the saved profile has no separate guardian",
                    ambiguous=True,
                    person="guardian",
                    name_piece=piece,
                )
            if applicant and guardian.casefold() == applicant.casefold():
                return _decision(
                    "person_name",
                    reason="the guardian is the same person as the applicant",
                    ambiguous=True,
                    person="guardian",
                    name_piece=piece,
                    match_confidence="blocked",
                )
        return _decision("person_name", key, person=person, name_piece=piece)

    birth = _hit(combined, _BIRTH) or "date of birth" in transliterate(own_text + " " + row_text + " " + section_text)
    date_like = _hit(own, _DATE) or _hit(attributes, _DATE | _BIRTH)
    mentioned = _people(own) | _people(attributes) | _people(row) | _people(section) | relation_people
    other_person = mentioned & {"father", "mother", "guardian", "spouse", "representative"}
    if birth and date_like and not other_person:
        if _clean(own or attributes, _BIRTH | _DATE | _APPLICANT | _DATE_EXTRA) or _hit(attributes, _stem_set("dob")):
            return _decision("dob", "dob", name_piece=piece)
    if birth and other_person:
        return _decision(
            "dob",
            reason="another person's date of birth was not guessed from the applicant",
            ambiguous=True,
            match_confidence="low",
        )
    if date_like and not birth and _clean(own, _DATE):
        rejected = reject_hint("a date alone was not treated as the date of birth")
        return rejected or _decision(
            "dob",
            reason="a date alone was not treated as the date of birth",
            ambiguous=True,
            match_confidence="low",
        )

    label_address = own if own else attributes
    if _hit(label_address, _ADDRESS) and not _hit(label_address, _stem_set("email", "mail")):
        permanent = _hit(combined, _PERMANENT)
        correspondence = _hit(combined, _CORRESPONDENCE)
        office = _hit(combined, _stem_set("office"))
        residence = _hit(combined, _stem_set("residence", "residential"))
        if office and not _hit(label_address, _stem_set("status")):
            if residence:
                return _decision(
                    "address",
                    reason="residence and office were both named",
                    ambiguous=True,
                    match_confidence="low",
                )
            if isinstance(profile, dict) and _saved(profile, "office_address"):
                return _decision("address", "office_address", address_kind="office", name_piece=piece)
            return _decision(
                "address",
                reason="an office address was not saved separately",
                ambiguous=True,
                address_kind="office",
                match_confidence="low",
            )
        if residence and not _hit(label_address, _stem_set("status")):
            if isinstance(profile, dict) and _saved(profile, "residence_address"):
                return _decision(
                    "address", "residence_address", address_kind="residence", name_piece=piece
                )
        if permanent and correspondence:
            return _decision(
                "address",
                reason="permanent and correspondence were both named",
                ambiguous=True,
                match_confidence="low",
            )
        if permanent or correspondence:
            kind = "permanent" if permanent else "correspondence"
            return _decision(
                "address",
                reason="the saved profile has one address, so permanent and correspondence were not guessed",
                ambiguous=True,
                address_kind=kind,
                match_confidence="low",
            )
        if _clean(label_address, _ADDRESS | _ADDRESS_EXTRA | _CURRENT):
            return _decision("address", "address", address_kind="", name_piece=piece)

    category_zone = own if own else attributes
    if (_hit(own, _CATEGORY) or _hit(attributes, _CATEGORY)) and _clean(category_zone, _CATEGORY | _CATEGORY_WITH):
        return _decision("category", "category")

    if (_hit(own, _GENDER) and _clean(own, _GENDER)) or (
        _hit(attributes, _GENDER) and _clean(attributes, _GENDER)
    ):
        return _decision("choice", "gender")

    state_zone = own if own else attributes
    state_hit = _hit(state_zone, _STATE)
    district_hit = _hit(state_zone, _DISTRICT)
    if state_hit and district_hit:
        return _decision(
            "place",
            reason="state and district were both named, so neither was chosen",
            ambiguous=True,
            match_confidence="low",
        )
    if state_hit and _clean(state_zone, _STATE):
        return _decision("place", "state")
    if district_hit and _clean(state_zone, _DISTRICT):
        return _decision("place", "district")

    if _postal_code(own) and not _hit(own, _ADDRESS):
        if isinstance(profile, dict) and _saved(profile, "pincode"):
            return _decision("place", "pincode")
        return _decision("place", "pincode", reason="the postal code was not saved")

    if _hit(own, _stem_set("mobile", "phone")) and not _hit(own, _stem_set("country", "code", "landline")):
        # Keep profile_key when unsaved so observation summaries can name the
        # field; filling still skips until a value exists (never invent).
        if isinstance(profile, dict) and _saved(profile, "mobile"):
            return _decision("contact", "mobile")
        return _decision(
            "contact",
            "mobile",
            reason="the mobile number was not saved",
        )
    field_type = str(field.get("type") or field.get("kind") or "").lower()
    placeholder = str(field.get("placeholder") or "")
    id_name = f"{field.get('id') or ''} {field.get('name') or ''}".lower()
    emailish_placeholder = "@" in placeholder and "." in placeholder.split("@")[-1]
    email_attr = "email" in id_name or re.search(r"(?:^|[^a-z])mail(?:[^a-z]|$)", id_name)
    email_box = (
        field_type == "email"
        or bool(email_attr)
        or emailish_placeholder
        or (_hit(own, _stem_set("email", "mail")) and not _hit(own, _stem_set("office", "representative")))
    )
    if (
        email_box
        and field_type != "radio"
        and not _hit(own + attributes, _stem_set("office", "representative"))
    ):
        # Keep profile_key even when unsaved — same pattern as pincode — so
        # page intelligence can name the field without inventing a value.
        if isinstance(profile, dict) and _saved(profile, "email"):
            return _decision("contact", "email")
        return _decision(
            "contact",
            "email",
            reason="the email was not saved",
        )
    if _hit(own, _stem_set("country")) and _hit(own, _stem_set("code")) and not _hit(
        own, _stem_set("mobile", "phone", "pin")
    ):
        if isinstance(profile, dict) and _saved(profile, "mobile_country_code"):
            return _decision("contact", "mobile_country_code")
        return _decision(
            "contact",
            reason="the country code was not saved separately",
            ambiguous=True,
            match_confidence="low",
        )
    if _hit(own, _stem_set("status")) and _hit(own, _stem_set("residential", "residence")):
        if isinstance(profile, dict) and _saved(profile, "residence_status"):
            return _decision("choice", "residence_status")
        return _decision(
            "choice",
            reason="the residence status was not saved",
            ambiguous=True,
            match_confidence="low",
        )

    if hint in _SENSITIVE_KEYS and not _hint_mentioned(hint, combined):
        decision = _decision(
            "model",
            reason="the box did not confirm that saved fact",
            ambiguous=True,
            match_confidence="low",
        )
        decision["analyzer_purpose"] = ""
        return decision
    # Non-sensitive keys (email, mobile, state, …) may come from a validated
    # AI hint when the deterministic reader did not map the box. Sensitive
    # person/date/address/identity keys still require box confirmation above.
    if hint and hint not in _SENSITIVE_KEYS:
        from app.profile import PROFILE_FIELDS

        if hint in PROFILE_FIELDS:
            return _decision(
                "model",
                hint,
                reason="validated_model_hint",
                match_confidence="medium",
            )
    return _empty()


def both_places_present(fields):
    """True when the page asks for a residence address and an office address."""
    office = False
    residence = False
    for field in fields or []:
        if not isinstance(field, dict):
            continue
        text = " ".join(
            str(field.get(key) or "") for key in ("label", "legend", "group", "section")
        ).lower()
        if "status" in text or "address" not in text:
            continue
        if "office" in text:
            office = True
        if "residence" in text or "residential" in text:
            residence = True
    return office and residence


def _hint_mentioned(hint, tokens):
    """Whether the box actually says the fact a model suggested."""
    if hint == "name":
        if _people(tokens) & _RELATIVE_ROLES:
            return False
        latin = transliterate(" ".join(tokens))
        if re.search(
            r"name\s+of\s+(father|mother|guardian|spouse|husband|wife|parent)",
            latin,
        ):
            return False
        if _hit(tokens, _stem_set("record", "records")) and (
            _hit(tokens, _NAME_WORDS) or bool(_name_piece(tokens))
        ):
            return False
        return _hit(tokens, _NAME_WORDS | _APPLICANT) or bool(_name_piece(tokens))
    if hint == "father_name":
        return _hit(tokens, _FATHER)
    if hint == "mother_name":
        return _hit(tokens, _MOTHER)
    if hint == "guardian_name":
        return _hit(tokens, _GUARDIAN)
    if hint == "dob":
        return _hit(tokens, _BIRTH | _DATE)
    if hint == "address":
        return _hit(tokens, _ADDRESS | _PERMANENT | _CORRESPONDENCE)
    if hint == "category":
        return _hit(tokens, _CATEGORY)
    if hint in {"pan_number", "aadhaar_number"}:
        stems = _PAN if hint == "pan_number" else _AADHAAR
        return _hit(tokens, stems)
    return False
