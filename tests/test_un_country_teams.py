import json
from pathlib import Path

import pytest

from publicdocs_harvest import countries
from publicdocs_harvest.sources import get_source
from publicdocs_harvest.sources import un_country_teams as u

FIX = Path(__file__).parent / "fixtures"


def fx(name: str) -> str:
    return (FIX / name).read_text()


def test_hosts_table_is_consistent():
    assert len(u.HOSTS) == 118
    assert len({h for h, _ in u.HOSTS.values()}) == 118  # no host listed twice
    assert set(u.TERMS) == {"en", "es", "fr"}
    for iso3, (host, lang) in u.HOSTS.items():
        assert iso3 in countries.ISO3_TO_NAME
        assert host.endswith(".un.org") and lang in u.TERMS
    assert {"BOL", "COL", "PER", "ECU", "GTM", "HND", "PRY", "MEX", "ARG"} <= {c for c, (_, lang) in u.HOSTS.items() if lang == "es"}
    assert {"SEN", "MLI", "MDG", "CMR", "BFA", "NER", "HTI", "MAR", "CIV", "COD"} <= {c for c, (_, lang) in u.HOSTS.items() if lang == "fr"}


def test_parse_date_in_all_three_languages():
    assert u.parse_date("09 December 2025") == "2025-12-09"
    assert u.parse_date("08 abril 2024") == "2024-04-08"
    assert u.parse_date("09 août 2023") == "2023-08-09"
    en = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    es = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    fr = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
    for names in (en, es, fr):
        assert [u.parse_date(f"01 {m} 2024") for m in names] == [f"2024-{i:02d}-01" for i in range(1, 13)]
    assert u.parse_date("someday") == "" and u.parse_date("31 febrero 2024") == ""


@pytest.mark.parametrize("title,kind", [
    # accepted: frameworks
    ("United Nations Sustainable Development Cooperation Framework", u.FRAMEWORK),
    ("UNITED NATIONS SUSTAINABLE DEVELOPMENT COOPERATION FRAMEWORK || January 2025 – December 2029", u.FRAMEWORK),
    ("Marco de Cooperación de las Naciones Unidas para el Desarrollo Sostenible 2026-2030", u.FRAMEWORK),
    ("Cadre de coopération des Nations Unies pour le développement durable 2027-2031", u.FRAMEWORK),
    ("UNSDCF 2022-2025", u.FRAMEWORK),
    ("Plan-cadre de coopération des Nations Unies pour le développement durable (UNSDCF) 2026-2030", u.FRAMEWORK),
    ("Marco de Cooperación de las Naciones Unidas en Guatemala 2026–2030", u.FRAMEWORK),
    ("UN Kenya Common Country Analysis Report for Kenya 2025 Update", u.CCA),
    ("Uganda United Nations Country Analysis 2025", u.CCA),
    # accepted: country analyses
    ("Common Country Analysis 2025", u.CCA),
    ("United Nations Country Analysis", u.CCA),
    ("Análisis Común de País actualizado a 2023", u.CCA),
    ("BILAN COMMUN DE PAYS (BCP) REVISE DU SÉNÉGAL 2021", u.CCA),
    ("Analyse Commune Pays 2022 - Sénégal.", u.CCA),
    ("Common Country Assessment 2018-2022", u.CCA),
    # rejected: evaluations, progress/annual reports, guides, summaries, annexes
    ("Evaluation of the Cooperation Framework 2018-2022", None),
    ("Evaluación del Marco de Cooperación 2020-2024", None),
    ("Évaluation du Cadre de coopération", None),
    ("Cooperation Framework Progress Report 2023", None),
    ("UNSDCF Annual Results Report 2024", None),
    ("Informe anual del Marco de Cooperación 2023", None),
    ("Rapport annuel du Cadre de coopération 2022", None),
    ("Reporte 2025 del Marco de Cooperación de las Naciones Unidas para el Desarrollo Sostenible", None),
    ("Guía del Marco de Cooperación", None),
    ("Guide to the Cooperation Framework", None),
    ("Executive Summary: Common Country Analysis", None),
    ("Resumen del Análisis Común de País", None),
    ("Résumé du Bilan commun de pays", None),
    ("United Nations Sustainable Development Cooperation Framework (UNSDCF) - Brief", None),
    ("United Nations Sustainable Development Cooperation Framework at a Glance", None),
    ("ANNEX V- UNSDCF FUNDING FRAMEWORK", None),
    ("ANNEX I- COOPERATION FRAMEWORK 2025- 2029 RESULTS FRAMEWORK", None),
    # unrelated
    ("RC’S MONTHLY REPORT (October)", None),
    ("Rapport sur les résultats 2021", None),
    ("Informe actualización mundial sobre el sida 2023", None),
])
def test_classify_title(title, kind):
    assert u.classify_title(title) == kind


