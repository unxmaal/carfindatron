import contextlib
import copy
import importlib.util
import inspect
from datetime import date
import json
import random
import re
from statistics import median
import sqlite3
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from carfindatron import analysis, cli, profiles, report, sources, store
from carfindatron.profiles import CROWN, ES300H, ES350E, ES350H, PROFILES, badge_trim

FIX = Path(__file__).parent / "fixtures"
ZIP = (FIX / "ZIP").read_text().strip()
TOYOTA = json.loads((FIX / "toyota.json").read_text())


def raw_pages(prefix):
    return [l for f in sorted(FIX.glob(f"{prefix}[0-9]*.json")) for l in json.loads(f.read_text())["listings"]]


def raw_toyota(prefix="rest/uvii"):
    return {v["vin"]: v for u, d in TOYOTA.items() if prefix in u for v in d.get("vehicleSummary", [])}


def dealer_rows(api):
    out = {}
    for u, d in api.items():
        for loc in (d.get("showDealerLocatorDataArea") or {}).get("dealerLocator", []):
            for r in loc.get("dealerLocatorDetail", []):
                a = r["dealerParty"]["specifiedOrganization"]["primaryContact"][0]["postalAddress"]
                out[r["dealerParty"]["partyID"]["value"]] = (a["cityName"]["value"], a["stateOrProvinceCountrySubDivisionID"]["value"])
    return out


TCOM = json.loads((FIX / "tcom.json").read_text())

# Hand-built, not recorded: lexus.com answers the same GraphQL service as toyota.com, but it began refusing
# automated page loads while the source was being written, so the shape below is the toyota.com payload with
# two real 2026 ES 350h cars in it. The field names are the ones captured from the live query.
LEXUS_NEW = [
    {"vin": "JTHBECA12T2009001", "year": 2026, "grade": "ES 350h", "dealerCd": "66024",
     "dealerMarketingName": "Example Lexus", "dealerWebsite": "https://d.example/new-inventory/",
     "distance": 12, "isPreSold": False, "inventoryStatus": None, "inventoryMileage": 4,
     "model": {"marketingName": "ES 350h PREMIUM+", "marketingTitle": "ES 350h PREMIUM+"},
     "price": {"totalMsrp": 56930, "advertizedPrice": 56930, "sellingPrice": 56930},
     "extColor": {"marketingName": "CLOUD BURST GRAY", "colorFamilies": ["Gray"]},
     "intColor": {"marketingName": "BLACK", "colorFamilies": ["Black"]}, "options": []},
    {"vin": "JTHBGCD19T2009002", "year": 2026, "grade": "Premium", "dealerCd": "66024",
     "dealerMarketingName": "Example Lexus", "dealerWebsite": "https://d.example/new-inventory/",
     "distance": 12, "isPreSold": False, "inventoryStatus": "in transit", "inventoryMileage": 0,
     "model": {"marketingName": "ES 350h AWD PREMIUM", "marketingTitle": "ES 350h PREMIUM AWD"},
     "price": {"totalMsrp": 54280, "advertizedPrice": 53900, "sellingPrice": 53900},
     "extColor": {"marketingName": "ULTRA WHITE", "colorFamilies": ["White"]},
     "intColor": {"marketingName": "MACADAMIA", "colorFamilies": ["Tan"]}, "options": []}]


LEXUS = json.loads((FIX / "lexus.json").read_text())


def raw_lexus(prefix="rest/uvii"):
    return {v["vin"]: v for u, d in LEXUS.items() if prefix in u for v in d.get("vehicleSummary", [])}


def fake_get(url):
    if url.startswith(sources.CARFAX_API):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        prefix = "es_h" if q["make"][0] == "Lexus" else "hn" if q["vehicleCondition"][0] == "NEW" else "h"
        return json.loads((FIX / f"{prefix}{q['page'][0]}.json").read_text())
    if url in TOYOTA:
        return copy.deepcopy(TOYOTA[url])
    if url in LEXUS:
        return copy.deepcopy(LEXUS[url])
    if "/rest/dealers?" in url:
        return {}
    raise KeyError(url)


def fake_sources(monkeypatch):
    for name in ("carfax", "toyota", "carfax_new"):
        fn = getattr(sources, name)
        monkeypatch.setitem(sources.SOURCES, name, lambda *a, fn=fn, **kw: fn(*a, **{"get": fake_get, **kw}))
    monkeypatch.setitem(sources.SOURCES, "toyota_new", lambda *a, **kw: sources.toyota_new(
        *a, fetch=lambda z, **_: copy.deepcopy(TCOM), **{"get": fake_get, **kw}))
    monkeypatch.setitem(sources.SOURCES, "lexus_new", lambda *a, **kw: sources.lexus_new(
        *a, fetch=lambda z, **_: copy.deepcopy(LEXUS_NEW), **{"get": fake_get, **kw}))
    # No test may launch Chrome: the fixtures already stand in for what the browser would fetch.
    monkeypatch.setattr(cli, "carfax_session", lambda: contextlib.nullcontext())


@pytest.fixture(autouse=True)
def never_launch_chrome(monkeypatch):
    """A source that reaches the live site hangs the suite instead of failing it, and a new source is easy to
    register without a fixture seam, so the browser entry point refuses every test that gets that far."""
    def refuse(*a, **kw):
        raise AssertionError("a test reached tcom_inventory, which launches Chrome")
    monkeypatch.setattr(sources, "tcom_inventory", refuse)


REAL_CONFIG = cli.CONFIG


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    """Tests never read or write the real ~/.config; the fixture ZIP stands in for the home one."""
    monkeypatch.setattr(cli, "CONFIG", tmp_path / "config.json")
    monkeypatch.setenv("CARFINDATRON_ZIP", ZIP)


@pytest.fixture(scope="module")
def carfax():
    return sources.carfax(ZIP, CROWN, get=fake_get)


@pytest.fixture(scope="module")
def toyota():
    return sources.toyota(ZIP, CROWN, get=fake_get)


@pytest.fixture
def con():
    return store.connect(":memory:")


def car(vin, price, miles=0, dist=0, **kw):
    return dict(vin=vin, year=2026, trim="Platinum", price=price, miles=miles, distance=dist, **kw)


def test_carfax_follows_every_page(carfax):
    raw = raw_pages("h")
    want = {l["vin"] for l in raw if l.get("certified") and (l.get("currentPrice") or l.get("listPrice"))
            and 2025 <= l["year"] <= 2026 and CROWN.matches(l["vin"])}
    assert len(json.loads((FIX / "h1.json").read_text())["listings"]) < len(raw)
    assert {l["vin"] for l in carfax} == want and {l["source"] for l in carfax} == {"carfax"}


def test_platinum_is_decided_by_vin_not_dealer_label(carfax):
    raw = [l for p in (1, 2, 3) for l in json.loads((FIX / f"h{p}.json").read_text())["listings"]]
    assert {l["vin"] for l in raw if l["trim"] == "Unspecified"}
    assert sources.norm_trim("Unspecified", "JTDAFAAF0T3000000") == "Platinum"
    assert sources.norm_trim("Platinum", "JTDAAAAF0T3000000") is None
    assert sum(l["trim"] == "Platinum" for l in carfax) == sum(sources.is_platinum(v) for v in {l["vin"] for l in carfax})


def test_toyota_normalizes_grades_and_resolves_every_dealer(toyota):
    raw = raw_toyota()
    assert len(toyota) == sum(1 for v in raw.values() if (v.get("price") or {}).get("sellingPrice"))
    assert {l["trim"] for l in toyota} <= {"XLE", "Limited", "Nightshade", "Platinum"} and "Platinum" in {l["trim"] for l in toyota}
    assert all(l["distance"] < sources.UNKNOWN_DISTANCE and l["state"] for l in toyota)
    rows = dealer_rows(TOYOTA)
    for l in toyota:
        v = raw[l["vin"]]
        assert l["price"] == v["price"]["sellingPrice"] and (l["city"], l["state"]) == rows[v["dealerCd"]]
    plat = [l for l in toyota if l["trim"] == "Platinum"]
    assert sum(l["accident"] for l in plat) == sum(bool(((raw[l["vin"]].get("carFaxReport") or {}).get("accident") or {}).get("hasAccidents")) for l in plat)


def test_merge_keeps_lowest_price_and_every_quote(con, carfax, toyota):
    run = store.record_run(con, ZIP, carfax + toyota, [])
    cars = {c["vin"]: c for c in store.merged(con, run)}
    both = {l["vin"] for l in carfax} & {l["vin"] for l in toyota}
    assert both
    for vin in both:
        cf = next(l["price"] for l in carfax if l["vin"] == vin)
        ty = next(l["price"] for l in toyota if l["vin"] == vin)
        assert cars[vin]["prices"] == {"carfax": cf, "toyota": ty} and cars[vin]["price"] == min(cf, ty)
        assert cars[vin]["url_exact"]
    assert len(cars) == len({l["vin"] for l in carfax + toyota})


def test_merge_takes_accident_from_either_source(con):
    a = sources.listing("carfax", "V", 2026, "Platinum", 50000, 1, 1, "", "", "", "", accident=True)
    b = sources.listing("toyota", "V", 2026, "Platinum", 49000, 1, 1, "", "", "", "")
    run = store.record_run(con, ZIP, [a, b], [])
    [c] = store.merged(con, run)
    assert c["accident"] and c["price"] == 49000


def listings(*pairs):
    return [dict(sources.listing("carfax", v, 2026, "Platinum", p, 1, 1, "", "", "GA", ""), trim="Platinum")
            for v, p in pairs]


def test_status_new_drop_gone_back_across_runs(con):
    r1 = store.record_run(con, "z", listings(("a", 50000), ("b", 48000)), [], ts="2026-01-01")
    c1 = store.merged(con, r1)
    assert store.status(con, r1, c1) == [] and {c["status"] for c in c1} == {"NEW"}
    r2 = store.record_run(con, "z", listings(("a", 49000)), [], ts="2026-01-02")
    c2 = store.merged(con, r2)
    assert store.status(con, r2, c2) == ["b"] and c2[0]["status"] == "DROP -1,000"
    r3 = store.record_run(con, "z", listings(("a", 49000), ("b", 48000)), [], ts="2026-01-03")
    c3 = {c["vin"]: c for c in store.merged(con, r3)}
    store.status(con, r3, list(c3.values()))
    assert c3["b"]["status"] == "BACK" and c3["a"]["status"] == ""


def test_partial_run_is_still_a_baseline_for_the_sources_it_covered(con):
    """A failing source must not cost the run its history: the subset rule in status() is what guards against
    a baseline that is missing a source, not the ok flag."""
    store.record_run(con, "z", listings(("a", 50000), ("b", 48000)), [], ts="2026-01-01")
    r2 = store.record_run(con, "z", listings(("a", 50000), ("b", 48000)), [["crown:toyota", "boom"]], ts="2026-01-02")
    assert con.execute("SELECT ok FROM runs WHERE id=?", (r2,)).fetchone()[0] == 1
    r3 = store.record_run(con, "z", listings(("a", 50000), ("b", 47000)), [], ts="2026-01-03")
    c3 = {c["vin"]: c for c in store.merged(con, r3)}
    assert store.status(con, r3, list(c3.values())) == []
    assert c3["b"]["status"] == "DROP -1,000" and c3["a"]["status"] == ""
    assert [p for _, p in store.price_history(con)["b"]] == [48000, 48000, 47000]


