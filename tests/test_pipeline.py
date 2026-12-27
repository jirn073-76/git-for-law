"""Harvest pipeline and RIS client. No test sends a request or sleeps."""

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import requests

from git_for_law_austria import corpus, nor_xml, ris_client
from scripts import nor_batch_pipeline as pipeline

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "nor"
VIENNA = ZoneInfo("Europe/Vienna")
NIGHT = datetime(2026, 12, 16, 21, 30, tzinfo=VIENNA)
OFFICE_HOURS = datetime(2026, 12, 16, 10, 0, tzinfo=VIENNA)
GSN = "10000001"
NOTE = "BGBl. Nr. 1/1930"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(requests.Session, "send", refuse)


def fixture_xml(nor_id: str) -> str:
    return (FIXTURES / f"{nor_id}.xml").read_text(encoding="utf-8")


def text_xml(text: str) -> str:
    return (
        '<risdok xmlns="http://www.bka.gv.at"><nutzdaten><absatz ct="text">'
        f"{text}</absatz></nutzdaten></risdok>"
    )


def doc(nor_id, apa, start, end="9999-12-31", xml=None, note=NOTE, gsn=GSN) -> dict:
    return {
        "nor_id": nor_id, "apa": apa, "start": start, "end": end, "note": note, "gsn": gsn,
        "xml": xml or text_xml(f"Text von {nor_id}"),
    }


class FakeResponse:
    def __init__(self, text="", status_code=200):
        self.text = text
        self.status_code = status_code
        self.encoding = "ISO-8859-1"

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


class FakeClient:
    """Answers like RIS for a list of documents. `on_request(kind, key)` may raise."""

    def __init__(self, docs, page_size=100, on_request=None, guard=None):
        self.docs = docs
        self.page_size = page_size
        self.on_request = on_request or (lambda kind, key: None)
        self.guard = guard or (lambda: None)
        self.calls = []
        self.requests_made = 0

    def _record(self, kind, key):
        self.guard()
        self.requests_made += 1
        self.calls.append((kind, key))
        self.on_request(kind, key)

    def get(self, url):
        nor_id = url.rsplit("/", 1)[1].removesuffix(".xml")
        self._record("document", nor_id)
        return FakeResponse(next(d["xml"] for d in self.docs if d["nor_id"] == nor_id))

    def post_form(self, url, fields):
        date = fields.get("Fassung.FassungVom")
        page = fields["Seitennummer"]
        self._record("index" if date else "listing", date or (fields["Gesetzesnummer"], page))
        hits = [
            d for d in self.docs
            if d["gsn"] == fields["Gesetzesnummer"]
            and (date is None or d["start"] <= date <= d["end"])
        ]
        refs = [self._reference(d) for d in hits][(page - 1) * self.page_size:][:self.page_size]
        results = {"Hits": {"#text": str(len(hits)), "@pageSize": str(self.page_size)}}
        if refs:
            results["OgdDocumentReference"] = refs if len(refs) > 1 else refs[0]
        return FakeResponse(json.dumps({"OgdSearchResult": {"OgdDocumentResults": results}}))

    @staticmethod
    def _reference(d):
        return {"Data": {"Metadaten": {
            "Technisch": {"ID": d["nor_id"]},
            "Allgemein": {"Geaendert": d.get("geaendert", "")},
            "Bundesrecht": {"BrKons": {
                "ArtikelParagraphAnlage": d["apa"], "Inkrafttretensdatum": d["start"],
                "Ausserkrafttretensdatum": "" if d["end"] == "9999-12-31" else d["end"],
                "Kundmachungsorgan": d["note"],
            }},
        }}}


def fail_on(kind, key, error=requests.ConnectionError):
    def hook(k, value):
        if (k, value) == (kind, key):
            raise error("simulated")
    return hook


BVG = [
    doc("NOR40045733", "Art. 8a", "2004-01-01", xml=fixture_xml("NOR40045733")),
    doc("NOR10000001", "Art. 8", "1930-01-03", "2003-12-31"),
    doc("NOR10000002", "Art. 8", "2004-01-01", note=NOTE + " idF BGBl. I Nr. 100/2003"),
    doc("NOR10000003", "Art. 1", "1930-01-03"),
    doc("NOR10000004", "Art. 2", "9000-01-01"),
]
BVG_SUBJECTS = [
    f"B-VG [1930-01-03]: {NOTE}", f"B-VG [2004-01-01]: {NOTE}", f"B-VG [9000-01-01]: {NOTE}",
]


@pytest.fixture
def paths(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "gsn_to_abbrev.json").write_text(json.dumps({GSN: "B-VG"}))
    return make_paths(data)


