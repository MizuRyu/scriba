import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone

import pytest

from scriba import calendar, enrich
from scriba.config import Config

ICS = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:weekly-1
SUMMARY:ACME 定例
DTSTART;TZID=Asia/Tokyo:20260629T091500
DTEND;TZID=Asia/Tokyo:20260629T100000
RRULE:FREQ=WEEKLY
ORGANIZER:mailto:alice@acme.example
END:VEVENT
BEGIN:VEVENT
UID:once-utc
SUMMARY:Beta レビュー
DTSTART:20260706T050000Z
DURATION:PT30M
STATUS:TENTATIVE
END:VEVENT
BEGIN:VEVENT
UID:cancelled
SUMMARY:中止
DTSTART;TZID=Asia/Tokyo:20260706T110000
DTEND;TZID=Asia/Tokyo:20260706T113000
STATUS:CANCELLED
END:VEVENT
BEGIN:VEVENT
UID:all-day
SUMMARY:休暇
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
END:VEVENT
BEGIN:VEVENT
UID:other-day
SUMMARY:別の日
DTSTART;TZID=Asia/Tokyo:20260707T091500
DTEND;TZID=Asia/Tokyo:20260707T100000
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture(autouse=True)
def tokyo(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.delenv("TZ")
    time.tzset()


def test_ics_expands_recurrence_and_drops_non_meetings(tmp_path):
    (tmp_path / "cal.ics").write_text(ICS, encoding="utf-8")
    cfg = Config(base_dir=tmp_path, calendar_source="ics", calendar_path=str(tmp_path / "cal.ics"))
    events = calendar.load_events(cfg, datetime(2026, 7, 6, 9, 20))
    assert events == [
        {"id": "weekly-1", "subject": "ACME 定例", "start": "2026-07-06T00:15:00", "end": "2026-07-06T01:00:00",
         "organizer": "alice@acme.example", "showAs": "busy"},
        {"id": "once-utc", "subject": "Beta レビュー", "start": "2026-07-06T05:00:00", "end": "2026-07-06T05:30:00",
         "organizer": "", "showAs": "tentative"},
    ]


def test_ics_event_matches_like_json(tmp_path):
    (tmp_path / "cal.ics").write_text(ICS, encoding="utf-8")
    cfg = Config(base_dir=tmp_path, calendar_source="ics", calendar_path=str(tmp_path / "cal.ics"),
                 enrich_organizations={"acme.example": "ACME"}, enrich_projects=[{"alias": "acme", "keywords": ["ACME"]}])
    start = datetime(2026, 7, 6, 9, 16)
    result = enrich.match_event(calendar.load_events(cfg, start), start)
    meta = enrich.build_enrich_meta(result["event"], cfg)
    assert meta == {"title": "ACME 定例", "date": "2026-07-06", "start": "09:15", "end": "10:00",
                    "organization": "ACME", "project": "acme"}


def test_ics_unreadable_returns_empty(tmp_path, capsys):
    cfg = Config(base_dir=tmp_path, calendar_source="ics", calendar_path=str(tmp_path / "missing.ics"))
    assert calendar.load_events(cfg, datetime(2026, 7, 6)) == []
    assert "カレンダーを読めませんでした" in capsys.readouterr().err


def test_calendar_path_alone_means_json(tmp_path):
    events = [{"id": "1", "subject": "x", "start": "2026-07-06T00:15:00.0000000", "end": "2026-07-06T01:00:00"}]
    (tmp_path / "today.json").write_text(json.dumps({"events": events}), encoding="utf-8")
    cfg = Config(base_dir=tmp_path, calendar_path=str(tmp_path / "today.json"))
    assert calendar.load_events(cfg, datetime(2026, 7, 6)) == events


def test_no_source_means_no_events(tmp_path):
    assert calendar.load_events(Config(base_dir=tmp_path), datetime(2026, 7, 6)) == []


def test_unknown_source_warns(tmp_path, capsys):
    cfg = Config(base_dir=tmp_path, calendar_source="caldav", calendar_path="x")
    assert calendar.load_events(cfg, datetime(2026, 7, 6)) == []
    assert "caldav" in capsys.readouterr().err


def test_json_missing_file(tmp_path):
    cfg = Config(base_dir=tmp_path, calendar_source="json", calendar_path=str(tmp_path / "none.json"))
    assert calendar.load_events(cfg, datetime(2026, 7, 6)) == []


def _json_cfg(tmp_path, start):
    events = [{"id": "1", "subject": "x", "start": start, "end": start}]
    (tmp_path / "today.json").write_text(json.dumps({"events": events}), encoding="utf-8")
    return Config(base_dir=tmp_path, calendar_source="json", calendar_path=str(tmp_path / "today.json"))


def test_json_morning_event_is_not_stale(tmp_path, capsys):
    # 東京の朝 8 時は UTC では前日の 23 時
    morning = datetime.now().astimezone().replace(hour=8, minute=0, second=0, microsecond=0)
    start = morning.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".0000000"
    calendar.load_events(_json_cfg(tmp_path, start), morning)
    assert "古い可能性" not in capsys.readouterr().err


def test_json_past_event_warns_stale(tmp_path, capsys):
    calendar.load_events(_json_cfg(tmp_path, "2020-01-01T00:15:00.0000000"), datetime(2026, 7, 6))
    assert "古い可能性" in capsys.readouterr().err


# 開始の遅い順に並べ、アダプタが開始順に並べ直すことを確かめる
GWS_PAGE = {"timeZone": "Asia/Tokyo", "events": [
    {"id": "free", "summary": "任意参加", "availability": "AVAILABILITY_FREE",
     "start": {"dateTime": "2026-07-06T16:00:00+09:00"}, "end": {"dateTime": "2026-07-06T16:30:00+09:00"}},
    {"id": "maybe", "summary": "Beta レビュー", "start": {"dateTime": "2026-07-06T05:00:00Z"},
     "end": {"dateTime": "2026-07-06T05:30:00Z"},
     "attendees": [{"email": "me@home.example", "self": True, "responseStatus": "tentative"}],
     "conferenceUrl": "https://meet.google.com/old-link"},
    {"id": "meet-1", "summary": "ACME 定例", "eventType": "DEFAULT",
     "start": {"dateTime": "2026-07-06T09:15:00+09:00"}, "end": {"dateTime": "2026-07-06T10:00:00+09:00"},
     "organizer": {"email": "alice@acme.example"},
     "attendees": [{"email": "me@home.example", "self": True, "responseStatus": "accepted"}],
     "conferenceData": {"videoEntryPoint": {"uri": "https://meet.google.com/aaa-bbbb-ccc"}}},
    {"id": "cancelled", "summary": "中止", "status": "cancelled",
     "start": {"dateTime": "2026-07-06T11:00:00+09:00"}, "end": {"dateTime": "2026-07-06T11:30:00+09:00"}},
    {"id": "all-day", "summary": "休暇", "start": {"date": "2026-07-06"}, "end": {"date": "2026-07-07"}},
    {"id": "declined", "summary": "辞退", "start": {"dateTime": "2026-07-06T13:00:00+09:00"},
     "end": {"dateTime": "2026-07-06T13:30:00+09:00"},
     "attendees": [{"email": "me@home.example", "self": True, "responseStatus": "declined"}]},
]}


def _gws(monkeypatch, *results):
    """gwscli の呼び出しを記録し、results を順に返す（関数なら呼び出しの kwargs で決め、例外なら送出する）。"""
    from scriba.calendar import gws_source

    calls = []
    queue = list(results)

    def run(args, **kwargs):
        calls.append((args, kwargs))
        result = queue.pop(0)
        if callable(result):
            result = result(kwargs)
        if isinstance(result, Exception):
            raise result
        code, out, err = result
        return subprocess.CompletedProcess(args, code, out, err)

    monkeypatch.setattr(gws_source.subprocess, "run", run)
    return calls


def _gws_cfg(tmp_path, calendar_id=""):
    return Config(base_dir=tmp_path, calendar_source="gws", calendar_path=calendar_id,
                  enrich_organizations={"acme.example": "ACME"}, enrich_projects=[{"alias": "acme", "keywords": ["ACME"]}])


def test_gws_converts_meetings_and_drops_the_rest(tmp_path, monkeypatch):
    calls = _gws(monkeypatch, (0, json.dumps(GWS_PAGE), ""))
    events = calendar.load_events(_gws_cfg(tmp_path), datetime(2026, 7, 6, 9, 20))
    assert events == [
        {"id": "meet-1", "subject": "ACME 定例", "start": "2026-07-06T00:15:00", "end": "2026-07-06T01:00:00",
         "organizer": "alice@acme.example", "showAs": "busy", "joinUrl": "https://meet.google.com/aaa-bbbb-ccc"},
        {"id": "maybe", "subject": "Beta レビュー", "start": "2026-07-06T05:00:00", "end": "2026-07-06T05:30:00",
         "organizer": "", "showAs": "tentative", "joinUrl": "https://meet.google.com/old-link"},
        {"id": "free", "subject": "任意参加", "start": "2026-07-06T07:00:00", "end": "2026-07-06T07:30:00",
         "organizer": "", "showAs": "free", "joinUrl": ""},
    ]
    args, kwargs = calls[0]
    assert args[:3] == ["gwscli", "calendar", "list_events"]
    assert args[args.index("--startTime") + 1] == "2026-07-06T00:00:00+09:00"
    assert args[args.index("--endTime") + 1] == "2026-07-07T00:00:00+09:00"
    assert "--calendarId" not in args
    assert kwargs["stdin"] is subprocess.DEVNULL


def test_gws_event_matches_like_ics(tmp_path, monkeypatch):
    _gws(monkeypatch, (0, json.dumps(GWS_PAGE), ""))
    cfg = _gws_cfg(tmp_path)
    start = datetime(2026, 7, 6, 9, 16)
    result = enrich.match_event(calendar.load_events(cfg, start), start)
    assert enrich.build_enrich_meta(result["event"], cfg) == {
        "title": "ACME 定例", "date": "2026-07-06", "start": "09:15", "end": "10:00",
        "organization": "ACME", "project": "acme"}


def _page(events, token=None):
    return (0, json.dumps({"timeZone": "Asia/Tokyo", "events": events, **({"nextPageToken": token} if token else {})}), "")


def test_gws_follows_pages_on_the_given_calendar(tmp_path, monkeypatch):
    meet, maybe = GWS_PAGE["events"][2], GWS_PAGE["events"][1]
    calls = _gws(monkeypatch, _page([maybe], "p2"), _page([], "p3"), _page([], "p4"), _page([meet]))
    events = calendar.load_events(_gws_cfg(tmp_path, "team@group.example"), datetime(2026, 7, 6, 9, 20))
    assert [e["id"] for e in events] == ["meet-1", "maybe"]
    assert all(a[:3] == ["gwscli", "calendar", "list_events"] for a, _ in calls)
    assert all(a[a.index("--calendarId") + 1] == "team@group.example" for a, _ in calls)
    assert [a[a.index("--pageToken") + 1] if "--pageToken" in a else None for a, _ in calls] == [None, "p2", "p3", "p4"]


@pytest.mark.parametrize(("tz", "day", "start", "end"), [
    ("America/New_York", datetime(2026, 11, 1, 9), "2026-11-01T00:00:00-04:00", "2026-11-02T00:00:00-05:00"),
    ("America/New_York", datetime(2026, 3, 8, 9), "2026-03-08T00:00:00-05:00", "2026-03-09T00:00:00-04:00"),
])
def test_gws_reads_the_local_day_across_dst(tmp_path, monkeypatch, tz, day, start, end):
    monkeypatch.setenv("TZ", tz)
    time.tzset()
    calls = _gws(monkeypatch, _page([]))
    calendar.load_events(_gws_cfg(tmp_path), day)
    args = calls[0][0]
    assert (args[args.index("--startTime") + 1], args[args.index("--endTime") + 1]) == (start, end)


def test_gws_drops_only_broken_events(tmp_path, monkeypatch, capsys):
    meet = GWS_PAGE["events"][2]
    broken = [
        {**meet, "id": "overflow", "start": {"dateTime": "0001-01-01T00:00:00+09:00"}},
        {**meet, "id": "not-a-time", "start": {"dateTime": "あした"}},
        {**meet, "id": "number-time", "start": {"dateTime": 20260706}},
        {**meet, "id": 42},
        {**meet, "id": "no-end", "end": {}},
        "not an event",
    ]
    _gws(monkeypatch, _page([*broken, {**meet, "summary": 123, "organizer": {"email": None},
                                       "conferenceData": {"videoEntryPoint": {"uri": ["x"]}}}]))
    events = calendar.load_events(_gws_cfg(tmp_path), datetime(2026, 7, 6, 9, 20))
    assert events == [{"id": "meet-1", "subject": "", "start": "2026-07-06T00:15:00", "end": "2026-07-06T01:00:00",
                       "organizer": "", "showAs": "busy", "joinUrl": ""}]
    assert capsys.readouterr().err.count("予定を 1 件読み飛ばしました") == len(broken)


def _timeout_only_when_limited(kwargs):
    if "timeout" in kwargs:
        return subprocess.TimeoutExpired("gwscli", kwargs["timeout"])
    return _page(GWS_PAGE["events"])


@pytest.mark.parametrize(("results", "message"), [
    ([FileNotFoundError("gwscli")], "gwscli が見つかりません"),
    ([(1, "", "No logged in user found.\nError: failed to obtain token source: no valid cached token found.\nUsage:\n")],
     'auth login "calendar list_events"'),
    ([_timeout_only_when_limited], "timed out"),
    ([(0, "not json", "")], "予定を読めませんでした"),
    ([(0, json.dumps({"events": {"id": "x"}}), "")], "イベント一覧の形ではない"),
    ([(0, json.dumps({"error": "invalid response"}), "")], "イベント一覧の形ではない"),
    ([(0, json.dumps([]), "")], "イベント一覧の形ではない"),
    ([_page([], f"p{i}") for i in range(5)], "取りきれません"),
    ([_page([GWS_PAGE["events"][2]], "same"), _page([GWS_PAGE["events"][2]], "same")], "同じページ"),
    *[([(0, json.dumps({"timeZone": "Asia/Tokyo", "events": [GWS_PAGE["events"][2]], "nextPageToken": token}), "")],
       "イベント一覧の形ではない") for token in (None, 0, False, [], {})],
    *[([(0, json.dumps({"error": "invalid response", "timeZone": tz}), "")], "イベント一覧の形ではない")
      for tz in (None, "", 0, ["Asia/Tokyo"])],
])
def test_gws_failure_warns_and_returns_empty(tmp_path, monkeypatch, capsys, results, message):
    _gws(monkeypatch, *results)
    assert calendar.load_events(_gws_cfg(tmp_path), datetime(2026, 7, 6, 9, 20)) == []
    assert message in capsys.readouterr().err


def test_events_from_any_source_can_be_written_as_utf8(tmp_path, monkeypatch):
    # JSON の "\ud800" は対にならないサロゲートとして読み込まれ、UTF-8 では書き出せない
    (tmp_path / "today.json").write_text(
        '{"events": [{"id": "1", "subject": "A\\ud800B", "start": "2026-07-06T00:15:00", "end": "2026-07-06T01:00:00",'
        ' "organizer": "x\\udfff@acme.example", "showAs": "busy"}]}', encoding="utf-8")
    json_cfg = Config(base_dir=tmp_path, calendar_source="json", calendar_path=str(tmp_path / "today.json"))
    _gws(monkeypatch, (0, '{"timeZone": "Asia/Tokyo", "events": [{"id": "g\\ud800", "summary": "\\udc00",'
                          ' "start": {"dateTime": "2026-07-06T09:15:00+09:00"},'
                          ' "end": {"dateTime": "2026-07-06T10:00:00+09:00"}}]}', ""))
    for cfg in (json_cfg, _gws_cfg(tmp_path)):
        events = calendar.load_events(cfg, datetime(2026, 7, 6, 9, 20))
        assert len(events) == 1
        json.dumps(events, ensure_ascii=False).encode("utf-8")
    assert calendar.load_events(json_cfg, datetime(2026, 7, 6, 9, 20))[0]["subject"] == "A?B"


def test_meta_is_kept_when_the_matched_event_cannot_be_written(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path)
    meta_file = cfg.session_dir("s1") / "meta.json"
    meta_file.parent.mkdir(parents=True)
    meta_file.write_text('{"session_id": "s1"}', encoding="utf-8")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    event = {"id": "1", "subject": "\ud800", "start": now, "end": now, "organizer": "", "showAs": "busy"}
    monkeypatch.setattr(calendar, "load_events", lambda cfg, around: [event])
    with pytest.raises(UnicodeEncodeError):
        enrich.try_match_on_start(cfg, "s1")
    assert json.loads(meta_file.read_text(encoding="utf-8")) == {"session_id": "s1"}
    assert [p.name for p in meta_file.parent.iterdir()] == ["meta.json"]


def _meta_file(tmp_path):
    meta_file = tmp_path / "meta.json"
    meta_file.write_text('{"session_id": "s1"}', encoding="utf-8")
    return meta_file


class _BrokenWriter:
    def __init__(self, f):
        self.f = f

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()

    def write(self, data):
        raise OSError("disk full")


def test_write_meta_keeps_the_original_when_writing_fails(tmp_path, monkeypatch):
    meta_file = _meta_file(tmp_path)
    real_fdopen = os.fdopen
    monkeypatch.setattr(os, "fdopen", lambda fd, mode: _BrokenWriter(real_fdopen(fd, mode)))
    with pytest.raises(OSError, match="disk full"):
        enrich.write_meta(meta_file, {"session_id": "s1", "title": "新しい"})
    assert json.loads(meta_file.read_text(encoding="utf-8")) == {"session_id": "s1"}
    assert [p.name for p in tmp_path.iterdir()] == ["meta.json"]


def test_write_meta_keeps_the_original_when_replacing_fails(tmp_path, monkeypatch):
    meta_file = _meta_file(tmp_path)

    def fail(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        enrich.write_meta(meta_file, {"session_id": "s1", "title": "新しい"})
    assert json.loads(meta_file.read_text(encoding="utf-8")) == {"session_id": "s1"}
    assert [p.name for p in tmp_path.iterdir()] == ["meta.json"]


def test_concurrent_write_meta_always_publishes_complete_json(tmp_path, monkeypatch):
    meta_file = _meta_file(tmp_path)
    real_replace = os.replace
    # 2 つの書き込みが一時ファイルを書き終え、置き換えの直前で出会ってから進む
    barrier = threading.Barrier(2, timeout=5)

    def replace_together(src, dst):
        barrier.wait()
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace_together)
    metas = [{"session_id": "s1", "title": "A" * 1000}, {"session_id": "s1", "title": "B" * 1000}]
    errors = []

    def write(meta):
        try:
            enrich.write_meta(meta_file, meta)
        except Exception as e:  # スレッドの例外を本体で検査する
            errors.append(e)

    threads = [threading.Thread(target=write, args=(m,)) for m in metas]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert json.loads(meta_file.read_text(encoding="utf-8")) in metas
    assert [p.name for p in tmp_path.iterdir()] == ["meta.json"]


def test_gws_empty_day_without_events_key_is_not_an_error(tmp_path, monkeypatch, capsys):
    # 予定の無い日は events を省いた応答になりうる。カレンダーの timeZone があれば正常な空の一覧とみなす
    _gws(monkeypatch, (0, json.dumps({"timeZone": "Asia/Tokyo"}), ""))
    assert calendar.load_events(_gws_cfg(tmp_path), datetime(2026, 7, 6, 9, 20)) == []
    assert capsys.readouterr().err == ""