def test_change_detection_does_not_depend_on_the_ok_flag(con):
    """The report must label changes off the shared-source rule alone. Gating status() on ok meant one failing
    source left every car with no status, so the digest reported neither new cars nor price drops."""
    store.record_run(con, "z", listings(("a", 50000)), [], ts="2026-01-01")
    r2 = store.record_run(con, "z", listings(("a", 49000)), [], ts="2026-01-02")
    con.execute("UPDATE runs SET ok=0 WHERE id=?", (r2,))
    [c] = cli.build(con, r2, per_mile=0.25)["cars"]
    assert c["status"] == "DROP -1,000"


def test_connect_restores_the_ok_flag_on_runs_that_stored_listings(tmp_path):
    db = tmp_path / "c.db"
    con = store.connect(db)
    run = store.record_run(con, "z", listings(("a", 50000)), [["crown:carfax", "boom"]], ts="2026-01-01")
    empty = store.record_run(con, "z", [], [["crown:carfax", "boom"]], ts="2026-01-02")
    con.execute("UPDATE runs SET ok=0")  # how every row written under the old rule looks
    con.commit()
    con.close()
    con = store.connect(db)
    assert con.execute("SELECT ok FROM runs WHERE id=?", (run,)).fetchone()[0] == 1
    assert con.execute("SELECT ok FROM runs WHERE id=?", (empty,)).fetchone()[0] == 0


def test_a_run_that_stored_nothing_is_not_a_baseline(con):
    store.record_run(con, "z", listings(("a", 50000)), [], ts="2026-01-01")
    empty = store.record_run(con, "z", [], [["crown:carfax", "boom"]], ts="2026-01-02")
    assert con.execute("SELECT ok FROM runs WHERE id=?", (empty,)).fetchone()[0] == 0


def test_source_failures_counts_only_a_current_unbroken_streak(con):
    store.record_run(con, "z", listings(("a", 50000)), [["crown:carfax", "boom"]], ts="2026-01-01")
    store.record_run(con, "z", listings(("a", 50000)), [], ts="2026-01-02")
    store.record_run(con, "z", listings(("a", 50000)), [["crown:carfax", "boom"]], ts="2026-01-03")
    r4 = store.record_run(con, "z", listings(("a", 50000)),
                          [["crown:carfax", "boom"], ["crown:toyota", "boom"]], ts="2026-01-04")
    assert store.source_failures(con, r4) == {"crown:carfax": 2, "crown:toyota": 1}
    clean = store.record_run(con, "z", listings(("a", 50000)), [], ts="2026-01-05")
    assert store.source_failures(con, clean) == {}


class FakeSession:
    def __init__(self):
        self.urls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url):
        self.urls.append(url)
        return fake_get(url)


def browser(monkeypatch):
    """Replace the Chrome seam with a recorder; returns the list of sessions opened."""
    made = []

    def factory():
        made.append(FakeSession())
        return made[-1]

    monkeypatch.setattr(cli, "carfax_session", factory)
    return made


def test_one_browser_session_is_shared_by_every_carfax_fetch(tmp_path, monkeypatch):
    fake_sources(monkeypatch)
    made = browser(monkeypatch)
    assert cli.main(["--db", str(tmp_path / "c.db"), "--html", str(tmp_path / "r.html"),
                     "--sources", "carfax,toyota"]) == 0
    assert len(made) == 1, "both profiles share one session rather than launching Chrome each time"
    assert made[0].urls and all(u.startswith(sources.CARFAX_API) for u in made[0].urls)


def test_no_browser_is_opened_when_carfax_is_not_asked_for(tmp_path, monkeypatch):
    fake_sources(monkeypatch)
    made = browser(monkeypatch)
    assert cli.main(["--db", str(tmp_path / "c.db"), "--html", str(tmp_path / "r.html")]) == 0
    assert made == [], "the scheduled run must never need a browser for Carfax"


def test_augment_through_the_cli_joins_the_last_run_and_clears_its_error(tmp_path, monkeypatch, capsys):
    fake_sources(monkeypatch)
    db, page = tmp_path / "c.db", tmp_path / "r.html"
    args = ["--db", str(db), "--html", str(page), "--profiles", "crown"]

    def boom(*a, **kw):
        raise OSError("blocked")

    monkeypatch.setitem(sources.SOURCES, "carfax", boom)
    assert cli.main(args + ["--sources", "carfax,toyota"]) == 0
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    assert json.loads(con.execute("SELECT errors FROM runs").fetchone()["errors"]) == [["crown:carfax", "OSError: blocked"]]
    toyota_vins = con.execute("SELECT COUNT(DISTINCT vin) FROM listings").fetchone()[0]

    fake_sources(monkeypatch)
    made = browser(monkeypatch)
    capsys.readouterr()
    assert cli.main(args + ["--sources", "carfax", "--augment"]) == 0
    assert len(made) == 1
    assert con.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1, "an augment is not a new run"
    assert json.loads(con.execute("SELECT errors FROM runs").fetchone()["errors"]) == []
    assert con.execute("SELECT COUNT(DISTINCT vin) FROM listings").fetchone()[0] > toyota_vins
    assert {r[0] for r in con.execute("SELECT DISTINCT source FROM listings")} == {"carfax", "toyota"}
    assert "WARNING" not in capsys.readouterr().out


def test_a_block_partway_through_pagination_keeps_the_pages_already_fetched():
    """A 403 on a later page must not throw away the pages already fetched."""
    calls = {"n": 0}

    def get(url):
        calls["n"] += 1
        if calls["n"] == 1:
            return json.loads((FIX / "h1.json").read_text())
        raise sources.Blocked("403")

    with pytest.raises(sources.Blocked) as caught:
        sources.carfax(ZIP, CROWN, get=get)
    kept = caught.value.listings
    assert kept and all(l["source"] == "carfax" for l in kept)
    assert str(len(kept)) in str(caught.value), "the warning should say how much survived"


def test_a_block_on_the_very_first_page_keeps_nothing_and_still_raises():
    def get(url):
        raise sources.Blocked("403")

    with pytest.raises(sources.Blocked) as caught:
        sources.carfax(ZIP, CROWN, get=get)
    assert caught.value.listings == []


def test_scan_banks_a_partially_blocked_source_and_still_warns(con, monkeypatch):
    def partial(zip_code, prof, dealers=None, **kw):
        raise sources.Blocked("403 after 1 listing", listings=listings(("a", 50000)))

    monkeypatch.setitem(sources.SOURCES, "carfax", partial)
    run, errors = cli.scan(con, ZIP, [CROWN], ["carfax"])
    assert run is not None, "a partial haul is still worth a run"
    assert [c["vin"] for c in store.merged(con, run)] == ["a"]
    assert errors == [["crown:carfax", "Blocked: 403 after 1 listing"]]
    assert store.source_failures(con, run) == {"crown:carfax": 1}


def test_an_augment_that_partly_blocked_does_not_clear_the_error(con, monkeypatch):
    run = store.record_run(con, ZIP, listings(("z", 50000)), [["crown:carfax", "old"]], ts="2026-01-01")

    def partial(zip_code, prof, dealers=None, **kw):
        raise sources.Blocked("403 again", listings=listings(("a", 50000)))

    monkeypatch.setitem(sources.SOURCES, "carfax", partial)
    cli.scan(con, ZIP, [CROWN], ["carfax"], into=run)
    assert [e[0] for e in json.loads(con.execute("SELECT errors FROM runs WHERE id=?", (run,)).fetchone()["errors"])] \
        == ["crown:carfax"], "a source that only half worked has not recovered"
    assert {c["vin"] for c in store.merged(con, run)} == {"a", "z"}


def test_an_augment_records_its_own_failure_rather_than_leaving_a_stale_one(con, monkeypatch):
    """Otherwise the banner quotes the original run's error and the operator debugs the wrong transport."""
    run = store.record_run(con, ZIP, listings(("z", 50000)),
                           [["crown:carfax", "HTTPError: HTTP Error 403: Forbidden"],
                            ["crown:toyota_new", "untouched"]], ts="2026-01-01")

    def partial(zip_code, prof, dealers=None, **kw):
        raise sources.Blocked("403 on page 3 of 21, kept 50 listings", listings=listings(("a", 50000)))

    monkeypatch.setitem(sources.SOURCES, "carfax", partial)
    cli.scan(con, ZIP, [CROWN], ["carfax"], into=run)
    errs = json.loads(con.execute("SELECT errors FROM runs WHERE id=?", (run,)).fetchone()["errors"])
    assert ["crown:toyota_new", "untouched"] in errs, "a source the augment did not touch keeps its error"
    assert ["crown:carfax", "Blocked: 403 on page 3 of 21, kept 50 listings"] in errs
    assert len(errs) == 2


def test_carfax_sources_need_a_browser_and_are_out_of_the_daily_default():
    assert sources.BROWSER_SOURCES == {"carfax", "carfax_new"}
    assert set(cli.DAILY_SOURCES) == {"toyota", "toyota_new", "lexus_new"}
    assert not set(cli.DAILY_SOURCES) & sources.BROWSER_SOURCES, "a scheduled run must not need a browser session"
    assert sources.BROWSER_SOURCES < set(sources.SOURCES), "they stay reachable with --sources"


def test_scan_gives_the_browser_transport_only_to_the_sources_that_need_it(con, monkeypatch):
    seen = {}

    def record(name):
        def fn(zip_code, prof, dealers=None, **kw):
            seen[name] = kw.get("get")
            return []
        return fn

    for name in sources.SOURCES:
        monkeypatch.setitem(sources.SOURCES, name, record(name))
    sentinel = object()
    cli.scan(con, ZIP, [CROWN], ["carfax", "toyota"],
             get_for=lambda n: sentinel if n in sources.BROWSER_SOURCES else None)
    assert seen == {"carfax": sentinel, "toyota": None}


def test_augmenting_adds_to_the_last_run_rather_than_starting_a_new_one(con):
    """A Carfax-only run of its own would report 55 Crowns and compare against a baseline weeks old."""
    toyota_rows = [dict(l, source="toyota") for l in listings(("a", 50000), ("b", 48000))]
    run = store.record_run(con, ZIP, toyota_rows, [["crown:carfax", "HTTPError: 403"]], ts="2026-01-01")
    extra = listings(("b", 47000), ("c", 46000))
    same, errors = cli.scan(con, ZIP, [CROWN], [], into=run)
    assert same == run
    store.augment_run(con, run, extra, resolved=["crown:carfax"])
    assert con.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    cars = {c["vin"]: c for c in store.merged(con, run)}
    assert set(cars) == {"a", "b", "c"}, "the report must show the merged set, not just the augment"
    assert cars["b"]["price"] == 47000 and cars["b"]["prices"] == {"toyota": 48000, "carfax": 47000}


def test_augmenting_clears_the_error_of_a_source_that_has_now_succeeded(con):
    run = store.record_run(con, ZIP, listings(("a", 50000)),
                           [["crown:carfax", "HTTPError: 403"], ["crown:toyota_new", "boom"]], ts="2026-01-01")
    store.augment_run(con, run, listings(("b", 48000)), resolved=["crown:carfax"])
    row = con.execute("SELECT ok, errors FROM runs WHERE id=?", (run,)).fetchone()
    assert row["ok"] == 1
    assert json.loads(row["errors"]) == [["crown:toyota_new", "boom"]]
    assert store.source_failures(con, run) == {"crown:toyota_new": 1}