def make_paths(data):
    return pipeline.Paths(
        laws_dir=data / "laws", cache_dir=data / "cache", gsn_map=data / "gsn_to_abbrev.json",
        checkpoint=data / "checkpoint.json", report=data / "report.json",
    )


def git(repo, *args):
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(repo.parent)}
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
        check=True, capture_output=True, text=True, env=env,
    ).stdout


def log(repo, fmt="%s"):
    return git(repo, "log", "--reverse", f"--format={fmt}").splitlines()


def tree(directory):
    return {
        str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()
    }


def run(paths, client, *argv, now=NIGHT):
    def factory(user_agent, guard):
        client.guard = guard
        return client

    clock = now if callable(now) else lambda: now
    return pipeline.main(list(argv), paths=paths, client_factory=factory, now=clock)


def report_of(paths):
    return json.loads(paths.report.read_text(encoding="utf-8"))


class TestListing:
    def test_every_page_is_read(self):
        docs = [doc(f"NOR{n}", f"§ {n}", f"19{n}-01-01") for n in range(10, 35)]
        client = FakeClient(docs, page_size=10)
        items = pipeline.fetch_ogd_metadata(GSN, client)
        assert [i["fassung_vom"] for i in items] == [d["start"] for d in docs]
        assert client.calls == [("listing", (GSN, n)) for n in (1, 2, 3)]

    def test_there_is_no_page_limit(self):
        docs = [doc(f"NOR{n}", "§ 1", "2000-01-01") for n in range(45)]
        assert len(pipeline.fetch_ogd_metadata(GSN, FakeClient(docs, page_size=1))) == 45

    def test_error_answer_is_not_an_empty_listing(self):
        client = FakeClient([])
        client.post_form = lambda url, fields: FakeResponse('{"OgdSearchResult": {"Error": "x"}}')
        with pytest.raises(nor_xml.RisDataError):
            pipeline.fetch_ogd_metadata(GSN, client)

    def test_missing_documents_are_noticed(self):
        class ShortClient(FakeClient):
            def post_form(self, url, fields):
                answer = super().post_form(url, fields)
                return FakeResponse(answer.text.replace('"#text": "3"', '"#text": "4"'))

        with pytest.raises(nor_xml.RisDataError, match="4 documents"):
            pipeline.fetch_ogd_metadata(GSN, ShortClient([doc(f"NOR{n}", "§ 1", "2000-01-01")
                                                          for n in range(3)]))


class TestBuildFassung:
    def test_uses_the_same_rules_as_the_pipeline(self, paths):
        built = nor_xml.build_fassung(
            GSN, "2004-01-01", nor_xml.NORCache(paths.cache_dir), FakeClient(BVG)
        )
        assert run(paths, FakeClient(BVG), "--announced") == 0
        repo = paths.laws_dir / "B-VG"
        commit = corpus.list_versions(repo)[1]
        assert commit.date == "2004-01-01"
        assert corpus.load_fassung(repo, commit.commit) == built
        assert list(built) == ["Art_8", "Art_1", "Art_8a"]

    def test_a_failed_document_is_not_skipped(self, paths):
        client = FakeClient(BVG, on_request=fail_on("document", "NOR40045733"))
        with pytest.raises(requests.ConnectionError):
            nor_xml.build_fassung(GSN, "2004-01-01", nor_xml.NORCache(paths.cache_dir), client)

    def test_an_error_page_is_neither_accepted_nor_cached(self, paths):
        cache = nor_xml.NORCache(paths.cache_dir)
        broken = FakeClient([doc("NOR1", "§ 1", "2000-01-01", xml="<html><p>Wartung</html>")])
        with pytest.raises(nor_xml.RisDataError):
            nor_xml.fetch_nor_xml("NOR1", cache, broken)
        good = FakeClient([doc("NOR1", "§ 1", "2000-01-01", xml=text_xml("Größe"))])
        assert "Größe" in nor_xml.fetch_nor_xml("NOR1", cache, good)
        nor_xml.fetch_nor_xml("NOR1", cache, good)
        assert good.requests_made == 1


