import hashlib
import json
import sqlite3
from datetime import date, datetime, timezone

from app.runtime_config import ConfiguredDatabase
from app.vacancy_sources import (
    TRUST_CURATED,
    TRUST_UNVERIFIED,
    TRUST_VERIFIED,
    get_source,
    verification_allowed,
)

DB_PATH = ConfiguredDatabase()

REGISTRATION_BOARDS = ("", "none", "ssc", "rrb")

_VACANCY_COLUMNS = (
    "id", "title", "organization", "category", "description",
    "eligibility", "application_start", "application_end",
    "exam_date", "official_link", "created_at", "updated_at",
    "source_name", "registration_board",
    "post_name", "total_vacancies", "qualification",
    "minimum_age", "maximum_age", "age_relaxation", "application_fee",
    "notification_url", "application_url", "notice_id", "content_hash",
    "supersedes_id", "trust_status", "source_id", "criteria",
    "verification_evidence",
)

_STRUCTURED_COLUMNS = _VACANCY_COLUMNS[14:]

_HASH_FIELDS = (
    "title", "organization", "category", "description", "eligibility",
    "application_start", "application_end", "exam_date", "official_link",
    "registration_board", "post_name", "total_vacancies", "qualification",
    "minimum_age", "maximum_age", "age_relaxation", "application_fee",
    "notification_url", "application_url", "notice_id", "criteria",
)


def _registration_board(value):
    """Accept a built-in board or a board registered in this process.

    An unknown id is rejected. A job title is never accepted as a board.
    """
    board = str(value or "").strip().lower()
    if board in REGISTRATION_BOARDS:
        return board
    from app.board_registration import BoardRegistrationError, board_config

    try:
        board_config(board)
    except BoardRegistrationError:
        raise ValueError(
            "registration_board must be none, ssc, rrb, empty, or a registered board"
        ) from None
    return board


def _connect():
    return sqlite3.connect(DB_PATH)


def _clean(value):
    return str(value or "").strip()


def _known_source(source_id):
    text = _clean(source_id).lower()
    if text and get_source(text) is None:
        raise ValueError("source is not recognized")
    return text


def _optional_count(value, label):
    text = _clean(value)
    if not text:
        return ""
    if not text.isdigit():
        raise ValueError(f"{label} must be a whole number or empty")
    return str(int(text))