def test_augment_without_a_stored_run_is_an_error(tmp_path, capsys):
    assert cli.main(["--augment", "--db", str(tmp_path / "c.db"), "--html", str(tmp_path / "r.html")]) == 1
    assert "no runs stored yet" in capsys.readouterr().err


def test_a_challenge_handler_refuses_to_block_an_unattended_run(monkeypatch):
    monkeypatch.setattr(sources.sys.stdin, "isatty", lambda: False)
    assert sources.challenge_prompt(None) is None
    waited = []
    monkeypatch.setattr(sources.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: waited.append(True))
    page = FakePage([])
    assert sources.challenge_prompt(page) is page
    assert waited == [True] and page.fronted == 1


class FakePage:
    """Stands in for a Playwright page: answers evaluate() with queued {status, body} replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.urls = []
        self.fronted = 0

    def evaluate(self, script, url):
        self.urls.append(url)
        return self.replies.pop(0)

    def bring_to_front(self):
        self.fronted += 1


def test_page_get_reads_json_through_the_page(monkeypatch):
    page = FakePage([{"status": 200, "body": '{"listings": [], "totalPageCount": 2}'}])
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    assert sources.page_get(page, "https://helix.carfax.com/x")["totalPageCount"] == 2
    assert page.urls == ["https://helix.carfax.com/x"]


def test_a_block_message_does_not_carry_the_search_zip(monkeypatch):
    """Blocked messages are stored in the run and rendered into a report served on the LAN."""
    page = FakePage([{"status": 403, "body": "blocked"}])
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    with pytest.raises(sources.Blocked) as caught:
        sources.page_get(page, f"{sources.CARFAX_API}?zip=90210&radius=3000&page=1")
    assert "90210" not in str(caught.value) and "?" not in str(caught.value)


def test_page_get_hands_a_challenge_to_the_operator_then_retries(monkeypatch):
    page = FakePage([{"status": 403, "body": "blocked"}, {"status": 200, "body": '{"ok": 1}'}])
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    seen = []
    assert sources.page_get(page, "u", on_challenge=seen.append) == {"ok": 1}
    assert seen == [0] and len(page.urls) == 2


def test_page_get_gives_up_when_a_challenge_never_clears(monkeypatch):
    page = FakePage([{"status": 403, "body": "blocked"}] * 3)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    with pytest.raises(sources.Blocked):
        sources.page_get(page, "u", on_challenge=lambda attempt: None, attempts=3)
    assert len(page.urls) == 3


def test_page_get_does_not_wait_on_a_challenge_with_no_handler(monkeypatch):
    page = FakePage([{"status": 403, "body": "blocked"}])
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    with pytest.raises(sources.Blocked):
        sources.page_get(page, "u")
    assert len(page.urls) == 1, "an unattended run must fail fast, not loop on a challenge"


def test_page_get_paces_requests_so_a_scan_does_not_read_as_a_scrape(monkeypatch):
    page = FakePage([{"status": 200, "body": "{}"}] * 3)
    slept = []
    monkeypatch.setattr(sources.time, "sleep", slept.append)
    for _ in range(3):
        sources.page_get(page, "u", pace_s=0.4)
    assert slept == [0.4, 0.4, 0.4], "a hard IP block is worse than a slow scan"


def test_carfax_parses_the_same_listings_through_a_page_as_through_urllib(carfax):
    """The browser is only a transport: every parsing rule is reused unchanged."""
    pages = [{"status": 200, "body": json.dumps(json.loads((FIX / f"h{p}.json").read_text()))} for p in (1, 2, 3)]
    page = FakePage(pages)
    through_page = sources.carfax(ZIP, CROWN, get=lambda u: sources.page_get(page, u, pace_s=0))
    assert [l["vin"] for l in through_page] == [l["vin"] for l in carfax]
    assert all(u.startswith(sources.CARFAX_API) for u in page.urls)


def test_http_get_gives_up_on_4xx_but_retries_a_throttle(monkeypatch):
    tries = []

    def fail(code):
        def opener(req, timeout=None):
            tries.append(code)
            raise urllib.error.HTTPError(req.full_url, code, "no", {}, None)
        return opener

    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    monkeypatch.setattr(sources.urllib.request, "urlopen", fail(403))
    with pytest.raises(urllib.error.HTTPError):
        sources.http_get("https://example.test/x")
    assert len(tries) == 1, "a 403 means the same thing four times over"
    tries.clear()
    monkeypatch.setattr(sources.urllib.request, "urlopen", fail(429))
    with pytest.raises(urllib.error.HTTPError):
        sources.http_get("https://example.test/x")
    assert len(tries) == 4


def test_digest_escalates_a_source_that_keeps_failing(con):
    for day in range(1, 4):
        run = store.record_run(con, "z", listings(("a", 50000)), [["crown:carfax", "HTTPError: 403"]],
                               ts=f"2026-01-0{day}")
    payload = cli.build(con, run, per_mile=0.25)
    assert payload["run"]["failures"] == {"crown:carfax": 3}
    assert "failed: crown:carfax (3 runs running)" in cli.digest(payload)
    assert "(3 runs running)" in cli.text(payload)


def test_a_collinear_scan_loses_the_price_model_instead_of_crashing_the_report(con):
    """New cars all carry 0 miles, so a run left with one trim and one year has a constant column. The report
    must go without the model, as it already does when there are too few cars."""
    rows = [dict(car(f"v{i}", 50000 + i * 25), miles=0, condition="new", year=2026) for i in range(14)]
    assert analysis.fit(rows) is None
    stored = [dict(sources.listing("toyota_new", f"v{i}", 2026, "Platinum", 50000 + i * 25, 0, 5, "d", "c", "GA",
                                   "", condition="new"), trim="Platinum") for i in range(14)]
    run = store.record_run(con, ZIP, stored, [], ts="2026-01-01")
    payload = cli.build(con, run, per_mile=0.25)
    assert payload["model"] is None and len(payload["cars"]) == 14
    assert report.render(payload)


def test_rank_orders_by_weighted_cost_and_marks_pareto():
    a, b, c = car("a", 50000, 1000, 10), car("b", 49000, 20000, 900), car("c", 51000, 2000, 20)
    ranked = analysis.rank([a, b, c], per_mile=0.25)
    assert [x["vin"] for x in ranked] == ["a", "c", "b"]
    assert a["pareto"] and b["pareto"] and not c["pareto"]


def synthetic(n=80, ms_discount=3000, seed=1):
    rng = random.Random(seed)
    base = {"XLE": 38000, "Limited": 43000, "Nightshade": 45000, "Platinum": 52000}
    cars = []
    for i in range(n):
        trim, year, miles = rng.choice(list(base)), rng.choice([2025, 2026]), rng.randint(0, 40000)
        state = ["GA", "MS", "TX", "FL"][i % 4]
        price = base[trim] + (2000 if year == 2026 else 0) - 0.15 * miles + rng.gauss(0, 300)
        price -= ms_discount if state == "MS" else 0
        cars.append(dict(vin=f"v{i}", trim=trim, year=year, miles=miles, price=round(price), state=state,
                         distance=100 * (i % 4)))
    return cars


def test_fit_recovers_known_trim_year_and_mileage_effects():
    model = analysis.fit(synthetic(ms_discount=0))
    coef = model["coef"]
    assert abs(coef["trim:Platinum"] - 14000) < 400
    assert abs(coef["year:2026"] - 2000) < 400
    assert abs(coef["per_1k_miles"] + 150) < 20


def test_by_state_surfaces_the_cheap_state_first():
    cars = synthetic(ms_discount=3000)
    analysis.fit(cars)
    states = analysis.by_state(cars)
    assert states[0]["state"] == "MS" and states[0]["median_resid"] < -1500
    assert all(s["median_resid"] > -1500 for s in states[1:])


def test_fit_refuses_too_few_cars():
    assert analysis.fit(synthetic(n=6)) is None


def test_report_embeds_data_without_breaking_out_of_script():
    html = report.render({"x": "</script><script>alert(1)</script>"})
    assert html.count("</script>") == 1 and "<\\/script>" in html


def test_cli_end_to_end_writes_db_and_page(tmp_path, monkeypatch, capsys):
    fake_sources(monkeypatch)
    db, page = tmp_path / "c.db", tmp_path / "r.html"
    assert cli.main(["--db", str(db), "--html", str(page), "--profiles", "crown",
                     "--sources", "carfax,toyota,carfax_new,toyota_new"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"Platinum: \d+ CPO, \d+ new", out) and "WARNING" not in out
    con = sqlite3.connect(db)
    cpo = {l["vin"] for l in sources.carfax(ZIP, CROWN, get=fake_get) + sources.toyota(ZIP, CROWN, get=fake_get, dealers={})}
    assert con.execute("SELECT COUNT(DISTINCT vin) FROM listings WHERE condition='cpo'").fetchone()[0] == len(cpo)
    assert con.execute("SELECT COUNT(DISTINCT vin) FROM listings WHERE condition='new'").fetchone()[0] > 600
    assert con.execute("SELECT COUNT(*) FROM dealers").fetchone()[0] > 0
    assert next(iter(cpo)) in page.read_text()
    assert cli.main(["--db", str(db), "--html", str(page), "--report-only", "--profiles", "crown"]) == 0


def test_cli_partial_failure_is_recorded_and_warned(tmp_path, monkeypatch, capsys):
    def boom(*a, **kw):
        raise OSError("blocked")
    fake_sources(monkeypatch)
    monkeypatch.setitem(sources.SOURCES, "toyota", boom)
    db = tmp_path / "c.db"
    assert cli.main(["--db", str(db), "--html", str(tmp_path / "r.html"), "--profiles", "crown",
                     "--sources", "carfax,toyota"]) == 0
    assert "WARNING: crown:toyota failed: OSError: blocked" in capsys.readouterr().out
    assert sqlite3.connect(db).execute("SELECT ok FROM runs").fetchone()[0] == 1


def test_pareto_only_compares_within_a_trim():
    plat = car("p", 50000, 1000, 10)
    xle = dict(car("x", 38000, 500, 5), trim="XLE")
    analysis.rank([plat, xle], 0.25)
    assert plat["pareto"] and xle["pareto"]


def test_carfax_new_reads_new_listings_with_first_seen():
    new = sources.carfax_new(ZIP, CROWN, get=fake_get)
    assert new and {l["condition"] for l in new} == {"new"}
    assert all(l["listed_since"] and not l["accident"] for l in new)
    assert {l["vin"] for l in new} <= {l["vin"] for l in raw_pages("hn")}


def test_toyota_cpo_carries_acquired_date_and_msrp(toyota):
    raw = raw_toyota()
    dated = [l for l in toyota if raw[l["vin"]].get("acquiredDate")]
    assert dated
    for l in dated:
        assert l["listed_since"] == raw[l["vin"]]["acquiredDate"][:10] and l["msrp"] == raw[l["vin"]]["price"].get("totalMsrp")


def test_parse_tcom_skips_presold_and_prefers_dealer_price():
    got = {l["vin"]: l for l in sources.parse_tcom(TCOM, ZIP, CROWN, {})}
    presold = {v["vin"] for v in TCOM if v["isPreSold"]}
    assert presold and not presold & got.keys()
    assert {l["condition"] for l in got.values()} == {"new"} and {l["year"] for l in got.values()} <= {2026, 2027}
    for v in TCOM:
        p = v["price"]
        if v["vin"] in got and p["advertizedPrice"]:
            assert got[v["vin"]]["price"] == int(p["advertizedPrice"]) and got[v["vin"]]["msrp"] == p["totalMsrp"]


def test_toyota_new_resolves_known_dealer_locations():
    new = sources.toyota_new(ZIP, CROWN, get=fake_get, dealers={}, fetch=lambda z, **kw: copy.deepcopy(TCOM))
    rows = dealer_rows(TOYOTA)
    by = {v["vin"]: v for v in TCOM}
    located = [l for l in new if by[l["vin"]].get("dealerCd") in rows]
    assert len(located) > len(new) / 2
    assert all((l["city"], l["state"]) == rows[by[l["vin"]]["dealerCd"]] for l in located)


def test_old_database_is_migrated(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.executescript("""CREATE TABLE runs (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, zip TEXT NOT NULL,
        ok INTEGER NOT NULL, errors TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE listings (run_id INTEGER NOT NULL, source TEXT NOT NULL, vin TEXT NOT NULL, year INTEGER,
        trim TEXT, price INTEGER, miles INTEGER, distance INTEGER, dealer TEXT, city TEXT, state TEXT, url TEXT,
        one_owner INTEGER, accident INTEGER, PRIMARY KEY (run_id, source, vin));
        INSERT INTO runs VALUES (1, '2026-09-18T00:00:00+00:00', '00000', 1, '[]');
        INSERT INTO listings VALUES (1, 'carfax', 'V', 2026, 'Platinum', 50000, 1, 1, '', '', 'GA', '', 0, 0);""")
    old.commit()
    con = store.connect(db)
    [c] = store.merged(con, 1)
    assert c["condition"] == "cpo" and c["listed_since"] is None and c["msrp"] is None


def test_dealer_cache_round_trips(con):
    store.save_dealers(con, ZIP, {"10130": ("Example Toyota", "Springfield", "IL", 7, "https://dealer.example/used")})
    assert store.load_dealers(con, ZIP) == {"10130": ("Example Toyota", "Springfield", "IL", 7, "https://dealer.example/used")}
    assert store.load_dealers(con, "90210") == {}


def test_trend_splits_new_and_cpo_and_ignores_accidents(con):
    ls = listings(("a", 50000), ("b", 40000))
    ls[1]["accident"] = True
    ls.append(dict(sources.listing("carfax_new", "n", 2026, "", 58000, 0, 5, "", "", "GA", "", condition="new"),
                   trim="Platinum"))
    store.record_run(con, "z", ls, [], ts="2026-01-01")
    [t] = report.trend(con)
    assert t["cpo"] == {"median": 50000, "min": 50000, "n": 1} and t["new"]["median"] == 58000


def test_days_listed_counts_from_earliest_source_date(tmp_path, monkeypatch):
    fake_sources(monkeypatch)
    con = store.connect(tmp_path / "c.db")
    run, _ = cli.scan(con, ZIP, [CROWN], ["carfax", "toyota"])
    payload = cli.build(con, run)
    run_day = date.fromisoformat(payload["run"]["ts"][:10])
    raw = raw_toyota()
    dated = [c for c in payload["cars"] if c["vin"] in raw and raw[c["vin"]].get("acquiredDate")]
    assert dated
    for c in dated:
        assert c["days"] == (run_day - date.fromisoformat(c["listed_since"])).days
        assert c["listed_since"] <= raw[c["vin"]]["acquiredDate"][:10]


def test_dealer_lookup_stops_after_a_full_sweep():
    calls = []

    def get(url):
        calls.append(url)
        return fake_get(url)
    cache = {}
    sources.toyota_dealers(ZIP, {"no-such-dealer"}, get, cache)
    swept = len(calls)
    assert sources.SWEPT in cache and swept > 1
    sources.toyota_dealers(ZIP, {"no-such-dealer"}, get, cache)
    assert len(calls) == swept


def test_subset_run_is_not_a_baseline_for_a_full_run(con):
    full = listings(("a", 50000)) + [dict(l, source="toyota_new", condition="new") for l in listings(("n", 58000))]
    store.record_run(con, "z", full, [], ts="2026-01-01")
    r2 = store.record_run(con, "z", listings(("a", 50000)), [], ts="2026-01-02")
    c2 = store.merged(con, r2)
    assert store.status(con, r2, c2) == [] and c2[0]["status"] == ""
    r3 = store.record_run(con, "z", full, [], ts="2026-01-03")
    c3 = store.merged(con, r3)
    assert store.status(con, r3, c3) == [] and all(c["status"] == "" for c in c3)


def test_days_listed_falls_back_to_first_scan_that_saw_the_car(tmp_path):
    con = store.connect(tmp_path / "c.db")
    new = dict(sources.listing("toyota_new", "N", 2026, "", 58000, 0, 5, "", "", "GA", "", condition="new"),
               trim="Platinum")
    store.record_run(con, "z", [new], [], ts="2026-09-01T00:00:00+00:00")
    r2 = store.record_run(con, "z", [new], [], ts="2026-09-11T00:00:00+00:00")
    [c] = cli.build(con, r2, per_mile=0.25)["cars"]
    assert c["listed_since"] == "2026-09-01" and c["days"] == 10 and c["days_from_scan"]


def test_delivery_is_free_nearby_then_shipping_plus_inspection():
    d = analysis.Delivery()
    assert d.cost(0) == 0 and d.cost(200) == 0
    assert d.cost(201) == 500 + 200
    assert d.cost(777) == 350 + 0.60 * 777 + 200
    near, far = car("n", 51000, 1000, 7), car("f", 50000, 1000, 777)
    assert [x["vin"] for x in analysis.rank([far, near], 0.25, d)] == ["n", "f"]
    assert far["delivery"] == 1016 and near["delivery"] == 0


def test_market_per_mile_reads_the_cpo_mileage_slope():
    cars = [dict(c, condition="cpo") for c in synthetic(ms_discount=0)]
    assert abs(analysis.market_per_mile(cars) - 0.15) < 0.02
    assert analysis.market_per_mile(cars[:5]) == 0.15
    assert all("resid" not in c for c in cars)


def test_build_defaults_to_market_mileage_rate(tmp_path, monkeypatch):
    fake_sources(monkeypatch)
    con = store.connect(tmp_path / "c.db")
    run, _ = cli.scan(con, ZIP, [CROWN], ["carfax", "toyota"])
    w = cli.build(con, run)["weights"]
    assert w["per_mile_source"] == "market" and 0.05 < w["per_mile"] < 0.3
    assert cli.build(con, run, per_mile=0.4)["weights"] == dict(w, per_mile=0.4, per_mile_source="flag")


def test_carfax_reads_doc_fee_value_and_followers(carfax):
    assert sum(l["doc_fee"] is not None for l in carfax) > len(carfax) / 2
    assert any(l["value"] for l in carfax) and all(l["followers"] is not None for l in carfax)
    assert sources.doc_fee([{"feeType": "document_fee", "fee": 699}]) == 699
    assert sources.doc_fee(None) is None


def test_fees_come_from_listing_then_dealer_then_median():
    a = dict(car("a", 1, dist=1), dealer="Toyota of Waco", doc_fee=150)
    b = dict(car("b", 1, dist=1), dealer="Toyota Of Waco", doc_fee=None)
    c = dict(car("c", 1, dist=1), dealer="Elsewhere Toyota", doc_fee=None)
    d = dict(car("d", 1, dist=1), dealer="Third", doc_fee=850)
    analysis.impute_fees([a, b, c, d])
    assert (a["fee"], a["fee_source"]) == (150, "listing")
    assert (b["fee"], b["fee_source"]) == (150, "dealer")
    assert (c["fee"], c["fee_source"]) == (500, "median")


def test_no_fee_anywhere_falls_back_to_a_typical_fee_not_zero():
    """$0 is the one figure certainly wrong, and it silently drops the fee out of effective cost."""
    cars = [car("a", 50000), car("b", 51000)]
    analysis.impute_fees(cars)
    assert all(c["fee"] == analysis.TYPICAL_DOC_FEE and c["fee_source"] == "typical" for c in cars)
    assert analysis.TYPICAL_DOC_FEE > 0
    priced = analysis.rank([car("c", 50000)], per_mile=0, typical_fee=600)
    assert priced[0]["cost"] == 50600


def test_fee_is_part_of_effective_cost():
    cheap_fee = dict(car("x", 50000), doc_fee=100)
    dear_fee = dict(car("y", 49500), doc_fee=899)
    assert [c["vin"] for c in analysis.rank([dear_fee, cheap_fee], 0.0)] == ["x", "y"]


def test_leverage_counts_each_signal_and_says_why():
    old = dict(car("o", 52000), dealer="Big", days=130, cut=1000,
               prices={"carfax": 54000, "toyota": 52000}, value=50000, resid=3000, followers=0)
    fresh = dict(car("f", 52000), dealer="Small", days=3, history=[["t2", 52000]], prices={"toyota": 52000},
                 followers=9)
    fleet = [dict(car(f"s{i}", 50000), dealer="Big") for i in range(4)]
    analysis.leverage([old, fresh] + fleet, sigma=1500)
    assert old["leverage"] == 2 + 1 + 1 + 1 + 1 + 1
    assert any("130 days" in w for w in old["leverage_why"]) and any("$2,000 higher" in w for w in old["leverage_why"])
    assert fresh["leverage"] == -1 and fresh["leverage_why"] == ["9 shoppers following it"]


def test_days_counted_from_our_own_scans_do_not_earn_leverage():
    c = dict(car("n", 58000), days=200, days_from_scan=True)
    analysis.leverage([c])
    assert c["leverage"] == 0


def test_leverage_ignores_pennies_and_counts_one_cut_once():
    tiny = dict(car("t", 50000), cut=1, prices={"carfax": 50001, "toyota": 50000})
    same = dict(car("s", 50000), cut=4000, prices={"carfax": 54000, "toyota": 50000})
    analysis.leverage([tiny, same])
    assert tiny["leverage"] == 0 and tiny["leverage_why"] == []
    assert same["leverage"] == 1 and len(same["leverage_why"]) == 2


def test_a_new_cheaper_source_is_not_a_price_cut(con):
    day1 = [dict(l, source="toyota") for l in listings(("m", 57990))]
    store.record_run(con, "z", day1, [], ts="2026-01-01")
    day2 = day1 + listings(("m", 53572))
    r2 = store.record_run(con, "z", day2, [], ts="2026-01-02")
    assert store.source_cuts(con, r2) == {"m": 0}
    day3 = [dict(day1[0], price=55000)] + listings(("m", 53572))
    r3 = store.record_run(con, "z", day3, [], ts="2026-01-03")
    assert store.source_cuts(con, r3) == {"m": 2990}


@pytest.mark.parametrize("raw,hint,want", [
    ("OXYGEN WHITE/BLACK", "White", ("Oxygen White / Black roof", "White", True)),
    ("BLACK(227)/RED(3U5)", "Red", ("Finish Line Red / Black roof", "Red", True)),
    ("BLACK(227)/METAL(1L5)", "Blue", ("Heavy Metal / Black roof", "Gray", True)),
    ("Heavy Metal with Black bi-tone [extra_cost_color]", "Gray", ("Heavy Metal / Black roof", "Gray", True)),
    ("HEAVY METAL/BLACK", "Blue", ("Heavy Metal / Black roof", "Gray", True)),
    ("Storm Cloud\xa0[illustrative]", "Gray", ("Storm Cloud", "Gray", False)),
    ("BRONZE AGE*", "Tan", ("Bronze Age", "Bronze", False)),
    ("Bronze Age [extra_cost_color]", "Brown", ("Bronze Age", "Bronze", False)),
    ("Inked", "Black", ("Inked", "Black", False)),
    (None, "Red", ("Red", "Red", False)),
    (None, "Unspecified", (None, None, False)),
])
def test_paint_names_normalize_across_sources(raw, hint, want):
    assert sources.exterior(raw, hint) == want


def test_interior_ignores_a_wrong_source_family():
    assert sources.interior("Saddle Tan leather trim", "Black") == "Tan"
    assert sources.interior("BLACK(TSUYASUMI)") == "Black"


def test_every_source_yields_colors(carfax, toyota):
    new = sources.parse_tcom(TCOM, ZIP, CROWN, {})
    for ls in (carfax, toyota, new):
        assert sum(l["ext_family"] is not None for l in ls) > 0.9 * len(ls)


def test_merge_prefers_the_named_paint_over_a_generic_color(con):
    a = sources.listing("carfax", "V", 2026, "Platinum", 50000, 1, 1, "", "", "", "", ext=("Red", "Red", False))
    b = sources.listing("toyota", "V", 2026, "Platinum", 51000, 1, 1, "", "", "", "",
                        ext=("Finish Line Red / Black roof", "Red", True))
    [c] = store.merged(con, store.record_run(con, "z", [a, b], []))
    assert (c["ext_color"], c["ext_family"], c["two_tone"], c["price"]) == ("Finish Line Red / Black roof", "Red", True, 50000)


DEALER_FEES = [{"feeType": "document_fee", "fee": 2937}, {"feeType": "DEALER BENEFITS (OPTIONAL)", "fee": 1674},
               {"feeType": "ELECTRONIC FILING FEE", "fee": 268}, {"feeType": "DOCUMENTATION FEE", "fee": 995}]


def test_carfax_fee_total_is_split_into_items_and_optional_is_not_owed():
    owed, items = sources.parse_fees(DEALER_FEES)
    assert owed == 995 + 268
    assert items == [("DEALER BENEFITS (OPTIONAL)", 1674, "optional"), ("ELECTRONIC FILING FEE", 268, "filing"),
                     ("DOCUMENTATION FEE", 995, "doc")]
    assert sources.parse_fees([{"feeType": "document_fee", "fee": 900}, {"feeType": "Doc Fee", "fee": 100}]) == \
        (900, [("Doc and other fees", 900, "doc")])
    assert sources.parse_fees(None) == (None, [])


@pytest.mark.parametrize("name,cat", [
    ("Dealer Service & E Filing Fees", "suspect"), ("Pre-Delivery Service Charge", "suspect"),
    ("Dealer Processing Charge", "suspect"), ("Electronic Registration Filing Fee", "filing"),
    ("Document & Other Fees", "doc"), ("DOC FEE", "doc"), ("Theft Deterrent Package", "optional"),
    ("Mystery Line", "suspect"),
])
def test_fee_categories(name, cat):
    assert sources.fee_category(name) == cat


def test_fee_flags_say_what_to_refuse_and_question():
    c = dict(car("b", 50000), fees_json=json.dumps(sources.parse_fees(DEALER_FEES)[1]
                                                    + [["Pre-Delivery Service Charge", 399, "suspect"]]))
    hi = dict(car("h", 50000), fees_json=json.dumps([["Doc Fee", 1494, "doc"]]))
    analysis.fee_flags([c, hi])
    assert c["fee_flags"] == ["refuse: DEALER BENEFITS (OPTIONAL) $1,674 (listed as optional)",
                              "push back: Pre-Delivery Service Charge $399"]
    assert hi["fee_flags"] == ["high doc fee: $1,494"]


def test_tcom_addons_pick_out_protection_and_dealer_extras():
    addons = [a for v in TCOM for a in sources.tcom_addons(v)]
    names = {n for n, _, _ in addons}
    assert any("TOYOGUARD" in n for n in names) and all(cat == "addon" for _, _, cat in addons)
    assert not any("Floor Mats" in n for n in names)


def test_new_discount_is_the_flexible_quarter():
    cars = [dict(car(f"n{i}", 58000 - 100 * i), condition="new", msrp=58000) for i in range(8)]
    assert analysis.new_discount(cars) == pytest.approx(600 / 58000)
    assert analysis.new_discount(cars[:3]) == 0.0


def test_offer_never_exceeds_asking_and_scales_with_leverage():
    soft = dict(car("s", 50000), expected=49000, value=48000, leverage=3, fee=500)
    hard = dict(car("h", 50000), expected=52000, value=53000, leverage=0, fee=500)
    huge = dict(car("x", 50000), expected=50000, leverage=9, fee=500)
    analysis.targets([soft, hard, huge])
    assert soft["fair"] == 48500 and soft["offer"] == 47000
    assert hard["fair"] == 50000 and hard["offer"] == 50000
    assert huge["offer"] == 47500
    assert soft["otd_target"] == 47500


def test_new_car_offer_uses_msrp_and_drops_dealer_installed_options():
    c = dict(car("n", 59000), condition="new", msrp=59000, expected=58000, leverage=0,
             fee_items=[["Dealer-installed options", 1500, "addon"]])
    analysis.targets([c], discount=0.01)
    assert c["fair"] == round(median([58000, round(59000 * 0.99)])) - 1500
    assert any("1,500 dealer-installed" in w for w in c["offer_why"])


def test_new_discount_ignores_cars_whose_price_is_only_msrp():
    real = [dict(car(f"r{i}", 57000), condition="new", msrp=58000) for i in range(8)]
    fill = [dict(car(f"f{i}", 58000), condition="new", msrp=58000, msrp_only=True) for i in range(40)]
    assert analysis.new_discount(real + fill) == pytest.approx(1000 / 58000)


def test_parse_tcom_marks_msrp_fallback_prices():
    got = sources.parse_tcom(TCOM, ZIP, CROWN, {})
    by = {v["vin"]: v for v in TCOM}
    for l in got:
        p = by[l["vin"]]["price"]
        assert l["msrp_only"] == (not (p.get("advertizedPrice") or p.get("sellingPrice") or p.get("nonSpAdvertizedPrice")))
    assert any(l["msrp_only"] for l in got) and not all(l["msrp_only"] for l in got)


def test_a_real_dealer_price_on_another_site_clears_msrp_only(con):
    tc = sources.listing("toyota_new", "N", 2026, "Platinum", 58000, 0, 5, "", "", "", "", condition="new",
                         msrp=58000, msrp_only=True)
    cf = sources.listing("carfax_new", "N", 2026, "Platinum", 56900, 0, 5, "", "", "", "", condition="new")
    [c] = store.merged(con, store.record_run(con, "z", [tc, cf], []))
    assert c["price"] == 56900 and not c["msrp_only"]


def test_digest_reports_new_platinums_drops_and_failures():
    def c(vin, status, price, **kw):
        return dict(car(vin, price), status=status, cost=price, condition="cpo", city="Waco", state="TX", dealer="D", **kw)
    base = {"run": {"errors": []}, "profile": {"focus": ["Platinum"], "title": "Crown"}}
    assert cli.digest(dict(base, cars=[c("a", "", 50000)])) is None
    msg = cli.digest(dict(base, cars=[c("a", "NEW", 50000), c("b", "NEW", 46000), c("d", "DROP -500", 49000),
                                      c("x", "NEW", 1, accident=True)]))
    assert msg == "Crown: 2 new (best $46,000 CPO, Waco TX); 1 price drop"
    assert cli.digest(dict(base, run={"errors": [["crown:toyota_new", "boom"]]}, cars=[])) == "Crown: failed: crown:toyota_new"


def test_notify_only_fires_when_something_changed(tmp_path, monkeypatch):
    fake_sources(monkeypatch)
    sent = []
    monkeypatch.setattr(cli, "notify", lambda m, h: sent.append(m))
    args = ["--db", str(tmp_path / "c.db"), "--html", str(tmp_path / "r.html"), "--notify", "--sources", "carfax,toyota", "--profiles", "crown"]
    cli.main(args)
    cli.main(args)
    assert len(sent) == 1 and re.match(r"Toyota Crown Platinum: \d+ new \(best \$[\d,]+ CPO, ", sent[0])


@pytest.mark.parametrize("labels,want", [
    (["Personal Use"], "Personal"), (["Personal Lease"], "Lease"), (["Personal Use", "Personal Lease"], "Lease"), (["Rental Use"], "Rental"),
    (["Fleet"], "Fleet/corporate"), (["Corporate Use"], "Fleet/corporate"), (["Commercial Use"], "Commercial"),
    (["Personal Use", "Rental"], "Rental"), (["Vehicle Use", None], None), (["Multiple Use"], "Multiple"),
])
def test_prior_use_normalizes_to_the_most_concerning(labels, want):
    assert sources.prior_use(labels) == want


def test_sources_carry_prior_use(carfax, toyota):
    for ls in (carfax, toyota):
        assert sum(l["prior_use"] is not None for l in ls) > len(ls) / 2
        assert any(l["prior_use"] == "Rental" for l in ls)
    assert {l["prior_use"] for l in sources.parse_tcom(TCOM, ZIP, CROWN, {})} == {"New"}


def test_merge_keeps_the_most_concerning_prior_use(con):
    a = sources.listing("carfax", "V", 2026, "Platinum", 50000, 1, 1, "", "", "", "", use="Personal")
    b = sources.listing("toyota", "V", 2026, "Platinum", 51000, 1, 1, "", "", "", "", use="Rental")
    [c] = store.merged(con, store.record_run(con, "z", [a, b], []))
    assert c["prior_use"] == "Rental"


def test_es_profile_keeps_only_the_300h_and_decodes_trim_from_the_vin():
    cf = sources.carfax(ZIP, ES300H, get=fake_get)
    assert cf and all(l["vin"][4:7] == "A1C" and l["model"] == "es300h" for l in cf)
    assert {l["trim"] for l in cf} <= {"Luxury", "Ultra Luxury", "Base / F Sport Design", "F Sport Handling", "Base"}
    assert all(l["trim"] == "Luxury" for l in cf if l["vin"].startswith("58AEA1C"))
    assert all(l["trim"] == "Ultra Luxury" for l in cf if l["vin"].startswith("58AFA1C"))
    assert any(l["prior_use"] == "Lease" for l in cf)


def test_es_certified_uses_the_lexus_series_and_lexus_dealers():
    dealers = {}
    ty = sources.toyota(ZIP, ES300H, get=fake_get, dealers=dealers)
    assert len(ty) > 50 and all(l["distance"] < sources.UNKNOWN_DISTANCE and l["state"] for l in ty)
    assert any(code.startswith("6") for code in dealers)


def test_both_profiles_write_their_own_pages(tmp_path, monkeypatch, capsys):
    fake_sources(monkeypatch)
    page = tmp_path / "report.html"
    assert cli.main(["--db", str(tmp_path / "c.db"), "--html", str(page), "--sources", "carfax,toyota"]) == 0
    out = capsys.readouterr().out
    assert "== Toyota Crown Platinum ==" in out and "== Lexus ES 300h Luxury / Ultra Luxury ==" in out
    assert "WARNING" not in out
    es = (tmp_path / "report-es300h.html").read_text()
    assert '"key":"es300h"' in es and '"miles":[10000,25000]' in es and "report-crown.html" in es
    assert page.read_text() == (tmp_path / "report-crown.html").read_text()
    con = sqlite3.connect(tmp_path / "c.db")
    assert dict(con.execute("SELECT model, COUNT(DISTINCT vin) FROM listings GROUP BY model").fetchall()).keys() == {
        "crown", "es300h", "es350h", "es350e"}


def test_profiles_do_not_see_each_others_cars_in_change_detection(tmp_path, monkeypatch):
    fake_sources(monkeypatch)
    con = store.connect(tmp_path / "c.db")
    cli.scan(con, ZIP, [CROWN], ["carfax"])
    run, _ = cli.scan(con, ZIP, [CROWN, ES300H], ["carfax"])
    crown = cli.build(con, run, CROWN)
    es = cli.build(con, run, ES300H)
    assert crown["gone"] == [] and all(c["status"] == "" for c in crown["cars"])
    assert {c["status"] for c in es["cars"]} == {"NEW"} and {c["model"] for c in es["cars"]} == {"es300h"}


def test_dealer_url_prefers_the_certified_inventory_page():
    def org(*urls):
        return {"primaryContact": [{"uricommunication": [{"uriid": {"value": u}} for u in urls]}]}
    assert sources.dealer_url(org("https://d.com", "https://d.com/new-inventory/index.htm?",
                                  "https://d.com/l-certified-inventory/index.htm?")) == "https://d.com/l-certified-inventory/index.htm?"
    assert sources.dealer_url(org("https://d.com/contact.htm", "https://d.com")) == "https://d.com"
    assert sources.dealer_url({}) is None


def test_lexus_cars_never_link_to_a_toyota_page():
    ty = sources.toyota(ZIP, ES300H, get=fake_get, dealers={})
    assert ty and not any("toyotacertified.com" in l["url"] for l in ty)
    assert all(not l["url_exact"] for l in ty)
    cr = sources.toyota(ZIP, CROWN, get=fake_get, dealers={})
    assert all(l["url_exact"] and "toyotacertified.com/content/tcuv" in l["url"] for l in cr)


def test_merge_prefers_an_exact_listing_link_over_a_dealer_page(con):
    lx = sources.listing("toyota", "V", 2025, "", 53999, 1, 30, "Example Lexus", "", "", "https://dealer.example/l-certified-inventory/",
                         url_exact=False, profile=ES300H)
    cf = sources.listing("carfax", "V", 2025, "", 54500, 1, 30, "Example Lexus", "", "", "https://www.carfax.com/vehicle/V", profile=ES300H)
    [c] = store.merged(con, store.record_run(con, "z", [lx, cf], []), "es300h")
    assert c["price"] == 53999 and c["url"] == "https://www.carfax.com/vehicle/V" and c["url_exact"]


def test_every_car_keeps_a_dealer_inventory_fallback(carfax):
    assert sum(bool(l["dealer_url"]) for l in carfax) > len(carfax) / 2
    lx = sources.listing("toyota", "V", 2025, "", 53999, 1, 30, "N", "", "", "https://d.example/l-certified/", url_exact=False,
                         dealer_url="https://d.example/l-certified/", profile=ES300H)
    cf = sources.listing("carfax", "V", 2025, "", 54500, 1, 30, "N", "", "", "https://www.carfax.com/vehicle/V", profile=ES300H)
    con = store.connect(":memory:")
    [c] = store.merged(con, store.record_run(con, "z", [lx, cf], []), "es300h")
    assert c["url"].startswith("https://www.carfax.com/") and c["dealer_url"] == "https://d.example/l-certified/"


def test_configured_zip_prefers_env_then_config_file(tmp_path):
    cfg = tmp_path / "c.json"
    assert cli.configured_zip({}, cfg) is None
    cfg.write_text(json.dumps({"zip": "11111"}))
    assert cli.configured_zip({}, cfg) == "11111"
    assert cli.configured_zip({"CARFINDATRON_ZIP": "22222"}, cfg) == "22222"


def test_scan_without_a_zip_refuses(monkeypatch, capsys):
    monkeypatch.delenv("CARFINDATRON_ZIP")
    assert cli.main(["--sources", "carfax"]) == 2
    assert "no search ZIP" in capsys.readouterr().err


def test_home_zip_is_not_in_any_tracked_file():
    """The real origin comes from the developer's own config at run time; it is never written into this test."""
    home = cli.configured_zip(config=REAL_CONFIG, env={})
    if not home:
        pytest.skip("no local config, so nothing to protect")
    import subprocess
    root = Path(__file__).resolve().parent.parent
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root,
                           capture_output=True, text=True, check=True).stdout.split()
    leaks = [f for f in files if (root / f).is_file() and home in (root / f).read_text(errors="ignore")]
    assert leaks == []


