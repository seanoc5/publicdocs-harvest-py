import json
from pathlib import Path

from publicdocs_harvest import baseline
from publicdocs_harvest.sources import undp_nhdr

FIX = Path(__file__).parent / "fixtures"


def test_wb_counts_read_the_facet_only(monkeypatch):
    seen = []

    def fake_get(url, timeout=0):
        seen.append(url)
        return (FIX / "wds_docty_facet.json").read_bytes()

    monkeypatch.setattr(baseline, "http_get", fake_get)
    out = baseline.wb_doc_type_counts("Kenya", "2021-01-01", "2026-11-30", "English")
    assert out["Country Partnership Framework"] == 302
    assert out[""] == 24
    q = seen[0]
    assert "rows=0" in q and "fct=docty_exact" in q and "count_exact=Kenya" in q and "lang_exact=English" in q
    assert "strdate=2021-01-01" in q and "enddate=2026-11-30" in q


def _page(titles, nxt="c1"):
    return {"message": {"next-cursor": nxt, "items": [{"DOI": f"10.5089/{i}-{t}", "title": [t]}
                                                       for i, t in enumerate(titles)]}}


def test_imf_counts_one_scan_by_country_and_type():
    pages = [_page(["Bolivia: 2021 Article IV Consultation", "Bolivia: Selected Issues", "Bolivia",
                    "Fix vs. Float: Evaluating Bolivia", "Euro Area Policies", "Peru: 2022 Article IV Consultation"]),
             _page(["Republic of Kazakhstan: Selected Issues", "Arab Republic of Egypt: 2024 Article IV Consultation"]),
             {"message": {"next-cursor": "c3", "items": []}}]
    asked = []

    def page(since, until, cursor):
        asked.append(cursor)
        return pages[len(asked) - 1]

    out = baseline.imf_counts("2021-01-01", "2026-01-01", page=page, delay=0)
    assert out == {"BOL": {"Article IV": 1, "Selected Issues": 1, "Country Report": 1}, "EGY": {"Article IV": 1},
                   "KAZ": {"Selected Issues": 1}, "PER": {"Article IV": 1}}
    assert asked == ["*", "c1", "c1"]


def test_imf_counts_read_the_subtitle_where_crossref_puts_the_type():
    items = [{"DOI": "10.5089/a", "title": ["Canada"], "subtitle": ["2025 Article IV Consultation-Press Release"]},
             {"DOI": "10.5089/b", "title": ["Canada"], "subtitle": ["Financial System Stability Assessment"]}]
    pages = iter([{"message": {"next-cursor": "c", "items": items}}, {"message": {"next-cursor": "c", "items": []}}])
    out = baseline.imf_counts("2021-01-01", "2026-01-01", page=lambda *a: next(pages), delay=0)
    assert out == {"CAN": {"Article IV": 1, "Country Report": 1}}


def test_imf_counts_skip_repeated_dois():
    dup = {"message": {"next-cursor": "c", "items": [{"DOI": "10.5089/1", "title": ["Peru: Selected Issues"]}] * 2}}
    pages = [dup, {"message": {"next-cursor": "c", "items": []}}]
    it = iter(pages)
    out = baseline.imf_counts("2021-01-01", "2026-01-01", page=lambda *a: next(it), delay=0)
    assert out == {"PER": {"Selected Issues": 1}}


def test_imf_title_country_handles_formal_names():
    f = baseline.imf_title_country
    assert f("Republic of Korea: 2024 Article IV") == "KOR"
    assert f("The Union of the Comoros") == "COM"
    assert f("Kingdom of the Netherlands\u2014Aruba: x") == "ABW"
    assert f("Kingdom of the Netherlands-Curaçao and Sint Maarten") is None
    assert f("People\u2019s Republic of China\u2013Hong Kong Special Administrative Region") == "HKG"
    assert f("Arab Republic of Egypt") == "EGY" and f("Republic of Congo") == "COG"
    assert f("Niger") == "NER" and f("Nigeria") == "NGA" and f("Guinea") == "GIN"
    for not_a_country in ("Euro Area", "Bolivia and Peru", "Fix vs. Float: Evaluating Bolivia", "République du Congo"):
        assert f(not_a_country) is None


def _fake_undp(monkeypatch, log):
    monkeypatch.setattr(undp_nhdr, "_get", lambda *a, **k: b"<listing/>")
    monkeypatch.setattr(undp_nhdr, "parse_country_facets", lambda html: {"BOL": "1", "KEN": "2", "TTO": "3"})
    monkeypatch.setattr(undp_nhdr, "recent_untagged", lambda *a, **k: {"KEN": [{"slug": "k-new", "date": "2025-01-01"}]})

    def reports(facet, extra, robots, throttle, since, until, skip):
        log.append(facet)
        return {"1": [{"slug": "b1", "date": "2022-01-01"}], "2": [{"slug": "k-old", "date": "2021-05-01"}],
                "3": []}[facet]

    monkeypatch.setattr(undp_nhdr, "country_reports", reports)


def test_nhdr_step_counts_union_per_country(monkeypatch):
    log: list = []
    _fake_undp(monkeypatch, log)
    state: dict = {}
    saves = []
    assert baseline.nhdr_step(state, "2021-01-01", None, None, float("inf"), lambda: saves.append(1)) is True
    assert baseline.nhdr_counts(state) == {
        "BOL": {undp_nhdr.DOCTY: 1}, "KEN": {undp_nhdr.DOCTY: 2}}
    assert log == ["1", "2", "3"] and saves


