import json
import subprocess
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


GWS_PAGE = {"events": [
    {"id": "meet-1", "summary": "ACME 定例", "eventType": "DEFAULT",
     "start": {"dateTime": "2026-07-06T09:15:00+09:00"}, "end": {"dateTime": "2026-07-06T10:00:00+09:00"},
     "organizer": {"email": "alice@acme.example"},
     "attendees": [{"email": "me@home.example", "self": True, "responseStatus": "accepted"}],
     "conferenceData": {"videoEntryPoint": {"uri": "https://meet.google.com/aaa-bbbb-ccc"}}},
    {"id": "maybe", "summary": "Beta レビュー", "start": {"dateTime": "2026-07-06T05:00:00Z"},
     "end": {"dateTime": "2026-07-06T05:30:00Z"},
     "attendees": [{"email": "me@home.example", "self": True, "responseStatus": "tentative"}],
     "conferenceUrl": "https://meet.google.com/old-link"},
    {"id": "free", "summary": "任意参加", "availability": "AVAILABILITY_FREE",
     "start": {"dateTime": "2026-07-06T16:00:00+09:00"}, "end": {"dateTime": "2026-07-06T16:30:00+09:00"}},
    {"id": "cancelled", "summary": "中止", "status": "cancelled",
     "start": {"dateTime": "2026-07-06T11:00:00+09:00"}, "end": {"dateTime": "2026-07-06T11:30:00+09:00"}},
    {"id": "all-day", "summary": "休暇", "start": {"date": "2026-07-06"}, "end": {"date": "2026-07-07"}},
    {"id": "declined", "summary": "辞退", "start": {"dateTime": "2026-07-06T13:00:00+09:00"},
     "end": {"dateTime": "2026-07-06T13:30:00+09:00"},
     "attendees": [{"email": "me@home.example", "self": True, "responseStatus": "declined"}]},
]}


def _gws(monkeypatch, *results):
    """gwscli の呼び出しを記録し、results を順に返す（例外なら送出する）。"""
    from scriba.calendar import gws_source

    calls = []
    queue = list(results)

    def run(args, **kwargs):
        calls.append((args, kwargs))
        result = queue.pop(0)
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


def test_gws_follows_pages_on_the_given_calendar(tmp_path, monkeypatch):
    first = {"events": GWS_PAGE["events"][:1], "nextPageToken": "p2"}
    second = {"events": GWS_PAGE["events"][1:2]}
    calls = _gws(monkeypatch, (0, json.dumps(first), ""), (0, json.dumps(second), ""))
    events = calendar.load_events(_gws_cfg(tmp_path, "team@group.example"), datetime(2026, 7, 6, 9, 20))
    assert [e["id"] for e in events] == ["meet-1", "maybe"]
    assert all(a[:3] == ["gwscli", "calendar", "list_events"] for a, _ in calls)
    assert all(a[a.index("--calendarId") + 1] == "team@group.example" for a, _ in calls)
    assert "--pageToken" not in calls[0][0]
    assert calls[1][0][calls[1][0].index("--pageToken") + 1] == "p2"


@pytest.mark.parametrize(("result", "message"), [
    (FileNotFoundError("gwscli"), "gwscli が見つかりません"),
    ((1, "", "No logged in user found.\nError: failed to obtain token source: no valid cached token found.\nUsage:\n"),
     'auth login "calendar list_events"'),
    (subprocess.TimeoutExpired("gwscli", 15), "timed out"),
    ((0, "not json", ""), "予定を読めませんでした"),
    ((0, json.dumps({"events": {"id": "x"}}), ""), "イベント一覧の形ではない"),
    ((0, json.dumps({"events": [{"id": "x", "start": {"dateTime": "2026-07-06T09:00:00+09:00"}}]}), ""),
     "予定を読めませんでした"),
])
def test_gws_failure_warns_and_returns_empty(tmp_path, monkeypatch, capsys, result, message):
    _gws(monkeypatch, result)
    assert calendar.load_events(_gws_cfg(tmp_path), datetime(2026, 7, 6, 9, 20)) == []
    assert message in capsys.readouterr().err