class TestSuccessfulLaw:
    def test_one_commit_per_date_in_date_order(self, paths):
        assert run(paths, FakeClient(BVG), "--announced") == 0
        repo = paths.laws_dir / "B-VG"
        assert log(repo) == BVG_SUBJECTS
        noon = "12:00:00 +0000"
        assert log(repo, "%ai|%ci") == [
            f"1970-01-01 {noon}|1970-01-01 {noon}", f"2004-01-01 {noon}|2004-01-01 {noon}",
            f"1970-01-01 {noon}|1970-01-01 {noon}",
        ]
        assert log(repo, "%an <%ae>")[0] == "git-for-law <git-for-law@local>"
        raw = (repo / "fassung.json").read_text(encoding="utf-8")
        stored = json.loads(raw)
        assert raw == json.dumps(stored, ensure_ascii=False, indent=2) + "\n"
        assert {s["fassung_vom"] for s in stored.values()} == {"9000-01-01"}
        assert stored["Art_8a"]["nor_id"] == "NOR40045733"
        assert [p.name for p in paths.laws_dir.iterdir()] == ["B-VG"]

    def test_checkpoint_and_report(self, paths):
        header = doc("NOR40256984", "§\xa00", "1920-01-01", xml=fixture_xml("NOR40256984"))
        assert run(paths, FakeClient([*BVG, header]), "--announced", "--user-agent", "ua/1") == 0
        assert pipeline.load_checkpoint(paths.checkpoint) == {GSN}
        report = report_of(paths)
        assert set(report) == {"started_at", "finished_at", "user_agent", "laws"}
        assert report["user_agent"] == "ua/1" and report["finished_at"]
        law = report["laws"]["B-VG"]
        assert law.pop("harvested_at")
        assert law.pop("head") == corpus.head_commit(paths.laws_dir / "B-VG")
        assert law == {
            "gsn": GSN, "status": "ok", "ris_documents": 6,
            "dates_expected": ["1920-01-01", "1930-01-03", "2004-01-01", "9000-01-01"],
            "dates_built": ["1930-01-03", "2004-01-01", "9000-01-01"],
            "dates_without_text": ["1920-01-01"], "sections_newest": 4, "errors": [],
        }

    def test_rebuild_gives_the_same_commits(self, tmp_path, monkeypatch):
        heads = []
        for name in ("a", "b"):
            data = tmp_path / name
            data.mkdir()
            paths = make_paths(data)
            pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
            heads.append(log(paths.laws_dir / "B-VG", "%H"))
            config = tmp_path / "gitconfig"
            config.write_text("[user]\n\tname = other\n[commit]\n\tgpgsign = true\n")
            monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
            monkeypatch.setenv("GIT_AUTHOR_NAME", "other")
        assert heads[0] == heads[1] and len(heads[0]) == 3

    def test_rebuild_replaces_the_old_repository(self, paths):
        pipeline.process_law(GSN, "B-VG", FakeClient(BVG[1:2]), paths)
        assert len(log(paths.laws_dir / "B-VG")) == 1
        pipeline.process_law(GSN, "B-VG", FakeClient(BVG), make_paths_with_new_cache(paths))
        assert log(paths.laws_dir / "B-VG") == BVG_SUBJECTS
        assert [p.name for p in paths.laws_dir.iterdir()] == ["B-VG"]

    def test_duplicate_labels_are_kept(self, paths):
        docs = [
            doc("NOR3", "Art. 2", "2000-01-01"), doc("NOR1", "Art. 2", "2000-01-01"),
            doc("NOR2", "Art. 2", "2000-01-01", xml=text_xml("ein deutlich längerer Text")),
        ]
        assert pipeline.process_law(GSN, "UStG", FakeClient(docs), paths)["status"] == "ok"
        stored = json.loads((paths.laws_dir / "UStG" / "fassung.json").read_text("utf-8"))
        assert {k: v["nor_id"] for k, v in stored.items()} == {
            "Art_2": "NOR1", "Art_2_2": "NOR2", "Art_2_3": "NOR3",
        }

    def test_outer_repository_never_receives_commits(self, tmp_path, monkeypatch):
        outer = tmp_path / "outer"
        outer.mkdir()
        git(outer, "init", "-q")
        git(outer, "commit", "-q", "--allow-empty", "-m", "outer")
        monkeypatch.setenv("GIT_DIR", str(outer / ".git"))
        paths = make_paths(outer)
        assert pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)["status"] == "ok"
        monkeypatch.delenv("GIT_DIR")
        assert log(outer) == ["outer"]
        assert log(paths.laws_dir / "B-VG") == BVG_SUBJECTS

        damaged = paths.laws_dir / "damaged"
        damaged.mkdir()
        with pytest.raises(subprocess.CalledProcessError):
            pipeline._git(damaged, "commit", "--allow-empty", "-m", "stray")
        assert log(outer) == ["outer"]


def make_paths_with_new_cache(paths):
    return pipeline.Paths(
        laws_dir=paths.laws_dir, cache_dir=paths.cache_dir.with_name("cache2"),
        gsn_map=paths.gsn_map, checkpoint=paths.checkpoint, report=paths.report,
    )


FAILURES = [
    ("listing", (GSN, 1)), ("document", "NOR10000002"), ("document", "NOR40045733"),
]