def test_nhdr_step_stops_at_the_deadline_and_resumes(monkeypatch):
    log: list = []
    _fake_undp(monkeypatch, log)
    state: dict = {}
    # deadline already passed: nothing but the listing read happens
    assert baseline.nhdr_step(state, "2021-01-01", None, None, 0.0, lambda: None) is False
    assert log == [] and not state.get("untagged_done")
    # one country then out of time
    state["untagged_done"] = True
    state["done"] = ["BOL"]
    assert baseline.nhdr_step(state, "2021-01-01", None, None, float("inf"), lambda: None) is True
    assert log == ["2", "3"]  # BOL was not repeated


def test_committed_baseline_is_complete_and_flags_unchecked_sources():
    b = json.loads((Path(__file__).parents[1] / "docs" / "baseline.json").read_text())
    assert len(b["countries"]) == 217 and b["since"] == "2021-01-01"
    for s in ("worldbank", "imf", "oecd_surveys", "undp_nhdr"):
        assert b["sources"][s]["status"] == "checked"
    assert b["sources"]["un_country_teams"]["status"] in ("checked", "partial")
    assert len(b["sources"]["worldbank"]["counts"]) == 217 and len(b["sources"]["imf"]["counts"]) > 100
    for name, (status, note) in baseline.CANDIDATES.items():
        assert b["sources"][name] == {"status": status, "note": note}
    assert {n: b["sources"][n]["status"] for n in baseline.CANDIDATES} == {
        "adb": "not built", "afdb": "blocked", "idb": "blocked"}
    assert "facets" not in b["sources"]["undp_nhdr"]


def test_oecd_counts_one_scan_by_country():
    def item(doi, title):
        return {"DOI": doi, "title": [title], "issued": {"date-parts": [[2023]]}}

    pages = iter([{"message": {"next-cursor": "c1", "items": [
        item("10.1787/a", "OECD Economic Surveys: Colombia 2022"),
        item("10.1787/b", "OECD Economic Surveys: Colombia 2024"),
        item("10.1787/a", "OECD Economic Surveys: Colombia 2022"),  # repeated DOI
        item("10.1787/c", "OECD Economic Surveys: Euro Area 2023"),  # not one country
        item("10.1787/d", "OECD Economic Surveys: Australia 2023")]}},
        {"message": {"next-cursor": "c2", "items": []}}])
    out = baseline.oecd_counts("2021-01-01", "2026-01-01", page=lambda *a: next(pages), delay=0)
    assert out == {"AUS": {"Economic Survey": 1}, "COL": {"Economic Survey": 2}}


def _un_docs(monkeypatch, by_iso3):
    from publicdocs_harvest.sources import un_country_teams as u

    def fake(iso3, robots, throttle, since, until, skip):
        r = by_iso3[iso3]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(u, "find_documents", fake)
    return u


def test_un_step_counts_by_type_and_resumes(monkeypatch):
    u = _un_docs(monkeypatch, {
        "KEN": [{"docty": u_fw} for u_fw in ("UN Sustainable Development Cooperation Framework", "Common Country Analysis",
                                            "Common Country Analysis")],
        "GTM": [], "SEN": [{"docty": "Common Country Analysis"}]})
    state: dict = {}
    saves: list = []
    r = baseline.un_step(state, "2021-01-01", "2026-12-07", None, None, float("inf"), lambda: saves.append(1),
                         workers=2, countries=["KEN", "GTM"])
    assert r == "finished" and saves
    assert state["counts"] == {"KEN": {"UN Sustainable Development Cooperation Framework": 1, "Common Country Analysis": 2}}
    assert state["scanned"] == ["GTM", "KEN"]  # GTM scanned with nothing found: recorded, not counted
    baseline.un_step(state, "2021-01-01", "2026-12-07", None, None, float("inf"), lambda: None, countries=["KEN", "GTM", "SEN"])
    assert sorted(state["counts"]) == ["KEN", "SEN"] and state["scanned"] == ["GTM", "KEN", "SEN"]
    assert u.find_documents  # patched, never the network


def test_un_step_deadline_stops_without_recording(monkeypatch):
    _un_docs(monkeypatch, {"KEN": [{"docty": "x"}]})
    state: dict = {}
    assert baseline.un_step(state, "2021-01-01", "2026-12-07", None, None, 0.0, lambda: None, countries=["KEN"]) == "partial"
    assert state["scanned"] == [] and state["counts"] == {}


def test_un_step_ban_stops_the_run_and_restores_http(monkeypatch):
    from publicdocs_harvest.http import HttpError
    from publicdocs_harvest.sources import un_country_teams as u

    orig = u.http_get
    calls: list = []

    def fake_get(url, *a, **kw):
        calls.append(url)
        raise HttpError(403, "Your IP has been banned", url)
    monkeypatch.setattr(u, "http_get", fake_get)

    class Allow:
        def allowed(self, url):
            return True

    class NoWait:
        def wait(self, url):
            pass
    state: dict = {}
    r = baseline.un_step(state, "2021-01-01", "2026-12-07", Allow(), NoWait(), float("inf"), lambda: None,
                         workers=1, countries=["KEN", "GTM", "SEN"])
    assert r == "banned" and state["scanned"] == [] and len(calls) == 1  # one request, then nothing more
    assert u.http_get is fake_get and orig is not fake_get  # the guard put the patched function back