def test_listing_cards_en_es_fr():
    en = u.parse_listing(fx("untc_listing_en.html"), "rwanda.un.org")
    assert len(en) == 12
    assert en[6] == {
        "nid": "306912",
        "url": "https://rwanda.un.org/en/306912-united-nations-sustainable-development-cooperation-framework",
        "title": "United Nations Sustainable Development Cooperation Framework", "date": "2025-12-09"}
    assert [c["nid"] for c in en if u.classify_title(c["title"])] == ["306912", "294815"]
    es = u.parse_listing(fx("untc_listing_es.html"), "guatemala.un.org")
    assert len(es) == 12 and "%C3%A1" in next(c["url"] for c in es if c["nid"] == "256547")
    assert [(c["nid"], c["date"]) for c in es if u.classify_title(c["title"])] == [("256547", "2023-12-21")]
    fr = u.parse_listing(fx("untc_listing_fr.html"), "senegal.un.org")
    assert len(fr) == 12 and all(c["date"] for c in fr)  # every month name of the page is understood
    assert [c["nid"] for c in fr if u.classify_title(c["title"])] == ["241218", "198838"]


def test_detail_page_with_and_without_download_link():
    page = u.parse_detail(fx("untc_detail_link.html"), "rwanda.un.org")
    assert page["downloads"] == [("https://rwanda.un.org/en/download/184389/294815", "English")]
    assert u.pick_download(page["downloads"], "en") == "https://rwanda.un.org/en/download/184389/294815"
    none = u.parse_detail(fx("untc_detail_nolink.html"), "rwanda.un.org")
    assert none["downloads"] == [] and u.pick_download(none["downloads"], "en") is None
    assert none["title"] == "United Nations Sustainable Development Cooperation Framework"
    assert u.parse_detail(fx("untc_detail_es.html"), "guatemala.un.org")["downloads"][0][0].endswith("/es/download/151011/256547")
    assert u.parse_detail(fx("untc_detail_fr.html"), "senegal.un.org")["downloads"][0][1] == "French"


def test_pick_download_prefers_the_sites_language():
    dl = [("https://h/en/download/1/9", "English"), ("https://h/fr/download/2/9", "French")]
    assert u.pick_download(dl, "fr") == "https://h/fr/download/2/9"
    assert u.pick_download(dl, "es") == "https://h/en/download/1/9"


def test_manifest_entry_tags():
    rec = {"id": "rwanda.un.org:306912", "country": "RWA", "date": "2025-12-09", "docty": u.FRAMEWORK,
           "url": "https://rwanda.un.org/en/306912-x", "title": "  A  T ", "sha256": "ab" * 32}
    e = u.manifest_entry(rec, "x.pdf")
    assert e["title"] == "A T"
    for tag in ("source:un_country_teams", "id:un_country_teams:rwanda.un.org:306912", "iso3:RWA", "country:RWA",
                "year:2025", "family:country-strategy", f"harvester-type:{u.FRAMEWORK}",
                f"type-method:{u.TYPE_METHOD}", "url:https://rwanda.un.org/en/306912-x"):
        assert tag in e["tags"]
    assert not [t for t in e["tags"] if t.startswith(("docty:", "publisher-type:"))]
    cca = u.manifest_entry({**rec, "docty": u.CCA}, "x.pdf")
    assert "family:country-strategy" in cca["tags"]
    assert get_source("un_country_teams") is u