class TestFailedLaw:
    @pytest.mark.parametrize("kind, key", FAILURES)
    def test_existing_repository_stays_and_law_is_not_done(self, paths, capsys, kind, key):
        pipeline.process_law(GSN, "B-VG", FakeClient(BVG[1:3]), paths)
        before = tree(paths.laws_dir)
        fresh = make_paths_with_new_cache(paths)
        client = FakeClient(BVG, on_request=fail_on(kind, key))
        assert run(fresh, client, "--announced") == 1
        assert "Failed (1): B-VG" in capsys.readouterr().err
        assert tree(paths.laws_dir) == before
        assert pipeline.load_checkpoint(paths.checkpoint) == set()
        law = report_of(paths)["laws"]["B-VG"]
        assert law["status"] == "failed" and "simulated" in law["errors"][0]
        assert law["dates_built"] == []

    @pytest.mark.parametrize("kind, key", FAILURES)
    def test_new_law_is_not_written(self, paths, kind, key):
        client = FakeClient(BVG, on_request=fail_on(kind, key))
        assert run(paths, client, "--announced") == 1
        assert not paths.laws_dir.exists() or list(paths.laws_dir.iterdir()) == []

    def test_the_other_laws_are_still_built_and_the_failed_one_is_retried(self, paths):
        paths.gsn_map.write_text(json.dumps({"20000002": "IFG", GSN: "B-VG"}))
        ifg = doc("NOR40260553", "§ 19", "2025-09-01", xml=fixture_xml("NOR40260553"),
                  gsn="20000002")
        client = FakeClient([*BVG, ifg], on_request=fail_on("document", "NOR10000003"))
        assert run(paths, client, "--announced") == 1
        assert pipeline.load_checkpoint(paths.checkpoint) == {"20000002"}
        client = FakeClient([*BVG, ifg])
        assert run(paths, client, "--announced") == 0
        assert ("listing", ("20000002", 1)) not in client.calls
        assert {a: e["status"] for a, e in report_of(paths)["laws"].items()} == {
            "B-VG": "ok", "IFG": "ok",
        }

    def test_law_without_any_provision_text_fails(self, paths):
        header = doc("NOR40256984", "§ 0", "2023-11-16", xml=fixture_xml("NOR40256984"))
        entry = pipeline.process_law(GSN, "X", FakeClient([header]), paths)
        assert entry["status"] == "failed"
        assert entry["dates_without_text"] == ["2023-11-16"]
        assert list(paths.laws_dir.iterdir()) == []

    @pytest.mark.parametrize("existing", [False, True])
    def test_interrupted_build_leaves_nothing_behind(self, paths, existing):
        if existing:
            pipeline.process_law(GSN, "B-VG", FakeClient(BVG[1:3]), paths)
        before = tree(paths.laws_dir)
        seen = []

        def interrupt(kind, key):
            if (kind, key) == ("document", "NOR10000002"):
                seen.extend(p.name for p in paths.laws_dir.iterdir())
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            run(make_paths_with_new_cache(paths), FakeClient(BVG, on_request=interrupt),
                "--announced")
        assert ".B-VG.building" in seen
        assert tree(paths.laws_dir) == before
        assert [p.name for p in paths.laws_dir.iterdir()] == (["B-VG"] if existing else [])
        assert not paths.checkpoint.exists()

    def test_failed_rename_restores_the_old_repository(self, paths, monkeypatch):
        pipeline.process_law(GSN, "B-VG", FakeClient(BVG[1:3]), paths)
        before = tree(paths.laws_dir)
        rename = Path.rename

        def broken(self, target):
            if self.name == ".B-VG.building":
                raise OSError("simulated")
            return rename(self, target)

        monkeypatch.setattr(Path, "rename", broken)
        entry = pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
        assert entry["status"] == "failed"
        assert tree(paths.laws_dir) == before

    def test_leftovers_of_a_killed_run_are_repaired(self, paths):
        pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
        before = tree(paths.laws_dir / "B-VG")
        (paths.laws_dir / "B-VG").rename(paths.laws_dir / ".B-VG.previous")
        (paths.laws_dir / ".B-VG.building").mkdir()
        client = FakeClient(BVG, on_request=fail_on("listing", (GSN, 1)))
        # A fresh cache forces the metadata listing to be fetched, so the build fails.
        pipeline.process_law(GSN, "B-VG", client, make_paths_with_new_cache(paths))
        assert tree(paths.laws_dir / "B-VG") == before
        pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
        assert [p.name for p in paths.laws_dir.iterdir()] == ["B-VG"]


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class FakeSession:
    """Each request takes `duration` seconds; `answers` are status codes or exceptions."""

    def __init__(self, clock, answers=(), duration=0.5):
        self.clock = clock
        self.answers = list(answers)
        self.duration = duration
        self.headers = {}
        self.spans = []
        self.sent = []

    def request(self, method, url, **kwargs):
        start = self.clock.now
        self.clock.now += self.duration
        self.spans.append((start, self.clock.now))
        self.sent.append((method, url, kwargs))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse("ok", answer)

    def pauses(self):
        return [b[0] - a[1] for a, b in zip(self.spans, self.spans[1:])]