@pytest.mark.parametrize("raw,want", [
    ("2026-09-04", "2026-09-04"), ("2026-09-04T05:32:57.332Z", "2026-09-04"), ("09/08/2026", "2026-09-08"),
    ("9/8/2026", "2026-09-08"), ("", None), (None, None), ("not a date", None),
])
def test_iso_date_accepts_both_formats_sources_send(raw, want):
    assert sources.iso_date(raw) == want


def test_listing_normalizes_a_us_format_date():
    l = sources.listing("toyota", "V", 2025, "", 1, 1, 1, "", "", "", "", listed_since="09/08/2026")
    assert l["listed_since"] == "2026-09-08"


def test_build_survives_a_us_format_date_already_in_the_database(tmp_path):
    con = store.connect(tmp_path / "c.db")
    row = dict(sources.listing("toyota", "JTDAFAAF0T3000001", 2026, "", 50000, 10, 5, "D", "C", "GA", ""),
               trim="Platinum", listed_since="09/08/2026")
    run = store.record_run(con, ZIP, [row], [], ts="2026-09-30T00:00:00+00:00")
    [c] = cli.build(con, run)["cars"]
    assert c["listed_since"] == "2026-09-08" and c["days"] == 22


TCOM_VARIABLES = {"operationName": "getVehicles",
                  "query": "query getVehicles($distance: Int) { locateVehiclesByZip { vehicleSummary { vin } } }",
                  "variables": {"zipCode": "10001", "distance": 20, "pageNo": 1, "pageSize": 250, "interiorMedia": True}}
