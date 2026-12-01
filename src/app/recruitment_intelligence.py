"""Turn a public recruitment notice into cited rules.

A rule is kept only when its supporting words appear on a numbered page.
A model may point at those words. It cannot create a rule from outside the
page, and a profile is never included in that request. SSC and RRB use this
same reader. The existing eligibility function makes the comparison.
"""

import json
import re
from datetime import date

from app.eligibility import assess_eligibility
from app.profile_document_verification import (
    CRITICAL_FIELDS,
    STATUS_MISMATCH,
    STATUS_UNREADABLE,
    _confidence_is_low,
    _extracted_payload,
    compare_document,
)


_DATE = re.compile(r"\b(\d{2})[.](\d{2})[.](\d{4})\b")
_AGE = re.compile(r"\b(\d{1,2})\s+to\s+(\d{1,2})\s+years?\b", re.IGNORECASE)
_AS_ON = re.compile(r"\bas on\s+(\d{2}[.]\d{2}[.]\d{4})\b", re.IGNORECASE)
_RELAXATION = re.compile(
    r"\b("
    r"OBC\s*[- ]\s*Non\s*Creamy\s*Layer(?:\s*\(\s*NCL\s*\))?|"
    r"OBC\s*\(\s*NCL\s*\)|"
    r"OBC\s*[- ]?\s*NCL|"
    r"OBC\s*Non\s*Creamy\s*Layer|"
    r"SC\s*/\s*ST|PwBD|Ex-servicemen|SC|ST|OBC"
    r")\b"
    r"[^\n]{0,40}?(\d+)\s+years?\b",
    re.IGNORECASE,
)
_LEVEL = re.compile(
    r"\b(10\s*\+\s*2|senior secondary|class\s*xii|class\s*12|class\s*x|class\s*10|10th|12th|matriculation|diploma|graduate|postgraduate)\b",
    re.IGNORECASE,
)
_POST_LINE = re.compile(
    r"^(?P<post>[A-Za-z][A-Za-z0-9 /()-]{2,80}?):\s*(?P<requirement>.+)$"
)
_CEN = re.compile(r"\bCEN\s*(?:No\.?\s*)?(\d{2}/\d{4})\b", re.IGNORECASE)
_MONEY = re.compile(r"(?:Rs\.?|₹)\s*(\d{1,3}(?:,\d{2,3})+|\d{2,6})")
_DOCUMENT_SIGNAL = re.compile(
    r"\b(?:required|submit(?:ted)?|furnish|enclose|upload|attach|prescribed|valid)\b",
    re.IGNORECASE,
)
_EXPERIENCE = re.compile(
    r"(?:minimum\s+)?experience\s+of\s+(\d+)\s+years?|(\d+)\s+years?(?:\s+of)?\s+experience",
    re.IGNORECASE,
)
_INCOME = re.compile(
    r"annual\s+family\s+income[\s\S]{0,80}?Rs\.?\s*(\d+(?:\.\d+)?)\s*(lakh|crore)?",
    re.IGNORECASE,
)


def _fee_amounts(text):
    amounts = []
    for token in _MONEY.findall(text or ""):
        amount = int(token.replace(",", ""))
        if amount < 10000:
            amounts.append(amount)
    return amounts


def _iso(token):
    match = _DATE.search(token or "")
    if not match:
        return ""
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def _labeled_date(text, label):
    match = re.search(
        label + r"[^\n]{0,180}?(\d{2}[.]\d{2}[.]\d{4})",
        text or "",
        re.IGNORECASE,
    )
    return _iso(match.group(1)) if match else ""


def _evidence(page, section, text, confidence):
    return {
        "source": "",
        "page": page,
        "section": section,
        "text": text,
        "confidence": confidence,
        "verification": "source_backed",
    }


def _find(pages, pattern):
    found = []
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            match = pattern.search(text)
            if match:
                found.append((page, block, match, text))
    return found


def _rule(field, value, page, block, quote, confidence="high"):
    return {
        "field": field,
        "value": value,
        "evidence": _evidence(
            page.get("page"),
            block.get("section") or "",
            quote,
            confidence,
        ),
    }


def _quote_on_page(pages, page_number, quote):
    wanted = " ".join(str(quote or "").split())
    if not wanted:
        return None
    for page in pages or []:
        if page.get("page") != page_number:
            continue
        body = " ".join(str(page.get("text") or "").split())
        if wanted in body:
            return page
    return None


def _levels(text):
    found = []
    for match in _LEVEL.finditer(text or ""):
        word = " ".join(match.group(1).casefold().split())
        if word in {"matriculation", "class x", "class 10"}:
            level = "10th"
        elif word in {"class xii", "class 12", "10+2", "10 + 2", "senior secondary"}:
            level = "12th"
        else:
            level = word
        if level not in found:
            found.append(level)
    return found


def _age_role(text):
    """A validity choice is not an application age cutoff.

    Passport text can say a minor between 15 and 18 may choose a 10-year
    validity. That range is an option. An age limit still needs its own
    cut-off date before it can decide eligibility.
    """
    if re.search(
        r"validity|valid till|can apply either|wish to get",
        text or "",
        re.IGNORECASE,
    ):
        return "option"
    return "limit"