def make_client(answers=(), **kwargs):
    clock = FakeClock()
    session = FakeSession(clock, answers)
    client = ris_client.RisClient(
        "ua/1", clock=clock.time, sleep=clock.sleep, session=session, **kwargs
    )
    return client, session, clock


class TestRisClient:
    def test_pause_between_end_and_next_start(self):
        client, session, _ = make_client()
        client.get("https://ris.example/a")
        client.post_form("https://ris.example/b", {"x": "§ 1"})
        client.get("https://ris.example/c")
        assert session.pauses() == [2.0, 2.0]
        assert client.requests_made == 3
        assert session.headers["User-Agent"] == "ua/1"
        assert [m for m, _, _ in session.sent] == ["GET", "POST", "GET"]
        assert session.sent[1][2]["data"] == {"x": "§ 1"}

    def test_no_extra_pause_when_enough_time_has_passed(self):
        client, _, clock = make_client()
        client.get("https://ris.example/a")
        clock.now += 60
        client.get("https://ris.example/b")
        assert clock.slept == []

    def test_two_clients_in_one_process_share_the_pause(self):
        first, session, clock = make_client()
        second = ris_client.RisClient("ua/2", clock=clock.time, sleep=clock.sleep, session=session)
        first.get("https://ris.example/a")
        second.get("https://ris.example/b")
        assert session.pauses() == [2.0]

    def test_requests_never_overlap(self):
        client, session, _ = make_client()
        locked = []
        send = session.request

        def request(*args, **kwargs):
            locked.append(ris_client._REQUEST_LOCK.locked())
            return send(*args, **kwargs)

        session.request = request
        client.get("https://ris.example/a")
        assert locked == [True]
        assert not ris_client._REQUEST_LOCK.locked()

    @pytest.mark.parametrize("interval", [0, 0.2, 1.99])
    def test_shorter_interval_is_rejected(self, interval):
        with pytest.raises(ValueError):
            ris_client.RisClient("ua/1", min_interval=interval)

    @pytest.mark.parametrize("problem", [
        503, 429, requests.ConnectionError("x"), requests.Timeout("x"),
    ])
    def test_retries_then_succeeds(self, problem):
        client, session, _ = make_client([problem, 200])
        assert client.get("https://ris.example/a").status_code == 200
        assert client.requests_made == 2
        assert session.pauses()[0] >= 2.0

    @pytest.mark.parametrize("problem, error", [
        (503, requests.HTTPError), (requests.ConnectionError("x"), requests.ConnectionError),
    ])
    def test_gives_up_after_four_attempts(self, problem, error):
        client, session, _ = make_client([problem] * 5)
        with pytest.raises(error):
            client.get("https://ris.example/a")
        assert client.requests_made == 4
        pauses = session.pauses()
        assert min(pauses) >= 2.0 and pauses == sorted(set(pauses))

    def test_client_error_is_not_retried(self):
        client, _, _ = make_client([404])
        with pytest.raises(requests.HTTPError):
            client.get("https://ris.example/a")
        assert client.requests_made == 1

    def test_guard_stops_a_request_before_it_is_sent(self):
        def guard():
            raise pipeline.OutsidePermittedHours

        client, session, _ = make_client(guard=guard)
        with pytest.raises(pipeline.OutsidePermittedHours):
            client.get("https://ris.example/a")
        assert session.sent == [] and client.requests_made == 0


class TestAllowedNow:
    @pytest.mark.parametrize("moment, expected", [
        (datetime(2026, 12, 16, 21, 30), True),    # Wednesday
        (datetime(2026, 12, 16, 20, 0), True),
        (datetime(2026, 12, 17, 4, 59), True),     # Thursday
        (datetime(2026, 12, 17, 5, 0), False),
        (datetime(2026, 12, 19, 12, 0), True),     # Saturday
        (datetime(2026, 12, 25, 10, 0), True),     # Friday, public holiday
        (datetime(2026, 12, 16, 10, 0), False),
        (datetime(2026, 12, 16, 19, 59), False),
        (datetime(2026, 4, 6, 10, 0), False),      # Easter Monday is not modelled
    ])
    def test_vienna_time(self, moment, expected):
        assert ris_client.allowed_now(moment.replace(tzinfo=VIENNA)) is expected
        assert ris_client.allowed_now(moment) is expected

    def test_utc_is_converted(self):
        assert ris_client.allowed_now(datetime(2026, 7, 15, 18, 30, tzinfo=timezone.utc))
        assert not ris_client.allowed_now(datetime(2026, 12, 16, 18, 30, tzinfo=timezone.utc))