TCOM_INLINE = {"query": "query { locateVehiclesByZip(zipCode: \"10001\", pageNo: 1, pageSize: 250, distance: 20, interiorMedia: true) { vehicleSummary { vin } } }"}


def test_tcom_page_sets_distance_and_page_in_either_query_shape():
    v = sources.tcom_page(TCOM_VARIABLES, 3, 5000)
    assert v["variables"] == {"zipCode": "10001", "distance": 5000, "pageNo": 3, "pageSize": 250, "interiorMedia": False}
    assert TCOM_VARIABLES["variables"]["distance"] == 20
    q = sources.tcom_page(TCOM_INLINE, 3, 5000)["query"]
    assert "distance: 5000" in q and "pageNo: 3" in q and "interiorMedia: false" in q






def test_tcom_vehicles_reads_a_batch_and_tolerates_an_empty_answer():
    assert sources.tcom_vehicles({"data": {"locateVehiclesByZip": {"vehicleSummary": [{"vin": "a"}]}}}) == [{"vin": "a"}]
    assert sources.tcom_vehicles({"data": {"locateVehiclesByZip": None}}) == []
    assert sources.tcom_vehicles({"data": {}}) == [] and sources.tcom_vehicles({}) == []


def feed_car(vin, photos=3, updated="2026-10-01T12:00:00.000Z", acquired="2026-10-01", price=45000, miles=3000):
    return {"vin": vin, "year": 2026, "grade": "Platinum", "mileage": miles, "dealerCd": "99999",
            "price": {"sellingPrice": price}, "owningDealerName": "Test Toyota", "acquiredDate": acquired,
            "eta": {"lastUpdatedAt": updated},
            "media": [{"href": f"p{i}.jpg", "type": "exterior", "visible": True} for i in range(photos)]}


