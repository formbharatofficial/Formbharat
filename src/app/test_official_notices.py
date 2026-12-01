from app.official_notices import OFFICIAL_NOTICES, publish_official_notices
from app import vacancy


def test_official_notices_save_once(monkeypatch, tmp_path):
    monkeypatch.setattr(vacancy, "DB_PATH", tmp_path / "notices.db")
    vacancy.init_vacancy_db()

    first = publish_official_notices()
    second = publish_official_notices()
    saved = vacancy.list_vacancies()

    assert len(first) == len(OFFICIAL_NOTICES)
    assert second == []
    assert len(saved) == len(OFFICIAL_NOTICES)
    links = {item["official_link"] for item in saved}
    assert "https://www.rrbapply.gov.in/" in links
    assert "https://ssc.gov.in/" not in links
    cen_06 = next(item for item in saved if "CEN 06/2026" in item["title"])
    cen_08 = next(item for item in saved if "CEN 08/2026" in item["title"])
    assert cen_06["application_end"] == "2026-11-06"
    assert cen_08["application_end"] == "2026-11-25"
    assert cen_06["trust_status"] == "curated"
    assert cen_08["trust_status"] == "curated"
    assert all(item["trust_status"] == "curated" for item in saved)
    assert all(item["trust_status"] != "verified" for item in saved)
    assert all(item["registration_board"] in {"ssc", "rrb", "none"} for item in saved)
    result_titles = {item["title"] for item in saved if "Result" in item["title"]}
    assert any("Constable GD 2026" in title for title in result_titles)
    assert any("CHSL 2025" in title for title in result_titles)
    assert any("Stenographer" in title for title in result_titles)
    assert "https://ssc.gov.in/api/attachment/uploads/masterData/Results/writeup_12102026.pdf" in links
    assert any("Answer Key" in item["title"] for item in saved)
    assert any("Admit Card" in item["title"] for item in saved)
    assert any("Admission" in item["title"] for item in saved)
    assert "https://nta.ac.in/Download/Notice/Notice_20261024220013.pdf" in links
    assert any("Outsourcing" in item["title"] for item in saved)

    user_id = vacancy.create_vacancy(
        "RRB NTPC 2026",
        "Railway",
        official_link="https://www.rrbapply.gov.in/",
        registration_board="rrb",
    )
    publish_official_notices()
    refreshed = [
        item for item in vacancy.list_vacancies()
        if item["official_link"] == "https://www.rrbapply.gov.in/"
    ]
    assert len(refreshed) == 2
    kept = vacancy.get_vacancy(user_id)
    assert kept["title"] == "RRB NTPC 2026"
    assert kept["trust_status"] == "unverified"
    curated = next(item for item in refreshed if "CEN 06/2026" in item["title"])
    assert curated["application_end"] == "2026-11-06"
    assert curated["id"] != user_id