class TestCommandLine:
    def test_refuses_during_office_hours(self, paths, capsys):
        client = FakeClient(BVG)
        assert run(paths, client, "--announced", now=OFFICE_HOURS) == 2
        assert "20:00 to 05:00" in capsys.readouterr().err
        assert run(paths, client, "--only", "B-VG", now=OFFICE_HOURS) == 2
        assert client.calls == [] and not paths.laws_dir.exists()

    def test_office_hours_can_be_allowed(self, paths):
        argv = ["--announced", "--allow-office-hours"]
        assert run(paths, FakeClient(BVG), *argv, now=OFFICE_HOURS) == 0

    @pytest.mark.parametrize("now", [NIGHT, OFFICE_HOURS])
    def test_batch_needs_the_announcement(self, paths, capsys, now):
        client = FakeClient(BVG)
        assert run(paths, client, now=now) == 2
        err = capsys.readouterr().err
        assert "ris.it@bka.gv.at" in err and "--announced" in err
        assert client.calls == []

    def test_refused_reset_keeps_the_checkpoint(self, paths):
        pipeline.save_checkpoint({GSN}, paths.checkpoint)
        assert run(paths, FakeClient(BVG), "--announced", "--reset", now=OFFICE_HOURS) == 2
        assert pipeline.load_checkpoint(paths.checkpoint) == {GSN}

    def test_single_law_needs_no_announcement(self, paths):
        assert run(paths, FakeClient(BVG), "--only", "B-VG") == 0
        assert log(paths.laws_dir / "B-VG") == BVG_SUBJECTS
        assert report_of(paths)["laws"]["B-VG"]["status"] == "ok"

    def test_run_stops_when_the_permitted_hours_end(self, paths, capsys):
        client = FakeClient(BVG)

        def clock():
            return NIGHT if client.requests_made < 4 else OFFICE_HOURS

        assert run(paths, client, "--announced", now=clock) == 3
        assert client.requests_made == 4
        assert "1 laws pending" in capsys.readouterr().err
        assert list(paths.laws_dir.iterdir()) == []
        assert not paths.checkpoint.exists()

    def test_first_gesetzesnummer_in_sorted_order(self, paths, capsys):
        paths.gsn_map.write_text(json.dumps({"30000000": "B-VG", GSN: "B-VG", "9": "X"}))
        assert run(paths, FakeClient(BVG), "--only", "B-VG") == 0
        assert report_of(paths)["laws"]["B-VG"]["gsn"] == GSN
        assert "ignoring 30000000" in capsys.readouterr().out

    def test_unknown_abbreviation(self, paths):
        assert run(paths, FakeClient(BVG), "--only", "ABC") == 1

    def test_default_user_agent_and_help(self, capsys):
        assert pipeline._parse_args([]).user_agent == (
            "git-for-law/0.2 (+https://github.com/jirn073-76/git-for-law; d.ramadani@ieee.org)"
        )
        with pytest.raises(SystemExit):
            pipeline.main(["--help"])
        text = " ".join(capsys.readouterr().out.split())
        assert "confirm that this mass download was announced" in text
        assert "--workers" not in text


class TestReviewFindings:
    def test_large_law_needs_the_announcement_even_with_only(self, paths, monkeypatch, capsys):
        monkeypatch.setattr(pipeline, "UNANNOUNCED_DOCUMENT_LIMIT", 1)
        assert run(paths, FakeClient(BVG), "--only", "B-VG") == 1
        law = report_of(paths)["laws"]["B-VG"]
        assert law["status"] == "failed" and "--announced" in law["errors"][0]
        assert not (paths.laws_dir / "B-VG").exists()
        assert run(paths, FakeClient(BVG), "--only", "B-VG", "--announced") == 0
        assert (paths.laws_dir / "B-VG" / ".git").is_dir()

    def test_target_that_is_a_file_fails_cleanly_and_stays(self, paths):
        paths.laws_dir.mkdir(parents=True)
        (paths.laws_dir / "B-VG").write_text("not a repository")
        entry = pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
        assert entry["status"] == "failed" and "not a directory" in entry["errors"][0]
        assert (paths.laws_dir / "B-VG").read_text() == "not a repository"
        assert sorted(p.name for p in paths.laws_dir.iterdir()) == ["B-VG"]

    def test_listings_cached_by_older_code_are_not_reused(self, paths):
        paths.cache_dir.mkdir(parents=True)
        dates = sorted({d["start"] for d in BVG})
        for date in dates:
            (paths.cache_dir / f"{GSN}_{date}.json").write_text("[]")      # a partial listing of the old format
        entry = pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
        assert entry["status"] == "ok" and entry["dates_built"] == dates


