import io
import re
import signal
from contextlib import redirect_stdout

import pytest

from scriba.meeting import watch
from scriba.meeting.watch import Detector


def _run(detector, steps):
    """(秒, マイク使用, 録音中セッション) の列を流し、出た指示を (秒, 指示) で返す。"""
    actions = []
    for t, mic, session in steps:
        action = detector.step(t, mic, session)
        if action:
            actions.append((t, action))
    return actions


def test_starts_after_mic_in_use_and_stops_after_release():
    d = Detector(start_sec=4, stop_sec=10)
    steps = [(0, True, None), (2, True, None), (4, True, None), (6, True, "s1"),
             (100, False, "s1"), (105, False, "s1"), (110, False, "s1")]
    assert _run(d, steps) == [(4, "start"), (110, "stop")]


def test_short_mic_blip_is_ignored():
    """マイクの短い使用・短い中断（ミュート等）では開始も停止もしない。"""
    d = Detector(start_sec=4, stop_sec=10)
    assert _run(d, [(0, True, None), (2, False, None), (8, False, None)]) == []
    d = Detector(start_sec=4, stop_sec=10)
    steps = [(0, True, None), (4, True, None), (6, True, "s1"), (20, False, "s1"), (25, True, "s1"), (40, True, "s1")]
    assert _run(d, steps) == [(4, "start")]


def test_manual_stop_during_meeting_is_not_restarted():
    d = Detector(start_sec=4, stop_sec=10)
    steps = [(0, True, None), (4, True, None), (6, True, "s1"), (30, True, None), (60, True, None),
             (100, False, None), (110, False, None)]
    assert _run(d, steps) == [(4, "start")]


def test_back_to_back_meetings_get_separate_sessions():
    """前の会議の stop が state を解放する前に次の会議が始まっても、新しく開始する。"""
    d = Detector(start_sec=4, stop_sec=10)
    steps = [(0, True, None), (4, True, None), (6, True, "s1"),
             (100, False, "s1"), (110, False, "s1"),       # 会議1の終了 → stop
             (112, True, "s1"), (116, True, "s1"),         # stop 中に会議2が始まる
             (118, True, "s2"), (300, False, "s2"), (310, False, "s2")]
    assert _run(d, steps) == [(4, "start"), (110, "stop"), (116, "start"), (310, "stop")]


def test_manual_session_in_meeting_is_stopped_at_end():
    """会議中に手で始めた録音も、会議の終わりに止める。"""
    d = Detector(start_sec=4, stop_sec=10)
    steps = [(0, True, "m1"), (4, True, "m1"), (100, False, "m1"), (110, False, "m1")]
    assert _run(d, steps) == [(110, "stop")]


def test_recording_outside_meeting_is_left_alone():
    d = Detector(start_sec=4, stop_sec=10)
    assert _run(d, [(0, False, "m1"), (100, False, "m1")]) == []


def _run_watch(cfg, monkeypatch, then):
    """watch の常駐を 1 周だけ回し、待つところで then を呼ぶ。ログに出た行を返す。"""
    handlers = {}
    monkeypatch.setattr(watch.signal, "signal", lambda sig, handler: handlers.__setitem__(sig, handler))
    monkeypatch.setattr(watch.detect, "mic_in_use", lambda apps: False)
    monkeypatch.setattr(watch.recorder, "load_state", lambda cfg: None)
    monkeypatch.setattr(watch.time, "sleep", lambda sec: then(handlers))
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(BaseException) as ended:
        watch.run(cfg)
    return out.getvalue(), ended.value


def test_watch_logs_when_it_is_terminated(cfg, monkeypatch):
    log, ended = _run_watch(cfg, monkeypatch, lambda handlers: handlers[signal.SIGTERM](signal.SIGTERM, None))

    assert isinstance(ended, SystemExit) and ended.code == 0
    assert re.search(r"^watch 終了: \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", log, re.M)


def test_watch_logs_when_it_fails(cfg, monkeypatch):
    def fail(handlers):
        raise OSError("boom")

    log, ended = _run_watch(cfg, monkeypatch, fail)

    assert isinstance(ended, OSError)  # 例外はそのまま上げ、トレースバックをログに残す
    assert re.search(r"^watch 終了: ", log, re.M)