def _json_list(value):
    if isinstance(value, list):
        return value
    text = _clean(value)
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _canonical(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _clean(value)


def _relaxation(value):
    items = value if isinstance(value, list) else _json_list(value)
    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("age relaxation must name a category and years")
        category = _clean(item.get("category"))
        years = item.get("years")
        if isinstance(years, bool) or not isinstance(years, int) or years < 0 or not category:
            raise ValueError("age relaxation must name a category and years")
        cleaned.append({"category": category, "years": years})
    return cleaned


_QUALIFICATION_LEVELS = {"10th", "12th", "diploma", "graduate", "postgraduate", "technical"}


def _iso_date(value):
    text = _clean(value)
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError("eligibility criteria must be explicit")
    year, month, day = text.split("-")
    if not (year.isdigit() and month.isdigit() and day.isdigit()):
        raise ValueError("eligibility criteria must be explicit")
    return text


def _criteria_rule(item, depth=0):
    if depth > 2 or not isinstance(item, dict) or not _clean(item.get("field")):
        raise ValueError("eligibility criteria must be explicit")
    field = _clean(item.get("field"))
    if field == "group":
        logic = _clean(item.get("logic")).casefold()
        nested = item.get("rules")
        if logic not in {"all", "any"} or not isinstance(nested, list) or not nested:
            raise ValueError("eligibility criteria must be explicit")
        return {
            "field": "group",
            "logic": logic,
            "rules": [_criteria_rule(rule, depth + 1) for rule in nested],
        }
    if "equals" in item and field != "qualification":
        return {"field": field, "equals": _clean(item.get("equals"))}
    if field == "age":
        rule = {"field": "age"}
        for key in ("minimum", "maximum"):
            if key not in item or item.get(key) in ("", None):
                continue
            number = item.get(key)
            if isinstance(number, bool) or not isinstance(number, int) or number < 0:
                raise ValueError("age criteria must be whole numbers")
            rule[key] = number
        if "minimum" not in rule and "maximum" not in rule:
            raise ValueError("age criteria must be explicit")
        if rule.get("minimum", 0) > rule.get("maximum", rule.get("minimum", 0)) and "maximum" in rule:
            raise ValueError("eligibility criteria must be explicit")
        if _clean(item.get("cutoff")):
            rule["cutoff"] = _iso_date(item.get("cutoff"))
        if item.get("relaxation") not in (None, []):
            rule["relaxation"] = _relaxation(item.get("relaxation"))
        return rule
    if field == "qualification":
        return _qualification_rule(item)
    if field in {"category", "gender"} and "allowed" in item:
        allowed = item.get("allowed")
        if not isinstance(allowed, list) or not allowed:
            raise ValueError("eligibility criteria must be explicit")
        names = [_clean(name) for name in allowed]
        if any(not name for name in names):
            raise ValueError("eligibility criteria must be explicit")
        return {"field": field, "allowed": names}
    if field == "experience":
        years = item.get("minimum_years")
        if isinstance(years, bool) or not isinstance(years, int) or years < 0:
            raise ValueError("eligibility criteria must be explicit")
        rule = {"field": "experience", "minimum_years": years}
        if _clean(item.get("field_name")):
            rule["field_name"] = _clean(item.get("field_name"))
        return rule
    if field == "certification":
        name = _clean(item.get("name") or item.get("equals"))
        if not name:
            raise ValueError("eligibility criteria must be explicit")
        return {"field": "certification", "name": name}
    raise ValueError("eligibility criteria must be explicit")


def _qualification_option(item):
    level = _clean(item.get("level")).casefold()
    if level not in _QUALIFICATION_LEVELS:
        raise ValueError("eligibility criteria must be explicit")
    option = {"level": level}
    degree = _clean(item.get("degree"))
    if degree:
        if level in {"10th", "12th"}:
            raise ValueError("eligibility criteria must be explicit")
        option["degree"] = degree
    subject = _clean(item.get("subject"))
    if subject:
        option["subject"] = subject
    if item.get("minimum_percentage") not in (None, ""):
        percent = item.get("minimum_percentage")
        if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
            raise ValueError("eligibility criteria must be explicit")
        if level == "technical":
            raise ValueError("eligibility criteria must be explicit")
        option["minimum_percentage"] = percent
    return option


def _qualification_rule(item):
    options = item.get("options")
    if options is None:
        options = [item]
    if not isinstance(options, list) or not options:
        raise ValueError("eligibility criteria must be explicit")
    logic = _clean(item.get("logic") or "all").casefold()
    if logic not in {"all", "any"}:
        raise ValueError("eligibility criteria must be explicit")
    return {
        "field": "qualification",
        "logic": logic,
        "options": [_qualification_option(option) for option in options],
    }


def _criteria(value):
    items = value if isinstance(value, list) else _json_list(value)
    return [_criteria_rule(item) for item in items]


def _distinct_urls(notification_url, application_url):
    left = _clean(notification_url).casefold().rstrip("/")
    right = _clean(application_url).casefold().rstrip("/")
    if left and right and left == right:
        raise ValueError("notification_url and application_url must be distinct")


def content_hash(fields):
    """Hash the notice content. Identity and trust fields are not included."""
    payload = {key: _canonical((fields or {}).get(key)) for key in _HASH_FIELDS}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def init_vacancy_db():
    conn = _connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS vacancies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            organization TEXT NOT NULL,
            category TEXT,
            description TEXT,
            eligibility TEXT,
            application_start TEXT,
            application_end TEXT,
            exam_date TEXT,
            official_link TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(vacancies)")
    }
    if "source_name" not in columns:
        conn.execute(
            "ALTER TABLE vacancies ADD COLUMN source_name TEXT NOT NULL DEFAULT ''"
        )
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(vacancies)")
    }
    if "registration_board" not in columns:
        conn.execute(
            "ALTER TABLE vacancies ADD COLUMN registration_board TEXT NOT NULL DEFAULT ''"
        )
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(vacancies)")
    }
    for name in _STRUCTURED_COLUMNS:
        if name not in columns:
            conn.execute(
                f"ALTER TABLE vacancies ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
            )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS vacancy_retrievals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            source_url TEXT NOT NULL,
            retrieved_at TEXT NOT NULL,
            retrieval_status TEXT NOT NULL,
            vacancy_id INTEGER,
            evidence TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS vacancy_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL,
            vacancy_id INTEGER NOT NULL,
            alert_type TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(profile_id, vacancy_id, alert_type)
        )
    """)
    conn.commit()
    conn.close()


def _preview_fields(
    title, organization, category="", description="", eligibility="",
    application_start="", application_end="", exam_date="", official_link="",
    source_name="", registration_board="", post_name="", total_vacancies="",
    qualification="", minimum_age="", maximum_age="", age_relaxation=None,
    application_fee="", notification_url="", application_url="", notice_id="",
    supersedes_id="", trust_status="", source_id="", criteria=None,
    _allow_curated=False,
):
    if not title or not organization or not official_link:
        raise ValueError("title, organization and official_link are required")
    _require_official_link(official_link)
    _status_for(application_start, application_end)
    registration_board = _registration_board(registration_board)
    notification_url = _clean(notification_url)
    application_url = _clean(application_url)
    if notification_url:
        _require_official_link(notification_url)
    if application_url:
        _require_official_link(application_url)
    _distinct_urls(notification_url, application_url)
    status = _clean(trust_status) or TRUST_UNVERIFIED
    if status == TRUST_VERIFIED:
        raise ValueError("official verification requires evidence")
    if status == TRUST_CURATED and not _allow_curated:
        raise ValueError("curated status is only set by the notice import")
    if status not in {TRUST_UNVERIFIED, TRUST_CURATED}:
        raise ValueError("trust status is not recognized")
    relaxation = _relaxation([] if age_relaxation is None else age_relaxation)
    rules = _criteria([] if criteria is None else criteria)
    return {
        "title": _clean(title),
        "organization": _clean(organization),
        "category": _clean(category),
        "description": _clean(description),
        "eligibility": _clean(eligibility),
        "application_start": _clean(application_start),
        "application_end": _clean(application_end),
        "exam_date": _clean(exam_date),
        "official_link": _clean(official_link),
        "source_name": _clean(source_name),
        "registration_board": registration_board,
        "post_name": _clean(post_name),
        "total_vacancies": _optional_count(total_vacancies, "total_vacancies"),
        "qualification": _clean(qualification),
        "minimum_age": _optional_count(minimum_age, "minimum_age"),
        "maximum_age": _optional_count(maximum_age, "maximum_age"),
        "age_relaxation": _canonical(relaxation),
        "application_fee": _optional_count(application_fee, "application_fee"),
        "notification_url": notification_url,
        "application_url": application_url,
        "notice_id": _clean(notice_id),
        "supersedes_id": _optional_count(supersedes_id, "supersedes_id"),
        "trust_status": status,
        "source_id": _known_source(source_id),
        "criteria": _canonical(rules),
        "verification_evidence": "",
    }


def create_vacancy(
    title,
    organization,
    category="",
    description="",
    eligibility="",
    application_start="",
    application_end="",
    exam_date="",
    official_link="",
    source_name="",
    registration_board="",
    post_name="",
    total_vacancies="",
    qualification="",
    minimum_age="",
    maximum_age="",
    age_relaxation=None,
    application_fee="",
    notification_url="",
    application_url="",
    notice_id="",
    supersedes_id="",
    trust_status="",
    source_id="",
    criteria=None,
    _allow_curated=False,
):
    stored = _preview_fields(
        title, organization, category, description, eligibility,
        application_start, application_end, exam_date, official_link,
        source_name, registration_board, post_name, total_vacancies,
        qualification, minimum_age, maximum_age, age_relaxation,
        application_fee, notification_url, application_url, notice_id,
        supersedes_id, trust_status, source_id, criteria, _allow_curated,
    )
    stored["content_hash"] = content_hash(stored)
    now = datetime.now(timezone.utc).isoformat()
    stored["created_at"] = now
    stored["updated_at"] = now
    columns = [key for key in _VACANCY_COLUMNS if key != "id"]
    conn = _connect()
    cur = conn.execute(
        f"INSERT INTO vacancies ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        [stored.get(key, "") for key in columns],
    )
    vacancy_id = cur.lastrowid
    conn.commit()
    conn.close()
    return vacancy_id


def _require_official_link(official_link):
    lowered = official_link.lower()
    if not (lowered.startswith("https://") or lowered.startswith("http://")):
        raise ValueError("official_link must be an http or https URL")
    host = official_link.split("://", 1)[1].strip().split("/", 1)[0]
    if not host:
        raise ValueError("official_link must include a host")


def _status_for(application_start, application_end, today=None):
    today = today or datetime.now(timezone.utc).date()

    def _parse(value):
        if not value:
            return None
        return date.fromisoformat(str(value)[:10])

    start = _parse(application_start)
    end = _parse(application_end)
    if start and end and end < start:
        raise ValueError("application_end cannot be before application_start")
    if start and start > today:
        return "upcoming"
    if end and end < today:
        return "closed"
    if start or end:
        return "open"
    return "listed"


def _with_status(item):
    item["status"] = _status_for(
        item.get("application_start", ""),
        item.get("application_end", ""),
    )
    item["criteria"] = _json_list(item.get("criteria"))
    item["age_relaxation"] = _json_list(item.get("age_relaxation"))
    if not item.get("trust_status"):
        item["trust_status"] = TRUST_UNVERIFIED
    return item


def _selected_columns():
    return ", ".join(_VACANCY_COLUMNS)


def get_vacancy(vacancy_id):
    conn = _connect()
    row = conn.execute(
        f"SELECT {_selected_columns()} FROM vacancies WHERE id = ?",
        (vacancy_id,)
    ).fetchone()
    conn.close()

    if row is None:
        return None

    return _with_status(dict(zip(_VACANCY_COLUMNS, row)))


def list_vacancies(category=None, status=None):
    conn = _connect()
    rows = conn.execute(
        f"SELECT {_selected_columns()} FROM vacancies ORDER BY id DESC"
    ).fetchall()
    conn.close()

    items = [_with_status(dict(zip(_VACANCY_COLUMNS, row))) for row in rows]
    if category:
        wanted = category.strip().lower()
        items = [
            item for item in items
            if str(item.get("category", "")).strip().lower() == wanted
        ]
    if status:
        wanted_status = status.strip().lower()
        items = [
            item for item in items
            if item.get("status") == wanted_status
        ]
    return items


def update_vacancy(vacancy_id, **fields):
    current = get_vacancy(vacancy_id)
    if current is None:
        return None

    allowed = {
        "title", "organization", "category", "description", "eligibility",
        "application_start", "application_end", "exam_date", "official_link",
        "source_name", "registration_board",
        "post_name", "total_vacancies", "qualification",
        "minimum_age", "maximum_age", "application_fee",
        "notification_url", "application_url", "notice_id", "source_id",
    }
    changes = {
        key: str(value).strip()
        for key, value in fields.items()
        if key in allowed and value is not None
    }
    if "registration_board" in changes:
        changes["registration_board"] = _registration_board(changes["registration_board"])
    for key in ("total_vacancies", "minimum_age", "maximum_age", "application_fee"):
        if key in changes:
            changes[key] = _optional_count(changes[key], key)
    for key in ("notification_url", "application_url", "official_link"):
        if changes.get(key):
            _require_official_link(changes[key])
    if "criteria" in fields and fields.get("criteria") is not None:
        changes["criteria"] = _canonical(_criteria(fields.get("criteria")))
    if "age_relaxation" in fields and fields.get("age_relaxation") is not None:
        changes["age_relaxation"] = _canonical(_relaxation(fields.get("age_relaxation")))
    if not changes:
        return current

    merged = dict(current)
    merged.update(changes)
    if not merged["title"] or not merged["organization"] or not merged["official_link"]:
        raise ValueError("title, organization and official_link are required")
    _require_official_link(merged["official_link"])
    _distinct_urls(merged.get("notification_url"), merged.get("application_url"))
    _status_for(merged["application_start"], merged["application_end"])
    if "source_id" in changes:
        changes["source_id"] = _known_source(changes["source_id"])
        merged["source_id"] = changes["source_id"]
    changes["content_hash"] = content_hash(merged)
    if (
        changes["content_hash"] != current.get("content_hash")
        and current.get("trust_status") in {TRUST_VERIFIED, TRUST_CURATED}
    ):
        changes["trust_status"] = TRUST_UNVERIFIED
        changes["verification_evidence"] = ""

    assignments = ", ".join(f"{key} = ?" for key in changes)
    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    conn.execute(
        f"UPDATE vacancies SET {assignments}, updated_at = ? WHERE id = ?",
        [*(changes[key] for key in changes), now, vacancy_id],
    )
    conn.commit()
    conn.close()
    return get_vacancy(vacancy_id)


def delete_vacancy(vacancy_id):
    conn = _connect()
    try:
        cursor = conn.execute(
            "DELETE FROM vacancies WHERE id = ?",
            (vacancy_id,),
        )
        conn.execute(
            "DELETE FROM vacancy_alerts WHERE vacancy_id = ?",
            (vacancy_id,),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def discover_vacancies(source):
    """Collect vacancy records from a caller-supplied source adapter.

    The adapter's discover() method returns records the caller already has.
    This function does not fetch websites or invent official notices.
    """
    discover = getattr(source, "discover", None)
    if not callable(discover):
        raise ValueError("vacancy source must provide discover()")
    found = discover()
    if not isinstance(found, list):
        raise ValueError("discover() must return a list")
    return [import_vacancy_record(record) for record in found]


def _record_kwargs(record, curated=False):
    """Copy known fields. A model-supplied board key is ignored."""
    if not isinstance(record, dict):
        raise ValueError("vacancy record must be a dictionary")
    return {
        "title": record.get("title", ""),
        "organization": record.get("organization", ""),
        "category": record.get("category", ""),
        "description": record.get("description", ""),
        "eligibility": record.get("eligibility", ""),
        "application_start": record.get("application_start", ""),
        "application_end": record.get("application_end", ""),
        "exam_date": record.get("exam_date", ""),
        "official_link": record.get("official_link", ""),
        "source_name": record.get("source_name", ""),
        "registration_board": record.get("registration_board", ""),
        "post_name": record.get("post_name", ""),
        "total_vacancies": record.get("total_vacancies", ""),
        "qualification": record.get("qualification", ""),
        "minimum_age": record.get("minimum_age", ""),
        "maximum_age": record.get("maximum_age", ""),
        "age_relaxation": record.get("age_relaxation"),
        "application_fee": record.get("application_fee", ""),
        "notification_url": record.get("notification_url", ""),
        "application_url": record.get("application_url", ""),
        "notice_id": record.get("notice_id", ""),
        "source_id": record.get("source_id", ""),
        "criteria": record.get("criteria"),
        "trust_status": TRUST_CURATED if curated else TRUST_UNVERIFIED,
        "_allow_curated": curated,
    }


def import_vacancy_record(record):
    """Import one locally supplied vacancy record.

    This does not fetch or verify an official website. The result stays unverified.
    """
    return create_vacancy(**_record_kwargs(record, curated=False))


def _notice_rows(notice_id):
    conn = _connect()
    try:
        return conn.execute(
            "SELECT id, content_hash FROM vacancies WHERE notice_id = ? ORDER BY id",
            (notice_id,),
        ).fetchall()
    finally:
        conn.close()


def save_notice_version(record, curated=False):
    """Add a notice without overwriting an older row.

    The same notice id and content hash is kept once. Changed content is a
    new row linked to the earlier record. A missing notice id never matches
    another row by URL.
    """
    kwargs = _record_kwargs(record, curated=curated)
    notice_id = _clean(kwargs.get("notice_id"))
    if not notice_id:
        return {"id": create_vacancy(**kwargs), "action": "added"}
    preview = _preview_fields(**kwargs)
    digest = content_hash(preview)
    rows = _notice_rows(notice_id)
    for row_id, existing_hash in rows:
        if existing_hash == digest:
            return {"id": row_id, "action": "skipped"}
    if rows:
        kwargs["supersedes_id"] = rows[-1][0]
        action = "revised"
    else:
        action = "added"
    return {"id": create_vacancy(**kwargs), "action": action}


def record_source_retrieval(result):
    """Store retrieval evidence. Only a successful read may add a notice.

    Partial and failed reads do not change saved vacancies. Retrieval
    evidence is not verification evidence, and this does not mark a notice
    verified.
    """
    if not isinstance(result, dict):
        raise ValueError("retrieval result must be a dictionary")
    status = _clean(result.get("retrieval_status"))
    if status not in {"success", "partial", "failed"}:
        raise ValueError("retrieval status is not recognized")
    source_id = _known_source(result.get("source_id"))
    if not source_id:
        raise ValueError("source is not recognized")
    source_url = _clean(result.get("source_url"))
    retrieved_at = _clean(result.get("retrieved_at")) or datetime.now(timezone.utc).isoformat()
    evidence = result.get("evidence") if isinstance(result.get("evidence"), dict) else {}
    evidence_text = json.dumps(evidence, ensure_ascii=False, sort_keys=True)[:500]
    action = "not_stored"
    vacancy_id = None
    if status == "success":
        record = result.get("record")
        if not isinstance(record, dict) or not _clean(record.get("notice_id")) or not _clean(record.get("title")):
            status = "partial"
        else:
            try:
                _preview_fields(**_record_kwargs(record, curated=False))
            except ValueError:
                status = "failed"
            else:
                saved = save_notice_version(record, curated=False)
                action = saved["action"]
                vacancy_id = saved["id"]
    conn = _connect()
    try:
        cursor = conn.execute(
            """
            INSERT INTO vacancy_retrievals (
                source_id, source_url, retrieved_at, retrieval_status,
                vacancy_id, evidence
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (source_id, source_url, retrieved_at, status, vacancy_id, evidence_text),
        )
        conn.commit()
        retrieval_id = cursor.lastrowid
    finally:
        conn.close()
    return {
        "retrieval_id": retrieval_id,
        "retrieval_status": status,
        "action": action,
        "vacancy_id": vacancy_id,
    }