def feed_get(vehicles):
    def get(url):
        if "/rest/dealers?" in url:
            return {}
        return {"vehicleSummary": vehicles, "pagination": {"totalPages": 1}}
    return get


WACO = "JTDAFAAF5S3011802"


def test_toyota_keeps_the_photo_count_and_the_feed_timestamp():
    [c] = sources.toyota(ZIP, CROWN, get=feed_get([feed_car(WACO, photos=4, updated="2026-04-07T19:37:25.575Z")]),
                         dealers={})
    assert c["photos"] == 4 and c["feed_updated"] == "2026-04-07"


def test_a_listing_with_no_media_at_all_reads_as_no_pictures():
    v = feed_car(WACO, photos=0)
    del v["media"]
    [c] = sources.toyota(ZIP, CROWN, get=feed_get([v]), dealers={})
    assert c["photos"] == 0


def test_hidden_photos_do_not_count_as_pictures():
    v = feed_car(WACO)
    v["media"] = [{"href": "a.jpg", "visible": False}, {"href": "b.jpg", "visible": True}]
    [c] = sources.toyota(ZIP, CROWN, get=feed_get([v]), dealers={})
    assert c["photos"] == 1


def test_the_store_keeps_the_photo_count_and_the_feed_date(con):
    l = sources.listing("toyota", WACO, 2026, "Platinum", 45995, 3416, 1, "D", "C", "TX", "u",
                        photos=0, feed_updated="2026-04-07T19:37:25.575Z")
    [c] = store.merged(con, store.record_run(con, ZIP, [l], []))
    assert c["photos"] == 0 and c["feed_updated"] == "2026-04-07"


def test_a_source_that_reports_no_photo_count_does_not_erase_one(con):
    a = sources.listing("carfax", WACO, 2026, "Platinum", 45000, 1, 1, "", "", "", "")
    b = sources.listing("toyota", WACO, 2026, "Platinum", 46000, 1, 1, "", "", "", "", photos=12)
    [c] = store.merged(con, store.record_run(con, ZIP, [a, b], []))
    assert c["photos"] == 12


def test_vin_observations_counts_scans_and_distinct_prices_and_mileages(con):
    for ts, price, miles in (("2026-01-01", 45995, 3416), ("2026-01-02", 45995, 3416), ("2026-01-03", 44995, 3500)):
        store.record_run(con, "z", [sources.listing("toyota", WACO, 2026, "Platinum", price, miles, 1,
                                                    "D", "C", "TX", "u")], [], ts=ts)
    assert store.vin_observations(con)[WACO] == {"scans": 3, "prices": 2, "mileages": 2}


def phantom_car(**kw):
    base = dict(photos=0, days=230, prices={"toyota": 45995})
    return car("V1", 45995, **{**base, **kw})