class TestRunSafety:
    def test_stops_after_consecutive_failures_instead_of_hammering(self, paths, monkeypatch):
        paths.gsn_map.write_text(json.dumps({"1": "A", "2": "B", "3": "C", "4": "D"}))
        calls = []

        def always_fail(gsn, abbrev, client, paths, unannounced_limit=None):
            calls.append(abbrev)
            return {"status": "failed", "request_error": True, "errors": ["HTTP 403 blocked"], "gsn": gsn}

        monkeypatch.setattr(pipeline, "process_law", always_fail)
        rc = pipeline.main(["--announced", "--allow-office-hours", "--max-consecutive-failures", "2"], paths=paths)
        assert rc == 4
        assert calls == ["A", "B"]

    def test_cli_path_overrides(self, paths, tmp_path, monkeypatch):
        other = tmp_path / "elsewhere"
        seen = {}

        def ok(gsn, abbrev, client, paths, unannounced_limit=None):
            seen["laws_dir"] = paths.laws_dir
            return {"status": "ok", "errors": [], "gsn": gsn, "dates_built": []}

        monkeypatch.setattr(pipeline, "process_law", ok)
        rc = pipeline.main(["--announced", "--allow-office-hours", "--laws-dir", str(other)], paths=paths)
        assert rc == 0 and seen["laws_dir"] == other


class TestInForceComputation:
    @pytest.mark.parametrize("date,expected", [
        ("1930-01-03", {"NOR10000001", "NOR10000003"}),
        ("2004-01-01", {"NOR40045733", "NOR10000002", "NOR10000003"}),
        ("2003-12-31", {"NOR10000001", "NOR10000003"}),
        ("9000-01-01", {"NOR40045733", "NOR10000002", "NOR10000003", "NOR10000004"}),
    ])
    def test_matches_the_ris_per_date_listing(self, date, expected):
        items = pipeline.fetch_ogd_metadata(GSN, FakeClient(BVG))
        assert {r["nor_id"] for r in pipeline.in_force_on(items, date)} == expected

    def test_no_per_date_listing_is_requested(self, paths):
        client = FakeClient(BVG)
        assert pipeline.process_law(GSN, "B-VG", client, paths)["status"] == "ok"
        assert {kind for kind, _ in client.calls} == {"listing", "document"}


class TestStaleCacheRefresh:
    def test_document_corrected_after_caching_is_fetched_again(self, paths):
        paths.cache_dir.mkdir(parents=True)
        nor = "NOR40045733"
        cached = paths.cache_dir / f"{nor}.xml"
        cached.write_text(fixture_xml(nor))
        old = datetime(2026, 5, 24, tzinfo=timezone.utc).timestamp()
        os.utime(cached, (old, old))
        docs = [dict(d) for d in BVG]
        for d in docs:
            d["geaendert"] = "2026-12-01"
        client = FakeClient(docs)
        entry = pipeline.process_law(GSN, "B-VG", client, paths)
        assert entry["status"] == "ok"
        assert ("document", nor) in client.calls

    def test_current_cached_document_is_not_refetched(self, paths):
        paths.cache_dir.mkdir(parents=True)
        nor = "NOR40045733"
        cached = paths.cache_dir / f"{nor}.xml"
        cached.write_text(fixture_xml(nor))
        client = FakeClient(BVG)
        entry = pipeline.process_law(GSN, "B-VG", client, paths)
        assert entry["status"] == "ok"
        assert ("document", nor) not in client.calls

    def test_metadata_listing_is_cached_for_the_day(self, paths):
        client = FakeClient(BVG)
        pipeline.fetch_ogd_metadata(GSN, client, nor_xml.NORCache(paths.cache_dir))
        calls = len(client.calls)
        pipeline.fetch_ogd_metadata(GSN, client, nor_xml.NORCache(paths.cache_dir))
        assert len(client.calls) == calls