def list_source_retrievals(source_url=""):
    """Return retrieval logs. These are not verification decisions."""
    conn = _connect()
    try:
        if _clean(source_url):
            rows = conn.execute(
                """
                SELECT id, source_id, source_url, retrieved_at, retrieval_status,
                       vacancy_id, evidence
                FROM vacancy_retrievals
                WHERE source_url = ?
                ORDER BY id
                """,
                (_clean(source_url),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, source_id, source_url, retrieved_at, retrieval_status,
                       vacancy_id, evidence
                FROM vacancy_retrievals
                ORDER BY id
                """
            ).fetchall()
    finally:
        conn.close()
    items = []
    for row in rows:
        try:
            evidence = json.loads(row[6] or "{}")
        except json.JSONDecodeError:
            evidence = {}
        if not isinstance(evidence, dict):
            evidence = {}
        items.append({
            "id": row[0],
            "source_id": row[1],
            "source_url": row[2],
            "retrieved_at": row[3],
            "retrieval_status": row[4],
            "vacancy_id": row[5],
            "evidence": evidence,
        })
    return items


def mark_vacancy_verified(vacancy_id, source_id, evidence):
    """Mark one saved notice verified only when the source and URL agree.

    This does not change the recruitment board and does not fetch the notice.
    """
    note = _clean(evidence)
    if not note:
        raise ValueError("official verification requires evidence")
    current = get_vacancy(vacancy_id)
    if current is None:
        raise ValueError("Vacancy not found")
    url = current.get("notification_url") or current.get("official_link")
    if not verification_allowed(source_id, url):
        raise ValueError("source is not an enabled official source for this URL")
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE vacancies
            SET trust_status = ?, source_id = ?, verification_evidence = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                TRUST_VERIFIED,
                _clean(source_id).lower(),
                note[:500],
                datetime.now(timezone.utc).isoformat(),
                vacancy_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_vacancy(vacancy_id)


def create_vacancy_alert(profile_id, vacancy_id, alert_type="deadline"):
    if get_vacancy(vacancy_id) is None:
        raise ValueError("Vacancy not found")
    if alert_type != "deadline":
        raise ValueError("alert_type must be deadline")

    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO vacancy_alerts
                (profile_id, vacancy_id, alert_type, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(profile_id, vacancy_id, alert_type) DO NOTHING
            """,
            (profile_id, vacancy_id, alert_type, now),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT id, profile_id, vacancy_id, alert_type, created_at
            FROM vacancy_alerts
            WHERE profile_id = ? AND vacancy_id = ? AND alert_type = ?
            """,
            (profile_id, vacancy_id, alert_type),
        ).fetchone()
    finally:
        conn.close()
    return {
        "id": row[0],
        "profile_id": row[1],
        "vacancy_id": row[2],
        "alert_type": row[3],
        "created_at": row[4],
    }


def list_vacancy_alerts(profile_id):
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT id, profile_id, vacancy_id, alert_type, created_at
            FROM vacancy_alerts
            WHERE profile_id = ?
            ORDER BY id DESC
            """,
            (profile_id,),
        ).fetchall()
    finally:
        conn.close()
    alerts = []
    for row in rows:
        vacancy = get_vacancy(row[2])
        if vacancy is None:
            alert_status = "unavailable"
            title = ""
            deadline = ""
        else:
            title = vacancy.get("title") or ""
            deadline = vacancy.get("application_end") or ""
            vacancy_status = vacancy.get("status") or "listed"
            if vacancy_status == "closed":
                alert_status = "expired"
            elif vacancy_status == "open":
                alert_status = "active"
            else:
                alert_status = vacancy_status
        alerts.append({
            "id": row[0],
            "profile_id": row[1],
            "vacancy_id": row[2],
            "alert_type": row[3],
            "created_at": row[4],
            "vacancy_title": title,
            "deadline": deadline,
            "alert_status": alert_status,
        })
    return alerts