def test_a_car_with_no_pictures_after_months_on_the_lot_is_flagged_a_phantom():
    cars = [phantom_car()]
    analysis.phantom_signals(cars, {"V1": {"scans": 61, "prices": 1, "mileages": 1}})
    assert cars[0]["phantom"]


def test_a_new_arrival_without_pictures_yet_is_not_flagged_a_phantom():
    """Measured: of three zero-photo certified Crowns, two were 3 and 11 days old and real. Zero photos only
    means abandoned once enough time has passed for a dealer to have photographed the car."""
    cars = [phantom_car(days=3)]
    analysis.phantom_signals(cars, {"V1": {"scans": 1, "prices": 1, "mileages": 1}})
    assert not cars[0]["phantom"]


def test_a_long_listed_car_with_pictures_is_not_flagged_a_phantom():
    cars = [phantom_car(photos=31)]
    analysis.phantom_signals(cars, {"V1": {"scans": 61, "prices": 1, "mileages": 1}})
    assert not cars[0]["phantom"]


def test_a_source_that_reports_no_photo_count_is_never_flagged_a_phantom():
    """New cars from toyota.com and Carfax rows carry no photo count, and unknown must not read as zero."""
    cars = [phantom_car(photos=None)]
    analysis.phantom_signals(cars, {"V1": {"scans": 61, "prices": 1, "mileages": 1}})
    assert not cars[0]["phantom"]


def test_a_car_of_unknown_age_is_not_flagged_a_phantom():
    cars = [phantom_car(days=None)]
    analysis.phantom_signals(cars, {"V1": {"scans": 61, "prices": 1, "mileages": 1}})
    assert not cars[0]["phantom"]


def test_the_reasons_record_what_corroborates_a_phantom_listing():
    cars = [phantom_car()]
    analysis.phantom_signals(cars, {"V1": {"scans": 61, "prices": 1, "mileages": 1}})
    why = " | ".join(cars[0]["phantom_why"])
    assert "no pictures" in why and "230 days" in why and "61 scans" in why and "one source" in why


def test_corroborating_signals_alone_never_flag_a_car_a_phantom():
    """Frozen price, frozen mileage and a single source together describe 17 of 80 stored CPO Crowns, so they
    corroborate a verdict and must never produce one."""
    cars = [phantom_car(photos=31)]
    analysis.phantom_signals(cars, {"V1": {"scans": 61, "prices": 1, "mileages": 1}})
    assert not cars[0]["phantom"] and cars[0]["phantom_why"] == []


def phantom_run(con, ts="2026-11-01", photos=0, since="2026-03-16"):
    l = sources.listing("toyota", WACO, 2026, "Platinum", 45995, 3416, 1, "Toyota of Waco", "Waco", "TX", "u",
                        listed_since=since, photos=photos, feed_updated="2026-04-07")
    real = sources.listing("toyota", "JTDAFAAF5S3099999", 2026, "Platinum", 52000, 9000, 1, "Real Toyota",
                           "Austin", "TX", "u", listed_since="2026-10-20", photos=30, feed_updated="2026-10-21")
    return store.record_run(con, "z", [l, real], [], ts=ts)


def test_a_phantom_car_is_kept_out_of_the_ranking_and_listed_separately(con):
    payload = cli.build(con, phantom_run(con), per_mile=0.25)
    out = cli.text(payload)
    ranked, _, tail = out.partition("Probably sold")
    assert "Toyota of Waco" not in ranked and "Toyota of Waco" in tail
    assert "Real Toyota" in ranked


def test_a_phantom_car_is_never_announced_as_a_new_car(con):
    """The phantom would otherwise be the cheapest NEW car every first scan and notify about a sold car."""
    payload = cli.build(con, phantom_run(con), per_mile=0.25)
    assert "Toyota of Waco" not in (cli.digest(payload) or "")
    assert all(not c["phantom"] for c in cli.focus_cars(payload))


def test_the_days_before_a_car_counts_as_a_phantom_is_configurable(con):
    run = phantom_run(con)
    def flags(days):
        return [c["phantom"] for c in cli.build(con, run, per_mile=0.25, phantom_days=days)["cars"] if c["vin"] == WACO]
    assert flags(30) == [True] and flags(365) == [False]


def test_the_report_carries_the_phantom_flag_and_a_filter_for_it(con):
    payload = cli.build(con, phantom_run(con), per_mile=0.25)
    page = report.render(payload)
    assert '"phantom":true' in page and "no pictures after 230 days on the lot" in page
    assert 'id="f-phantom" type="checkbox" checked' in page          # the control, hiding them by default
    assert "!hidePh||!c.phantom" in page                             # the control actually filters the table
    assert '"probably sold"' in page                                 # the row is tagged when it is shown
    assert "!c.accident&&!c.phantom" in page                         # and left out of the headline figures


def test_dealer_url_skips_email_addresses_and_social_links():
    """Measured on the live dealer locator: the shortest URI is often an email or a Twitter page, and one
    dealer's was a salesperson's personal gmail address, which the report served as its inventory link."""
    def org(*urls):
        return {"primaryContact": [{"uricommunication": [{"uriid": {"value": u}} for u in urls]}]}
    assert sources.dealer_url(org("https://www.d.com", "https://twitter.com/d", "text@d.com",
                                  "https://www.facebook.com/d", "Textisbest@textme.com",
                                  "https://autoparts.d.com/")) == "https://www.d.com"
    assert sources.dealer_url(org("sales@d.com", "https://www.yelp.com/biz/d",
                                  "http://local.yahoo.com/info-1-d")) is None
    assert sources.dealer_url(org("https://www.d.com", "https://www.d.com/certified-inventory/")) \
        == "https://www.d.com/certified-inventory/"


def test_the_fixture_recorder_keeps_the_fields_the_phantom_check_needs():
    """The fixtures are trimmed to the fields the code reads, so a field the code starts reading has to be
    added here or the next re-record silently drops it."""
    import scripts.record_fixtures as rec
    assert "eta" in rec.TOYOTA_KEEP and "media" in rec.TOYOTA_KEEP


def test_the_newest_feed_date_wins_when_two_sources_carry_a_car(con):
    a = sources.listing("carfax", WACO, 2026, "Platinum", 45000, 1, 1, "", "", "", "", feed_updated="2026-04-07")
    b = sources.listing("toyota", WACO, 2026, "Platinum", 46000, 1, 1, "", "", "", "", feed_updated="2026-10-21")
    [c] = store.merged(con, store.record_run(con, ZIP, [a, b], []))
    assert c["feed_updated"] == "2026-10-21"


# --- the 2026 Lexus ES 350h and ES 350e (issue #19) ---

def es_certified(profile):
    return sources.toyota(ZIP, profile, get=fake_get, dealers={})


def test_the_2026_es_trim_comes_from_the_marketing_title_not_its_grade():
    cars = {l["vin"]: l for l in es_certified(ES350H) + es_certified(ES350E)}
    raw = {vin: v for vin, v in raw_lexus().items() if vin in cars}
    assert raw, "the recorded fixture carries no 2026 ES"
    lying = [vin for vin, v in raw.items() if sources.re.search(r"ES \d{3}", v.get("grade") or "")]
    assert lying, "the fixture no longer holds a car whose grade is the model name"
    for vin in lying:
        assert cars[vin]["trim"] and "ES" not in cars[vin]["trim"], vin
    disagree = [vin for vin, v in raw.items()
                if badge_trim(v["grade"]) != badge_trim(v["model"]["marketingTitle"])]
    assert len(disagree) >= 4, "the grade field used to be wrong on four of the recorded cars"
    for vin, v in raw.items():
        assert cars[vin]["trim"] == badge_trim(v["model"]["marketingTitle"])


def test_every_recorded_2026_es_gets_a_trim():
    cars = es_certified(ES350H) + es_certified(ES350E)
    assert cars and all(c["trim"] for c in cars)
    assert {c["trim"] for c in cars} == {"Premium", "Premium+", "Premium AWD", "Premium+ AWD", "Luxury"}


def test_all_wheel_drive_rides_in_the_trim_so_the_price_model_compares_like_with_like():
    assert badge_trim("ES 350h PREMIUM+ AWD") == "Premium+ AWD"
    assert badge_trim("ES 350h AWD PREMIUM+") == "Premium+ AWD"
    assert badge_trim("ES 350h PREMIUM+") == "Premium+"
    h = es_certified(ES350H)
    assert any(c["trim"].endswith(" AWD") for c in h) and any(not c["trim"].endswith(" AWD") for c in h)
    assert all(c["trim"].endswith(" AWD") == c["vin"].startswith("JTHBG") for c in h)


def test_one_trim_has_one_spelling_whichever_source_names_it():
    assert badge_trim("350h Premium Plus") == badge_trim("ES 350h PREMIUM+") == "Premium+"
    assert badge_trim("Premium") == "Premium"
    assert badge_trim("ES 350h F-Sport Handling AWD") == "F SPORT Handling AWD"
    assert badge_trim("ES 350h") is None and badge_trim(None) is None


def test_vin_position_five_routes_the_es_and_leaves_the_500e_out():
    assert ES350H.matches("JTHBECA12T2007574") and ES350H.matches("JTHBGCD11T2005532")
    assert ES350E.matches("JTHBCCA10T2002167")
    assert not ES350H.matches("JTHBCCA10T2002167") and not ES350E.matches("JTHBECA12T2007574")
    assert not ES350E.matches("JTHBDCD15T2001248"), "the 500e is a different car and was not asked for"
    assert not ES350H.matches("JTHBDCD15T2001248")
    e = es_certified(ES350E)
    assert e and all(c["vin"].startswith("JTHBC") and c["model"] == "es350e" for c in e)
    assert all("500e" not in raw_lexus()[c["vin"]]["model"]["marketingTitle"] for c in e)


def test_the_two_es_generations_never_land_in_each_others_profile():
    assert not ES300H.matches("JTHBECA12T2007574") and not ES350H.matches("58ADA1C10SU058148")
    h = es_certified(ES350H)
    assert h and all(c["year"] >= 2026 for c in h)
    cf350 = sources.carfax(ZIP, ES350H, get=fake_get)
    cf300 = sources.carfax(ZIP, ES300H, get=fake_get)
    assert cf350 and all(c["year"] >= 2026 and c["vin"][:5] in ("JTHBE", "JTHBG") for c in cf350)
    assert cf300 and not {c["vin"] for c in cf300} & {c["vin"] for c in cf350}


def test_a_profile_that_names_no_focus_trims_ranks_every_trim(con):
    cars = [dict(sources.listing("toyota", f"JTHBECA1{i}T200000{i}", 2026, None, 50000 + 100 * i, 10, 5,
                                 "D", "C", "NY", "", profile=ES350H), badge=b)
            for i, b in enumerate(("ES 350h PREMIUM", "ES 350h PREMIUM+ AWD", "ES 350h LUXURY"))]
    cars = [sources.listing("toyota", c["vin"], 2026, None, c["price"], 10, 5, "D", "C", "NY", "",
                            profile=ES350H, badge=c["badge"]) for c in cars]
    run = store.record_run(con, ZIP, cars, [])
    payload = cli.build(con, run, ES350H)
    assert payload["profile"]["focus"] == []
    assert len(cli.focus_cars(payload)) == 3
    assert {c["trim"] for c in cli.focus_cars(payload)} == {"Premium", "Premium+ AWD", "Luxury"}
    assert "every trim: 3 CPO, 0 new." in cli.text(payload)