def _states_education_requirement(text):
    """A category description is not an application education rule.

    "persons having matriculation and above" names a document class.
    A rule has to say the applicant must, should, or is required to hold it,
    or it has to state the level without that category wording.
    """
    if re.search(r"persons having|and above", text or "", re.IGNORECASE):
        return bool(re.search(r"\b(?:must|should|required|eligible)\b", text or "", re.IGNORECASE))
    return True


def _relaxation_label(token):
    text = " ".join(token.split())
    folded = text.casefold().replace("-", " ")
    if "sc" in folded and "st" in folded and "/" in token:
        return ["SC", "ST"]
    if "ncl" in folded or "non creamy" in folded:
        return ["OBC-NCL"]
    if folded == "obc":
        return ["OBC"]
    if folded == "sc":
        return ["SC"]
    if folded == "st":
        return ["ST"]
    if "pwbd" in folded:
        return ["PwBD"]
    if "ex-serv" in folded or "ex serv" in folded:
        return ["Ex-servicemen"]
    return []


def _carry_table_sections(pages):
    """Keep a table's heading when the table continues on the next page."""
    heading = ""
    for page in pages or []:
        for block in page.get("blocks") or []:
            kind = block.get("kind")
            if kind in {"heading", "annexure"}:
                heading = str(block.get("text") or "")
            elif kind == "table" and heading and not str(block.get("section") or "").strip():
                block["section"] = heading