def test_throttle_is_five_seconds_per_host(monkeypatch):
    assert u.Throttle(0.1).delay == 5.0 and u.Throttle(8).delay == 8
    now = [100.0]
    slept = []
    monkeypatch.setattr(u.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(u.time, "sleep", lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    t = u.Throttle(5)
    t.wait("https://a.un.org/x")
    t.wait("https://b.un.org/x")  # another host: no wait
    assert slept == []
    now[0] += 1
    t.wait("https://a.un.org/y")
    assert slept == [pytest.approx(4.0)]


@pytest.fixture
def offline(monkeypatch):
    """Serve the fixtures for rwanda.un.org / guatemala.un.org; record every requested URL; no sleeping."""
    asked: list[str] = []
    pdf = b"%PDF-1.4 fake"

    def fake_get(url, timeout=120, **kw):
        asked.append(url)
        if "/resources/publications" in url:
            lang = "es" if "/es/" in url else "en"
            if "page=0" in url and ("Cooperation" in url or "Marco" in url):  # one term's first page has hits
                return fx(f"untc_listing_{lang}.html").encode()
            return b"<html>no results</html>"
        if "/en/306912-" in url:
            return fx("untc_detail_nolink.html").encode()
        if "/en/294815-" in url:
            return fx("untc_detail_link.html").encode()
        if "/es/256547-" in url:
            return fx("untc_detail_es.html").encode()
        if "/download/" in url:
            return pdf
        raise AssertionError(f"unexpected request {url}")

    class AllowAll:
        def allowed(self, url):
            return True

    monkeypatch.setattr(u, "http_get", fake_get)
    monkeypatch.setattr(u, "Robots", AllowAll)
    monkeypatch.setattr(u.time, "sleep", lambda s: None)
    return asked


def test_fetch_downloads_skips_missing_link_and_resumes(offline, tmp_path, capsys):
    argv = ["fetch", "--out", str(tmp_path), "--countries", "RWA,GTM,XXX", "--since", "2021-01-01", "--limit", "2"]
    args = u.build_parser().parse_args(argv)
    assert u.cmd_fetch(args) == 0
    err = capsys.readouterr().err
    assert "no host known for XXX" in err
    assert "no download link on the detail page): https://rwanda.un.org/en/306912-" in err
    recs = [json.loads(line) for line in (tmp_path / "meta.jsonl").read_text().splitlines()]
    assert [(r["id"], r["country"], r["date"], r["docty"]) for r in recs] == [
        ("rwanda.un.org:294815", "RWA", "2025-05-22", u.FRAMEWORK),
        ("guatemala.un.org:256547", "GTM", "2023-12-21", u.CCA)]
    assert recs[0]["source_url"] == "https://rwanda.un.org/en/download/184389/294815"
    assert all((tmp_path / r["path"]).read_bytes() == b"%PDF-1.4 fake" for r in recs)
    assert all(r["sha256"] and r["bytes"] == 13 for r in recs)
    n = len(offline)
    assert u.cmd_fetch(args) == 0  # resume: nothing new
    assert len((tmp_path / "meta.jsonl").read_text().splitlines()) == 2
    assert not [x for x in offline[n:] if "/download/" in x]


def test_fetch_since_filters_and_non_pdf_is_skipped(offline, tmp_path, monkeypatch, capsys):
    args = u.build_parser().parse_args(["fetch", "--out", str(tmp_path), "--countries", "RWA", "--since", "2025-06-01"])
    assert u.cmd_fetch(args) == 0  # only 306912 is inside the window and it has no link
    assert not (tmp_path / "meta.jsonl").read_text()
    real = u.http_get
    monkeypatch.setattr(u, "http_get", lambda url, **kw: b"<html>blocked</html>" if "/download/" in url else real(url, **kw))
    args = u.build_parser().parse_args(["fetch", "--out", str(tmp_path), "--countries", "RWA", "--since", "2025-01-01"])
    u.cmd_fetch(args)
    assert "not a PDF" in capsys.readouterr().err and not (tmp_path / "meta.jsonl").read_text()


def test_scan_counts_countries_without_opening_detail_pages(offline, capsys):
    args = u.build_parser().parse_args(["scan", "--countries", "RWA,GTM,ZZZ", "--since", "2021-01-01", "--workers", "2"])
    assert u.cmd_scan(args) == 0
    out = capsys.readouterr().out
    assert "RWA\trwanda.un.org\t" in out and "GTM\tguatemala.un.org\t" in out
    assert "scanned 2 countries: 2 with at least one framework or analysis" in out
    assert not any("/download/" in url or "/en/2" in url for url in offline)  # listing requests only