def test_the_trend_chart_covers_every_trim_when_the_profile_names_none(con):
    cars = [sources.listing("toyota", v, 2026, None, price, 10, 5, "D", "C", "NY", "", profile=ES350H, badge=b)
            for v, price, b in (("JTHBECA10T2000001", 50000, "ES 350h PREMIUM"),
                                ("JTHBGCD10T2000002", 56000, "ES 350h LUXURY AWD"))]
    store.record_run(con, ZIP, cars, [])
    [point] = report.trend(con, ES350H)
    assert point["cpo"]["n"] == 2 and point["cpo"]["median"] == 53000
    assert report.trend(con, ES300H) == [], "a profile with focus trims still filters by them"


def test_the_es_page_offers_one_all_trims_option_and_no_focus_shortcut(con):
    cars = [sources.listing("toyota", "JTHBECA10T2000001", 2026, None, 50000, 10, 5, "D", "C", "NY", "",
                            profile=ES350H, badge="ES 350h PREMIUM")]
    page = report.render(cli.build(con, store.record_run(con, ZIP, cars, []), ES350H))
    assert '"focus":[]' in page
    assert 'if(FOCUS.length)opt("__focus",FL)' in page
    assert "inFocus=c=>!FOCUS.length||FOCUS.includes(c.trim)" in page
    assert 'FL=FOCUS.length?FOCUS.join(" / "):"Every trim"' in page


def test_a_lexus_page_never_claims_it_read_toyota_com(con):
    assert report.source_labels(CROWN) == ["Carfax", "Toyota Certified", "toyota.com"]
    assert report.source_labels(ES350H) == [
        "Carfax", "Lexus Certified (via Toyota's certified inventory)", "lexus.com"]
    cars = [sources.listing("lexus_new", "JTHBECA10T2000001", 2026, None, 50000, 0, 5, "D", "C", "NY", "",
                            condition="new", profile=ES350H, badge="ES 350h PREMIUM")]
    page = report.render(cli.build(con, store.record_run(con, ZIP, cars, []), ES350H))
    assert '"sources":["Carfax","Lexus Certified (via Toyota\'s certified inventory)","lexus.com"]' in page
    assert "toyota.com" not in page


def test_the_new_inventory_query_is_substituted_when_the_page_only_asks_for_a_count():
    count_only = {"query": "query getPagesVehicles($zipCode: String) { locateVehiclesByZip(zipCode: $zipCode, "
                           "pageSize: 1) { pagination { totalRecords } } }",
                  "variables": {"zipCode": "10001", "seriesCodes": "eshybrid", "distance": 20,
                                "themeFullName": "LEXUS"}}
    out = sources.tcom_page(count_only, 3, 5000, 250, series="es", brand="LEXUS")
    assert "vehicleSummary" in out["query"] and "marketingTitle" in out["query"]
    assert out["variables"] == {"zipCode": "10001", "seriesCodes": "es", "distance": 5000, "pageNo": 3,
                                "pageSize": 250, "themeFullName": "LEXUS", "brand": "LEXUS"}
    page_query = {"query": "query getVehicles { locateVehiclesByZip { vehicleSummary { vin } } }",
                  "variables": {"zipCode": "10001", "seriesCodes": "toyotacrown"}}
    kept = sources.tcom_page(page_query, 2, 5000, 250, series="es", brand="LEXUS")
    assert kept["query"] == page_query["query"], "a page that asks for cars keeps its own query"
    assert kept["variables"]["seriesCodes"] == "toyotacrown" and kept["variables"]["pageNo"] == 2


def test_each_brand_fetches_new_cars_from_its_own_site():
    seen = {}

    def fetch(zip_code, **kw):
        seen.update(zip_code=zip_code, **kw)
        return []
    for profile, host, series in ((CROWN, "www.toyota.com", "toyotacrown"),
                                  (ES350H, "www.lexus.com", "eshybrid"),
                                  (ES350E, "www.lexus.com", "es")):
        sources.new_inventory("x", ZIP, profile, get=fake_get, dealers={}, fetch=fetch)
        assert seen["series"] == series and seen["brand"] == profile.brand
        assert seen["url"].format(zip=ZIP, series=series) == \
            f"https://{host}/search-inventory/model/{series}/?zipcode={ZIP}"


def test_new_lexus_cars_are_stored_as_lexus_new_and_use_the_lexus_locator():
    asked = []

    def get(url):
        asked.append(url)
        return fake_get(url)
    out = sources.lexus_new(ZIP, ES350H, get=get, dealers={}, fetch=lambda z, **kw: copy.deepcopy(LEXUS_NEW))
    assert {l["source"] for l in out} == {"lexus_new"} and {l["model"] for l in out} == {"es350h"}
    assert {l["condition"] for l in out} == {"new"} and {l["trim"] for l in out} == {"Premium+", "Premium AWD"}
    assert all("brandId=2" in u for u in asked if "/rest/dealers?" in u), asked
    assert not any("brandId=1" in u for u in asked)


def test_no_source_reaches_the_browser_without_a_fixture_in_its_place(monkeypatch):
    fake_sources(monkeypatch)
    assert set(sources.SOURCES) == {"carfax", "carfax_new", "toyota", "toyota_new", "lexus_new"}
    with pytest.raises(AssertionError, match="launches Chrome"):
        sources.toyota_new(ZIP, CROWN, get=fake_get, dealers={})


def recorder_module():
    spec = importlib.util.spec_from_file_location(
        "record_fixtures", Path(__file__).parent.parent / "scripts" / "record_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_recorder_keeps_the_marketing_title_both_feeds_put_the_trim_in():
    rf = recorder_module()
    car = {"vin": "JTHBECA10T2000001", "year": 2026, "grade": "ES 350h", "price": {"sellingPrice": 55000},
           "model": {"marketingName": "ES 350h PREMIUM+", "marketingTitle": "ES 350h PREMIUM+", "modelCd": "9560"}}
    kept = rf.trim_toyota({"vehicleSummary": [dict(car)]})["vehicleSummary"][0]
    assert badge_trim(kept["model"]["marketingTitle"]) == "Premium+"
    assert "modelCd" not in kept["model"], "the recorder keeps what the code reads and no more"
    assert badge_trim(rf.trim_tcom(dict(car))["model"]["marketingTitle"]) == "Premium+"
    assert all(v["model"]["marketingTitle"] for vin, v in raw_lexus().items() if vin.startswith("JTHB"))


def test_all_four_profiles_write_their_own_page(tmp_path, monkeypatch, capsys):
    fake_sources(monkeypatch)
    page = tmp_path / "report.html"
    assert cli.main(["--db", str(tmp_path / "c.db"), "--html", str(page)]) == 0
    out = capsys.readouterr().out
    assert "== Lexus ES 350h ==" in out and "== Lexus ES 350e ==" in out and "WARNING" not in out
    for key in ("crown", "es300h", "es350h", "es350e"):
        assert f'"profile":{{"key":"{key}"' in (tmp_path / f"report-{key}.html").read_text()
    con = sqlite3.connect(tmp_path / "c.db")
    assert dict(con.execute("SELECT model, COUNT(DISTINCT vin) FROM listings GROUP BY model").fetchall()) == {
        "crown": 774, "es300h": 83, "es350h": 12, "es350e": 6}


def test_the_new_car_discount_reads_every_trim_when_the_profile_names_none():
    cars = [{"condition": "new", "trim": t, "msrp": 60000, "price": 60000 - 500 * i, "msrp_only": False}
            for i, t in enumerate(("Premium", "Premium+", "Luxury", "Premium AWD") * 3)]
    assert analysis.new_discount(cars, ()) > 0
    assert analysis.new_discount(cars, ("Platinum",)) == 0
    assert analysis.new_discount(cars, ("Premium",)) == 0, "three cars is too few to fit a discount"


# --- the gauntlet pass over #19: the seams nobody owned ---

def test_every_profile_names_sources_and_a_new_series_that_exist():
    for p in PROFILES.values():
        assert set(p.sources) <= set(sources.SOURCES), p.key
        maker_new = [s for s in p.sources if s.endswith("_new") and s != "carfax_new"]
        for name in maker_new:
            assert name == f"{p.brand.lower()}_new", (p.key, name)
            assert p.new_series, f"{p.key} fetches new cars with no series slug"
            assert p.brand in sources.NEW_SEARCH, p.key
    assert "HONDA" not in sources.NEW_SEARCH
    with pytest.raises(KeyError):
        sources.NEW_SEARCH["HONDA"]


def test_the_report_names_an_unknown_source_rather_than_guessing_one():
    odd = profiles.Profile(key="x", title="X", make="X", carfax_model="X", brand="HONDA", series="s",
                           dealer_brand=9, years=(2026, 2026), focus=(), sources=("mystery", "toyota"))
    assert report.source_labels(odd) == ["mystery", "toyota"]


def test_the_substituted_query_selects_every_field_the_parser_reads():
    src = inspect.getsource(sources.parse_tcom) + inspect.getsource(sources.tcom_addons)
    wanted = set(re.findall(r'\.get\("(\w+)"', src)) - {"grade"}
    assert len(wanted) > 10, wanted
    missing = [f for f in wanted if f not in sources.LISTING_QUERY]
    assert not missing, f"the query we substitute for the page's own does not ask for {missing}"


def test_no_profile_that_searches_new_cars_has_fallen_behind_the_calendar():
    """A new car is a current or next model year by definition, so a profile with a new-car source whose
    window ends in the past silently finds nothing. A certified-only profile may pin a closed generation:
    es300h means the 2025 car and there is no later one."""
    year = date.today().year
    for p in PROFILES.values():
        if any(s.endswith("_new") for s in p.sources):
            assert p.years[1] >= year, f"{p.key} searches {p.years}; dealers are selling {year} cars"


def test_the_two_dealer_locators_never_share_a_code():
    """The dealers table is keyed on (code, zip) with no brand, so the Toyota and Lexus locators would
    overwrite each other's rows if their code ranges ever met. Today they do not: 0-5 and 6."""
    def codes(api):
        return {r["dealerParty"]["partyID"]["value"]
                for u, d in api.items() if "/rest/dealers?" in u
                for loc in (d.get("showDealerLocatorDataArea") or {}).get("dealerLocator", [])
                for r in loc.get("dealerLocatorDetail", [])}
    toyota, lexus = codes(TOYOTA), codes(LEXUS)
    assert len(toyota) > 1000 and len(lexus) > 200
    assert not toyota & lexus, "the dealers table has no brand in its key"
    assert toyota & (lexus | {next(iter(toyota))}), "and this check does find a shared code"


def test_the_readme_lists_the_vehicles_and_the_defaults_the_code_has():
    md = (Path(__file__).parent.parent / "README.md").read_text()
    assert "Vehicles to scan: " + ", ".join(f"`{k}`" for k in PROFILES) in md
    assert f"| `--sources` | `{','.join(cli.DAILY_SOURCES)}` |" in md
    for key in PROFILES:
        assert f"| `{key}` |" in md, f"{key} is searched and the README's vehicle table does not list it"