def _plain(text):
    """Turn extraction control characters into spaces. The words stay as read."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", str(text or ""))


def _clean_pages(pages):
    cleaned = []
    for page in pages or []:
        blocks = []
        for block in page.get("blocks") or []:
            item = dict(block)
            item["text"] = _plain(item.get("text"))
            blocks.append(item)
        cleaned.append({
            "page": page.get("page"),
            "text": _plain(page.get("text")),
            "blocks": blocks,
            "quality": page.get("quality"),
        })
    return cleaned


def understand_pages(pages, source="", model=None):
    """Read rules that the pages themselves state."""
    pages = _clean_pages(pages)
    _carry_table_sections(pages)
    notice = {
        "source": source,
        "board": "",
        "recruitment_id": "",
        "posts": [],
        "application_open": None,
        "application_close": None,
        "age": None,
        "relaxations": [],
        "qualifications": [],
        "post_qualifications": [],
        "documents": [],
        "photo": None,
        "signature": None,
        "fees": [],
        "instructions": [],
        "declarations": [],
        "rules": [],
        "clarifications": [],
        "annexure_missing": False,
        "model": {"used": False, "accepted": 0, "rejected": ""},
    }
    board_hits = []
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            folded = text.casefold()
            if "railway recruitment board" in folded:
                board_hits.append("rrb")
            if "staff selection commission" in folded:
                board_hits.append("ssc")
            if re.search(r"\bannexure\b", text, re.IGNORECASE):
                notice["rules"].append(_rule("annexure", text, page, block, text))
            if re.search(r"\bdeclar", text, re.IGNORECASE):
                item = _rule("declaration", text, page, block, text)
                notice["declarations"].append(item)
                notice["rules"].append(item)
            if re.search(r"\binstruction", text, re.IGNORECASE) or re.match(r"^\d+\)", text):
                item = _rule("instruction", text, page, block, text)
                notice["instructions"].append(item)
    distinct = sorted(set(board_hits))
    if len(distinct) == 1:
        notice["board"] = distinct[0]
    elif len(distinct) > 1:
        notice["clarifications"].append({
            "field": "board",
            "reason": "The pages name more than one recruitment board.",
        })
    for page, block, match, text in _find(pages, _CEN):
        notice["recruitment_id"] = "CEN " + match.group(1)
        notice["rules"].append(_rule("recruitment_id", notice["recruitment_id"], page, block, match.group(0)))
        break
    for page, block, _match, text in _find(pages, re.compile(r"opening", re.IGNORECASE)):
        opened = _labeled_date(text, "opening")
        if opened:
            notice["application_open"] = _rule("application_open", opened, page, block, text)
            notice["rules"].append(notice["application_open"])
            break
    for page, block, _match, text in _find(pages, re.compile(r"closing", re.IGNORECASE)):
        closed = _labeled_date(text, "closing")
        if closed:
            notice["application_close"] = _rule("application_close", closed, page, block, text)
            notice["rules"].append(notice["application_close"])
            break
    for page, block, match, text in _find(pages, _AGE):
        as_on = _AS_ON.search(text)
        support = text
        if not as_on:
            blocks = page.get("blocks") or []
            position = next((index for index, item in enumerate(blocks) if item is block), -1)
            for neighbor in blocks[position + 1:position + 3]:
                found = _AS_ON.search(str(neighbor.get("text") or ""))
                if found:
                    as_on = found
                    support = text + " " + neighbor.get("text")
                    break
        if not as_on:
            if _age_role(text) == "option":
                item = _rule("applicant_condition", {
                    "kind": "age_option",
                    "minimum": int(match.group(1)),
                    "maximum": int(match.group(2)),
                }, page, block, text)
                notice["rules"].append(item)
                continue
            notice["clarifications"].append({
                "field": "age_cutoff",
                "reason": "An age range is present without its own cut-off date.",
                "page": page.get("page"),
                "text": text,
            })
            continue
        cutoff = _iso(as_on.group(1))
        if not cutoff:
            continue
        notice["age"] = _rule("age", {
            "minimum": int(match.group(1)),
            "maximum": int(match.group(2)),
            "cutoff": cutoff,
        }, page, block, support)
        notice["rules"].append(notice["age"])
        notice["clarifications"] = [
            entry for entry in notice["clarifications"]
            if entry.get("field") != "age_cutoff"
        ]
        break
    seen_relaxation = set()
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            for match in _RELAXATION.finditer(text):
                if re.search(r"of age|deduction|length of service|inclusive|maximum", text, re.IGNORECASE):
                    continue
                families = set()
                folded_line = text.casefold()
                if "obc" in folded_line:
                    families.add("obc")
                if re.search(r"\bsc\b|sc/", folded_line):
                    families.add("sc")
                if re.search(r"\bst\b|/st", folded_line):
                    families.add("st")
                if "pwbd" in folded_line or "benchmark" in folded_line:
                    families.add("pwbd")
                if "ex-serv" in folded_line or "ex serv" in folded_line:
                    families.add("ex")
                if not (len(families) == 1 or families <= {"sc", "st"}):
                    continue
                years = int(match.group(2))
                for label in _relaxation_label(match.group(1)):
                    key = (label, years, text)
                    if key in seen_relaxation:
                        continue
                    seen_relaxation.add(key)
                    item = _rule("age_relaxation", {"category": label, "years": years}, page, block, text)
                    notice["relaxations"].append(item)
                    notice["rules"].append(item)
    for page, block, _match, text in _find(pages, re.compile(r"qualification", re.IGNORECASE)):
        if re.search(r"not be accepted|should not apply|forfeit|certificate\s*/\s*diploma|diploma\s*/\s*degree", text, re.IGNORECASE):
            continue
        if re.search(r"annexure", text, re.IGNORECASE) and not _levels(text):
            notice["annexure_missing"] = True
            notice["clarifications"].append({
                "field": "qualification",
                "reason": "The qualification is deferred to an annexure that is not in these pages.",
                "page": page.get("page"),
                "text": text,
            })
            continue
        levels = _levels(text)
        if levels and _states_education_requirement(text):
            item = _rule("qualification", levels, page, block, text)
            notice["qualifications"].append(item)
            notice["rules"].append(item)
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            if not re.search(r"\b(?:passed|pass)\b", text, re.IGNORECASE):
                continue
            if not _states_education_requirement(text):
                continue
            levels = _levels(text)
            if not levels or any(item.get("value") == levels for item in notice["qualifications"]):
                continue
            item = _rule("qualification", levels, page, block, text)
            notice["qualifications"].append(item)
            notice["rules"].append(item)
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            if not re.search(
                r"program(?:me)?-specific eligibility|course-specific eligibility|program\s*/\s*course-specific",
                text,
                re.IGNORECASE,
            ):
                continue
            notice["clarifications"].append({
                "field": "qualification",
                "reason": "The notice says eligibility depends on the program, and those program rules are not stated as one explicit level.",
                "page": page.get("page"),
                "text": text,
            })
            break
        else:
            continue
        break
    for page, block, _match, text in _find(
        pages,
        re.compile(r"belonging to scs|\bsc students\b|scholarship for sc students", re.IGNORECASE),
    ):
        if notice.get("category_limit"):
            break
        item = _rule("category_limit", {"allowed": ["SC"]}, page, block, text)
        notice["category_limit"] = item
        notice["rules"].append(item)
        break
    for page, block, _match, text in _find(
        pages,
        re.compile(
            r"studies beyond\s+12(?:\s*th)?(?:\s*class)?|beyond\s+12\s*th|studies beyond class\s*xii",
            re.IGNORECASE,
        ),
    ):
        levels = ["12th"]
        if any(item.get("value") == levels for item in notice["qualifications"]):
            break
        item = _rule("qualification", levels, page, block, text)
        notice["qualifications"].append(item)
        notice["rules"].append(item)
        break
    for page, block, _match, text in _find(pages, re.compile(r"notified institutions", re.IGNORECASE)):
        notice["clarifications"].append({
            "field": "institution",
            "reason": "Eligibility depends on a notified-institution list that these pages do not state as one explicit rule.",
            "page": page.get("page"),
            "text": text,
        })
        break
    for page in pages or []:
        for block in page.get("blocks") or []:
            match = _POST_LINE.match(str(block.get("text") or ""))
            if not match:
                continue
            post = " ".join(match.group("post").split())
            requirement = match.group("requirement")
            if post.casefold() in {
                "phone", "email", "note", "date", "fee", "image", "file",
                "warning", "important", "http", "https", "pin", "column",
                "page", "section", "table", "serial", "tel", "fax",
            }:
                continue
            levels = _levels(requirement)
            if not levels:
                if re.search(r"qualification|annexure|\bITI\b", requirement, re.IGNORECASE):
                    notice["clarifications"].append({
                        "field": "post_qualification",
                        "reason": "The post states a requirement that is not an explicit education level.",
                        "page": page.get("page"),
                        "text": block.get("text"),
                    })
                continue
            item = _rule("post_qualification", {"post": post, "levels": levels}, page, block, requirement)
            notice["post_qualifications"].append(item)
            notice["rules"].append(item)
    for page, block, match, text in _find(pages, re.compile(r"certificate", re.IGNORECASE)):
        if not _DOCUMENT_SIGNAL.search(text):
            continue
        value = {"name": text, "doc_type": _document_type(text), "condition": _document_condition(text)}
        if re.search(r"\bvalid\b", text, re.IGNORECASE):
            value["valid_on"] = _iso(text)
        item = _rule("document", value, page, block, text)
        notice["documents"].append(item)
        notice["rules"].append(item)
    for page, block, match, text in _find(
        pages,
        re.compile(
            r"\b(?:address proof|proof of address|proof of residence|proof of date of birth|date of birth proof)\b",
            re.IGNORECASE,
        ),
    ):
        if not re.search(r"\b(?:attach|submit|furnish|enclose|produce|required)\b", text, re.IGNORECASE):
            continue
        found_types = []
        if re.search(r"address proof|proof of address|proof of residence", text, re.IGNORECASE):
            found_types.append("address")
        if re.search(r"proof of date of birth|date of birth proof", text, re.IGNORECASE):
            found_types.append("dob")
        for doc_type in found_types:
            item = _rule("document", {"name": text, "doc_type": doc_type, "required": True}, page, block, text)
            notice["documents"].append(item)
            notice["rules"].append(item)
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            if not re.match(
                r"^(?:B\.A\.|B\.Sc\.?|B\.Com\.?|B\.Tech\.?|M\.A\.|M\.Sc\.?|LL\.B\.?)",
                text,
                re.IGNORECASE,
            ):
                continue
            if len(text) > 90 or re.search(r"\bfee\b", text, re.IGNORECASE):
                continue
            item = _rule("course", {"name": text, "levels": _levels(text)}, page, block, text)
            notice["rules"].append(item)
    for page in pages or []:
        for block in page.get("blocks") or []:
            text = str(block.get("text") or "")
            levels = _levels(text)
            if not levels or len(text) > 240:
                continue
            if not re.search(r"\b(?:B\.A\.|B\.Sc|B\.Com|Bachelor of)\b", text, re.IGNORECASE):
                continue
            if not re.search(r"\b(?:passed|eligible|eligibility)\b", text, re.IGNORECASE):
                continue
            if any((item.get("value") or {}).get("name") == text for item in notice["rules"] if item.get("field") == "course"):
                continue
            item = _rule("course", {"name": text, "levels": levels}, page, block, text)
            notice["rules"].append(item)
    for page, block, _match, text in _find(pages, re.compile(r"\bfresh\b|re-?issue", re.IGNORECASE)):
        kinds = []
        if re.search(r"\bfresh\b", text, re.IGNORECASE):
            kinds.append("fresh")
        if re.search(r"re-?issue", text, re.IGNORECASE):
            kinds.append("reissue")
        if not kinds:
            continue
        item = _rule("application_type", {"kinds": kinds}, page, block, text)
        notice["rules"].append(item)
    if notice["annexure_missing"]:
        for page in pages or []:
            for block in page.get("blocks") or []:
                text = str(block.get("text") or "")
                if block.get("kind") == "annexure" and _levels(text):
                    notice["annexure_missing"] = False
                    item = _rule("qualification", _levels(text), page, block, text)
                    notice["qualifications"].append(item)
                    notice["rules"].append(item)
                    notice["clarifications"] = [
                        entry for entry in notice["clarifications"]
                        if entry.get("field") != "qualification"
                    ]
    for page in pages or []:
        blocks = page.get("blocks") or []
        for index, block in enumerate(blocks):
            text = str(block.get("text") or "")
            if not re.search(r"signature", text, re.IGNORECASE):
                continue
            nearby = " ".join(
                str(item.get("text") or "")
                for item in blocks[index:index + 10]
            )
            if "30" in nearby and "49" in nearby and re.search(r"\bkb\b", nearby, re.IGNORECASE):
                notice["signature"] = _rule("signature", {
                    "min_kb": 30,
                    "max_kb": 49,
                    "min_width": 140 if "140" in nearby else None,
                    "min_height": 60 if "60" in nearby else None,
                }, page, block, nearby)
                notice["rules"].append(notice["signature"])
                break
        if notice["signature"]:
            break
    for page, block, _match, text in _find(pages, re.compile(r"live (?:image|photo|photograph)", re.IGNORECASE)):
        if re.search(r"\d+\.\d+", text) and re.search(r"\b\d{1,3}\s*$", text) and not re.search(
            r"\b(?:upload|required|must|should)\b", text, re.IGNORECASE
        ):
            continue
        notice["photo"] = _rule("photo", {"capture": "live"}, page, block, text)
        notice["rules"].append(notice["photo"])
        break
    _read_photo_size(notice, pages)
    _read_fee_table(notice, pages)
    for page in pages or []:
        blocks = page.get("blocks") or []
        for block in blocks:
            text = str(block.get("text") or "")
            if not re.search(r"\bfee\b", text, re.IGNORECASE):
                continue
            if re.search(r"difference in\s+(?:the\s+)?(?:examination\s+)?fee", text, re.IGNORECASE):
                continue
            named_fee = re.findall(
                r"\bfee of\s*(?:Rs\.?|₹)\s*(\d{2,6})\b",
                text,
                re.IGNORECASE,
            )
            if named_fee:
                amounts = [int(item) for item in named_fee if int(item) < 10000]
            else:
                amounts = _fee_amounts(text)
            support = text
            if not amounts:
                position = blocks.index(block)
                if position + 1 < len(blocks):
                    follower = str(blocks[position + 1].get("text") or "")
                    if len(follower) <= 40:
                        amounts = _fee_amounts(follower)
                        if amounts:
                            support = text + " " + follower
            if not amounts:
                continue
            item = _rule("fee", {"amounts": amounts}, page, block, support)
            notice["fees"].append(item)
            notice["rules"].append(item)
    for page, block, match, text in _find(pages, re.compile(r"experience", re.IGNORECASE)):
        if re.search(r"deduction|length of service", text, re.IGNORECASE):
            continue
        found = _EXPERIENCE.search(text)
        if not found:
            continue
        years = int(next(group for group in found.groups() if group))
        notice["experience"] = _rule("experience", {"minimum_years": years}, page, block, text)
        notice["rules"].append(notice["experience"])
        break
    for page, block, match, text in _find(pages, _INCOME):
        amount = float(match.group(1))
        unit = (match.group(2) or "").casefold()
        support = text
        if not unit and re.search(r"\blakh\b", text, re.IGNORECASE):
            unit = "lakh"
        elif not unit and re.search(r"\bcrore\b", text, re.IGNORECASE):
            unit = "crore"
        if not unit:
            blocks = page.get("blocks") or []
            position = next((index for index, item in enumerate(blocks) if item is block), -1)
            if position >= 0 and position + 1 < len(blocks):
                follower = str(blocks[position + 1].get("text") or "")
                unit_match = re.match(r"\s*(lakh|crore)\b", follower, re.IGNORECASE)
                if unit_match:
                    unit = unit_match.group(1).casefold()
                    support = text + " " + follower
        if unit == "lakh":
            amount *= 100000
        elif unit == "crore":
            amount *= 10000000
        notice["income"] = _rule("income", {"maximum": int(amount)}, page, block, support)
        notice["rules"].append(notice["income"])
        break
    for rule in notice["rules"]:
        rule["evidence"]["source"] = source
    if model is not None:
        _apply_model(notice, pages, model)
    return notice


def _money_tokens(text):
    """Read Rs amounts in order. A broken figure stays empty instead of a guess."""
    found = []
    pattern = re.compile(
        r"Rs\.?\s*(?:(?P<clean>\d{1,3}(?:,\d{3})+)(?!\d)|(?P<dirty>\d[\d,\s]*\d))",
        re.IGNORECASE,
    )
    for match in pattern.finditer(text or ""):
        if match.group("clean"):
            found.append(int(match.group("clean").replace(",", "")))
        else:
            found.append(None)
    return found


def _read_photo_size(notice, pages):
    """A photograph size belongs to the page that states it."""
    for page in pages or []:
        blocks = page.get("blocks") or []
        for index, block in enumerate(blocks):
            window = " ".join(
                str(item.get("text") or "")
                for item in blocks[index:index + 2]
            )
            if not re.search(r"photograph", window, re.IGNORECASE):
                continue
            match = re.search(
                r"(\d+(?:\.\d+)?)\s*cm\s*length\s*x\s*(\d+(?:\.\d+)?)",
                window,
                re.IGNORECASE,
            )
            if not match:
                continue
            spec = {
                "length_cm": float(match.group(1)),
                "width_cm": float(match.group(2)),
            }
            if notice.get("photo"):
                notice["photo"]["value"].update(spec)
            else:
                notice["photo"] = _rule("photo", spec, page, block, window)
                notice["rules"].append(notice["photo"])
            return


def _read_fee_table(notice, pages):
    """Keep one fee row for each numbered service in a fee table.

    An amount is stored only when it is one uninterrupted figure. A spaced
    figure such as ``Rs.2, 500`` is marked partial and is not repaired.
    """
    for page in pages or []:
        blocks = page.get("blocks") or []
        collecting = False
        row = []
        row_block = None

        def flush():
            nonlocal row, row_block
            if not row:
                return
            text = " ".join(part for part in row if part)
            tokens = _money_tokens(text)
            if tokens:
                partial = any(item is None for item in tokens)
                value = {
                    "service": text,
                    "application_fee": tokens[0],
                    "partial": partial,
                }
                if len(tokens) > 1:
                    value["additional_fee"] = tokens[1]
                if not partial:
                    value["amounts"] = [item for item in tokens if isinstance(item, int)]
                item = _rule("fee", value, page, row_block or blocks[0], text)
                notice["fees"].append(item)
                notice["rules"].append(item)
            row = []
            row_block = None

        for block in blocks:
            text = str(block.get("text") or "")
            if re.search(r"table\s*-?\s*4\s*:\s*fee list", text, re.IGNORECASE):
                collecting = True
                continue
            if not collecting:
                continue
            if block.get("kind") == "heading" and not re.search(r"\bfee\b", text, re.IGNORECASE):
                flush()
                collecting = False
                continue
            if re.search(r"tatkaal fee is to be paid|rebate of\s+\d+\s*%", text, re.IGNORECASE):
                flush()
                collecting = False
                continue
            if re.match(r"\d{1,2}\.\s+\S", text):
                flush()
                row = [text]
                row_block = block
            elif row:
                row.append(text)
        flush()


def _document_condition(text):
    """A category-only sentence is not a document every applicant must hold."""
    if re.search(r"\bsc\s*/\s*st\b|\bsc or st\b", text or "", re.IGNORECASE):
        return "sc-st"
    if re.search(r"\bobc\b", text or "", re.IGNORECASE):
        return "obc"
    if re.search(r"employee ward|foreign student|foreign national", text or "", re.IGNORECASE):
        return "special"
    return ""


def _document_type(text):
    folded = text.casefold()
    if "photograph" in folded or re.search(r"\bphoto\b", folded):
        return "photo"
    if "signature" in folded:
        return "signature"
    if "caste" in folded or "category" in folded or "obc" in folded:
        return "category"
    if "matric" in folded or "10th" in folded:
        return "10th"
    if "income" in folded or "ews" in folded or "ebc" in folded:
        return "income"
    return "other"


def _apply_model(notice, pages, model):
    notice["model"]["used"] = True
    excerpt = []
    for page in pages or []:
        excerpt.append("PAGE {0}\n{1}".format(page.get("page"), page.get("text") or ""))
    prompt = (
        "Public notice text only. Quote a rule only if these exact words are on one page. "
        "Return JSON objects with field, page, and quote. Do not use any profile.\n\n"
        + "\n\n".join(excerpt)
    )
    if "profile" in prompt.casefold() and "do not use any profile" not in prompt.casefold():
        notice["model"]["rejected"] = "profile_in_prompt"
        return notice
    try:
        answer = model(prompt)
    except TimeoutError:
        notice["model"]["rejected"] = "timeout"
        notice["clarifications"].append({
            "field": "model",
            "reason": "The model did not answer in time. No model rule was accepted.",
        })
        return notice
    except (OSError, ValueError, TypeError):
        notice["model"]["rejected"] = "unavailable"
        notice["clarifications"].append({
            "field": "model",
            "reason": "The model was unavailable. No model rule was accepted.",
        })
        return notice
    text = answer
    if isinstance(answer, dict):
        if answer.get("available") is False:
            notice["model"]["rejected"] = str(answer.get("reason") or "unavailable")
            notice["clarifications"].append({
                "field": "model",
                "reason": "The model returned no usable reading.",
            })
            return notice
        text = answer.get("text")
    try:
        payload = json.loads(text) if isinstance(text, str) else text
    except (TypeError, json.JSONDecodeError):
        payload = None
    if not isinstance(payload, list):
        notice["model"]["rejected"] = "invalid"
        notice["clarifications"].append({
            "field": "model",
            "reason": "The model response was not a list of quoted rules.",
        })
        return notice
    for item in payload:
        if not isinstance(item, dict):
            notice["model"]["rejected"] = "invalid"
            continue
        page = _quote_on_page(pages, item.get("page"), item.get("quote"))
        if page is None:
            notice["clarifications"].append({
                "field": str(item.get("field") or "model"),
                "reason": "The model quote is not on the named page.",
            })
            continue
        notice["rules"].append({
            "field": "model_quote",
            "value": item.get("quote"),
            "evidence": _evidence(page.get("page"), "", " ".join(str(item.get("quote")).split()), "low"),
        })
        notice["rules"][-1]["evidence"]["source"] = notice["source"]
        notice["model"]["accepted"] += 1
    return notice


class RecruitmentDossier:
    """Keep every version of one recruitment. Later text does not erase earlier text."""

    def __init__(self):
        self.versions = []

    def add(self, notice, *, kind, published):
        if kind not in {
            "notification", "corrigendum", "revised_vacancy", "revised_dates",
            "updated_instructions", "original", "revision",
        }:
            raise ValueError("unknown recruitment document kind")
        if not isinstance(published, str) or not _iso_date(published):
            raise ValueError("publication date must be an ISO date")
        self.versions.append({
            "kind": kind,
            "published": published,
            "notice": notice,
        })
        return self

    def conflicts(self):
        grouped = {}
        for version in self.versions:
            for rule in (version.get("notice") or {}).get("rules") or []:
                identity = _identity(rule)
                if identity is None:
                    continue
                grouped.setdefault(identity, []).append({
                    "field": rule.get("field"),
                    "kind": version["kind"],
                    "published": version["published"],
                    "value": rule.get("value"),
                    "evidence": rule.get("evidence"),
                    "signature": _stable(rule.get("value")),
                })
        found = []
        for identity, items in grouped.items():
            signatures = {item["signature"] for item in items}
            if len(signatures) > 1:
                found.append({"field": identity[0], "versions": items})
        return found


def _iso_date(value):
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _stable(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _identity(rule):
    field = rule.get("field")
    value = rule.get("value")
    if field in {"instruction", "declaration", "annexure", "model_quote"}:
        return None
    if field == "age_relaxation" and isinstance(value, dict):
        return (field, value.get("category"))
    if field == "post_qualification" and isinstance(value, dict):
        return (field, str(value.get("post") or "").casefold())
    if field == "document" and isinstance(value, dict):
        return (field, value.get("doc_type"), value.get("name"))
    if field == "course" and isinstance(value, dict):
        return (field, value.get("name"))
    if field == "application_type" and isinstance(value, dict):
        return (field, tuple(value.get("kinds") or []))
    if field == "applicant_condition" and isinstance(value, dict):
        return (field, value.get("kind"), value.get("minimum"), value.get("maximum"))
    if field == "fee" and isinstance(value, dict) and value.get("service"):
        return (field, value.get("service"))
    return (field,)


def _merged_notice(dossier):
    ordered = sorted(dossier.versions, key=lambda item: item["published"])
    merged = {
        "source": ordered[0]["notice"].get("source", ""),
        "board": "",
        "recruitment_id": "",
        "age": None,
        "relaxations": [],
        "qualifications": [],
        "post_qualifications": [],
        "documents": [],
        "photo": None,
        "signature": None,
        "fees": [],
        "application_open": None,
        "application_close": None,
        "clarifications": [],
        "annexure_missing": False,
        "rules": [],
    }
    lists = {
        "relaxations", "qualifications", "post_qualifications", "documents",
        "fees", "clarifications", "rules",
    }
    for version in ordered:
        notice = version["notice"]
        for field, value in notice.items():
            if field in lists:
                for item in value or []:
                    if item not in merged[field]:
                        merged[field].append(item)
            elif merged.get(field) in ("", None) and value not in ("", None):
                merged[field] = value
        if notice.get("qualifications") or notice.get("post_qualifications"):
            merged["annexure_missing"] = False
        elif notice.get("annexure_missing"):
            merged["annexure_missing"] = True
    return merged


def evaluate_notice(notice, profile, *, post=""):
    """Compare a profile only when the notice states the rule."""
    if not isinstance(notice, dict) or not isinstance(profile, dict):
        return {"decision": "withheld", "reason": "notice or profile is missing", "eligibility": None}
    reasons = [
        item for item in (notice.get("clarifications") or [])
        if item.get("field") in {"qualification", "age_cutoff", "post_qualification", "board", "institution"}
    ]
    if notice.get("annexure_missing"):
        reasons.append({"field": "qualification", "reason": "The annexure required for education is missing."})
    course_gate = _course_gate(notice, post)
    course_levels = course_gate if isinstance(course_gate, list) else None
    if isinstance(course_gate, str):
        reasons.append({"field": "course", "reason": course_gate})
    age = notice.get("age")
    criteria = []
    if isinstance(age, dict) and isinstance(age.get("value"), dict):
        value = age["value"]
        criteria.append({
            "field": "age",
            "minimum": value.get("minimum"),
            "maximum": value.get("maximum"),
            "cutoff": value.get("cutoff"),
            "relaxation": [
                item["value"] for item in notice.get("relaxations") or []
                if isinstance(item.get("value"), dict)
            ],
        })
    selected = _post_options(notice, post)
    if selected == "withheld":
        reasons.append({"field": "post_qualification", "reason": "The selected post has no explicit education rule."})
    elif selected:
        criteria.append({"field": "qualification", "logic": "any", "options": selected})
    limit = notice.get("category_limit")
    if isinstance(limit, dict) and isinstance(limit.get("value"), dict):
        allowed = limit["value"].get("allowed")
        if isinstance(allowed, list) and allowed:
            criteria.append({"field": "category", "allowed": allowed})
    experience = notice.get("experience")
    if isinstance(experience, dict) and isinstance(experience.get("value"), dict):
        criteria.append({
            "field": "experience",
            "minimum_years": experience["value"].get("minimum_years"),
        })
    if course_levels:
        criteria.append({
            "field": "qualification",
            "logic": "any",
            "options": [{"level": level} for level in course_levels],
        })
        general = notice.get("qualifications") or []
        general_levels = general[0].get("value") if general and isinstance(general[0], dict) else None
        if isinstance(general_levels, list) and general_levels != list(course_levels):
            criteria.append({
                "field": "qualification",
                "logic": "any",
                "options": [{"level": level} for level in general_levels],
            })
    if reasons or not criteria:
        return {
            "decision": "withheld",
            "reason": "A final eligibility result needs a complete cited rule.",
            "clarifications": reasons,
            "application_close": (notice.get("application_close") or {}).get("value", ""),
            "age_cutoff": (age or {}).get("value", {}).get("cutoff", "") if isinstance(age, dict) else "",
            "eligibility": None,
        }
    vacancy = {
        "criteria": criteria,
        "application_end": (notice.get("application_close") or {}).get("value", ""),
    }
    result = assess_eligibility(vacancy, profile)
    return {
        "decision": "assessed",
        "reason": result.get("reason"),
        "clarifications": [],
        "application_close": vacancy["application_end"],
        "age_cutoff": criteria[0]["cutoff"] if criteria and criteria[0].get("field") == "age" else "",
        "eligibility": result,
    }


def _course_gate(notice, post):
    """A course row with an education level decides only that course.

    A general Class XII line stays a general rule. It does not stand in for
    a course the notice states separately. No course, an unknown course, or
    two matching course rows withhold the result.
    """
    courses = [
        item for item in (notice.get("rules") or [])
        if item.get("field") == "course" and (item.get("value") or {}).get("levels")
    ]
    if not courses:
        return None
    needle = " ".join(str(post or "").split())
    if not needle:
        return "The notice states course-specific eligibility and no course was selected."
    folded = needle.casefold()
    matched = []
    for item in courses:
        name = " ".join(str((item.get("value") or {}).get("name") or "").split()).casefold()
        if folded == name or folded in name:
            matched.append(item)
    if len(matched) != 1:
        if not matched:
            return "The selected course is not stated in the notice."
        return "The selected course matches more than one course rule."
    return list(matched[0]["value"]["levels"])


def _post_options(notice, post):
    rows = notice.get("post_qualifications") or []
    if post:
        matched = [
            item for item in rows
            if str(item.get("value", {}).get("post") or "").casefold() == post.casefold()
        ]
        if not matched:
            return "withheld" if rows or notice.get("annexure_missing") else []
        levels = matched[0]["value"]["levels"]
    elif rows:
        return "withheld"
    else:
        general = notice.get("qualifications") or []
        if not general:
            return []
        levels = general[0]["value"]
    return [{"level": level} for level in levels]


def evaluate_dossier(dossier, profile, *, post=""):
    conflicts = dossier.conflicts()
    if conflicts:
        return {
            "decision": "withheld",
            "reason": "Recruitment documents disagree. No version was overwritten.",
            "conflicts": conflicts,
            "versions": [
                {"kind": item["kind"], "published": item["published"]}
                for item in dossier.versions
            ],
            "eligibility": None,
        }
    if not dossier.versions:
        return {"decision": "withheld", "reason": "no recruitment document", "eligibility": None}
    return evaluate_notice(_merged_notice(dossier), profile, post=post)


def check_documents(notice, documents, profile=None):
    """Match cited document requirements to vault records.

    Identity mismatches use the existing document comparison. A missing
    annexure or an unreadable scan asks for review instead of a pass.
    """
    requirements = notice.get("documents") or []
    rows = []
    blocked = False
    for requirement in requirements:
        value = requirement.get("value") or {}
        doc_type = value.get("doc_type") or "other"
        if not _condition_applies(value.get("condition") or "", profile):
            rows.append({
                "doc_type": doc_type,
                "status": "not_applicable",
                "evidence": requirement.get("evidence"),
            })
            continue
        owned = [
            item for item in documents or []
            if str(item.get("doc_type") or "").strip().lower() == doc_type
        ]
        if not owned:
            rows.append({
                "doc_type": doc_type,
                "status": "missing",
                "evidence": requirement.get("evidence"),
            })
            continue
        document = owned[-1]
        extracted, broken = _extracted_payload(document.get("extracted_data"))
        status = str(document.get("processing_status") or "").strip().lower()
        if status in {"failed", "unreadable", "error"} or broken or _confidence_is_low(extracted):
            rows.append({
                "doc_type": doc_type,
                "status": "review",
                "reason": "The document is unreadable or its reading confidence is low.",
                "evidence": requirement.get("evidence"),
            })
            continue
        valid = _date_status(requirement, extracted)
        if valid:
            rows.append(valid)
            continue
        if isinstance(profile, dict) and doc_type not in {"photo", "signature", "other"}:
            checks = compare_document(profile, document)
            critical = [
                item for item in checks
                if item.get("status") == STATUS_MISMATCH and item.get("field_key") in CRITICAL_FIELDS + ("category",)
            ]
            if critical or any(item.get("status") == STATUS_UNREADABLE for item in checks):
                blocked = bool(critical)
                rows.append({
                    "doc_type": doc_type,
                    "status": "mismatch" if critical else "review",
                    "checks": checks,
                    "evidence": requirement.get("evidence"),
                })
                continue
        rows.append({
            "doc_type": doc_type,
            "status": "present",
            "evidence": requirement.get("evidence"),
        })
    if any(row["status"] == "mismatch" for row in rows):
        blocked = True
    return {"blocked": blocked, "documents": rows}


def _condition_applies(condition, profile):
    if not condition:
        return True
    if not isinstance(profile, dict):
        return True
    category = str(profile.get("category") or "").casefold()
    if condition == "sc-st":
        return category in {"sc", "st", ""}
    if condition == "obc":
        return category == "" or "obc" in category
    return False


def _date_status(requirement, extracted):
    needed = (requirement.get("value") or {}).get("valid_on")
    if not needed or not isinstance(extracted, dict):
        return None
    expiry = str(extracted.get("expiry") or "")
    if not expiry:
        return {
            "doc_type": (requirement.get("value") or {}).get("doc_type"),
            "status": "review",
            "reason": "The notice asks for a validity date and the document has none.",
            "evidence": requirement.get("evidence"),
        }
    if expiry < needed:
        return {
            "doc_type": (requirement.get("value") or {}).get("doc_type"),
            "status": "expired",
            "reason": "The document date is before the date required by the notice.",
            "evidence": requirement.get("evidence"),
        }
    return None