class TestUndatedDocuments:
    def test_undated_documents_are_in_force_until_their_end_date(self):
        docs = [*BVG, doc("NOR10000009", "§ 32", "", "2013-08-06")]
        items = pipeline.fetch_ogd_metadata(GSN, FakeClient(docs))
        assert "NOR10000009" in {r["nor_id"] for r in pipeline.in_force_on(items, "2010-01-01")}
        assert "NOR10000009" not in {r["nor_id"] for r in pipeline.in_force_on(items, "2013-08-07")}

    def test_law_with_an_undated_document_keeps_its_section(self, paths):
        docs = [*BVG, doc("NOR10000009", "§ 32", "", "2013-08-06")]
        entry = pipeline.process_law(GSN, "B-VG", FakeClient(docs), paths)
        assert entry["status"] == "ok"
        repo = paths.laws_dir / "B-VG"
        commit = next(v for v in corpus.list_versions(repo) if v.date == "2004-01-01")
        assert "§_32" in corpus.load_fassung(repo, commit.commit)

    def test_no_text_failures_do_not_trip_the_circuit_breaker(self, paths, monkeypatch):
        paths.gsn_map.write_text(json.dumps({str(i): f"L{i}" for i in range(12)}))
        monkeypatch.setattr(pipeline, "process_law", lambda *a, **k: {"status": "failed", "errors": ["no version contains provision text"], "gsn": a[0]})
        rc = pipeline.main(["--announced", "--allow-office-hours", "--max-consecutive-failures", "3"], paths=paths)
        assert rc == 1  # all twelve attempted, no request-level failure

    def test_request_failures_trip_the_circuit_breaker(self, paths, monkeypatch):
        paths.gsn_map.write_text(json.dumps({str(i): f"L{i}" for i in range(12)}))
        monkeypatch.setattr(pipeline, "process_law", lambda *a, **k: {"status": "failed", "request_error": True, "errors": ["ConnectionError"], "gsn": a[0]})
        rc = pipeline.main(["--announced", "--allow-office-hours", "--max-consecutive-failures", "3"], paths=paths)
        assert rc == 4

    def test_same_day_correction_is_refetched_once(self, paths):
        paths.cache_dir.mkdir(parents=True)
        nor = "NOR40045733"
        cached = paths.cache_dir / f"{nor}.xml"
        cached.write_text(fixture_xml(nor))
        today = datetime.now(timezone.utc).date().isoformat()
        docs = [dict(d, geaendert=today if d["nor_id"] == nor else "") for d in BVG]
        client = FakeClient(docs)
        assert pipeline.process_law(GSN, "B-VG", client, paths)["status"] == "ok"
        assert ("document", nor) in client.calls
        # Same-day corrections cannot be ordered against the download, so the document is
        # fetched again on a rerun; once the file is newer than the correction day it is not.
        assert pipeline.process_law(GSN, "B-VG", client, paths)["status"] == "ok"
        assert client.calls.count(("document", nor)) == 2
        import time as _time
        future = _time.time() + 3 * 86400
        os.utime(paths.cache_dir / f"{nor}.xml", (future, future))
        calls = len(client.calls)
        assert pipeline.process_law(GSN, "B-VG", client, paths)["status"] == "ok"
        assert len(client.calls) == calls

    def test_head_is_recorded_at_build_time(self, paths):
        entry = pipeline.process_law(GSN, "B-VG", FakeClient(BVG), paths)
        assert entry["head"] == corpus.head_commit(paths.laws_dir / "B-VG")


class TestAgreedRate:
    def test_faster_rate_needs_the_explicit_opt_in(self):
        with pytest.raises(ValueError):
            ris_client.RisClient("ua/1", min_interval=0.75)
        assert ris_client.RisClient("ua/1", min_interval=0.75, rate_agreed=True).min_interval == 0.75
        with pytest.raises(ValueError):
            ris_client.RisClient("ua/1", min_interval=0.2, rate_agreed=True)

    def test_agreed_rate_spaces_requests_but_keeps_the_long_backoff(self):
        clock = FakeClock()
        client = ris_client.RisClient(
            "ua/1", min_interval=0.75, rate_agreed=True, clock=clock.time, sleep=clock.sleep,
            session=FakeSession(clock, [200, 200, 429, 200]),
        )
        client.get("https://example.org/a")
        client.get("https://example.org/b")
        assert clock.slept == [0.75]
        client.get("https://example.org/c")
        assert max(clock.slept) >= 4.0

    def test_cli_passes_the_agreed_interval(self, paths):
        seen = {}


        def factory(user_agent, guard, **kwargs):
            seen.update(kwargs)
            return FakeClient(BVG, guard=guard)

        argv = ["--announced", "--agreed-interval", "0.75"]
        assert pipeline.main(argv, paths=paths, client_factory=factory, now=lambda: NIGHT) == 0
        assert seen == {"min_interval": 0.75, "rate_agreed": True}
