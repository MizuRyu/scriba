import os
import re
import subprocess
import sys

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


# scriba watch run を、録音の開始・停止とマイクの検知を差し替えて動かす。argv[1] で終わり方を選ぶ
_WATCH = """
import os, signal, sys
from scriba import cli
from scriba.meeting import watch

watch.recorder.load_state = lambda cfg: None
watch.detect.mic_in_use = lambda apps: False
end = sys.argv[1]
if end == "fail":
    def fail(apps):
        raise OSError("模擬の失敗")
    watch.detect.mic_in_use = fail
elif end == "term":
    watch.time.sleep = lambda sec: os.kill(os.getpid(), signal.SIGTERM)
elif end == "term_at_start":
    detector = watch.Detector
    def term_at_start():
        os.kill(os.getpid(), signal.SIGTERM)
        return detector()
    watch.Detector = term_at_start
sys.argv = ["scriba", "watch", "run"]
cli.main()
"""


def _watch_log(tmp_path, end: str) -> tuple[int, str]:
    """常駐と同じく stdout と stderr を 1 つのログに向けて動かし、終了コードとログを返す。"""
    log = tmp_path / "watch.log"
    with log.open("w") as out:
        env = {**os.environ, "SCRIBA_HOME": str(tmp_path)}
        code = subprocess.run([sys.executable, "-c", _WATCH, end], stdout=out, stderr=out, env=env, timeout=60).returncode
    return code, log.read_text(encoding="utf-8")


_ENDED = re.compile(r"^watch 終了: \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", re.M)


def test_watch_logs_when_it_is_terminated(tmp_path):
    code, log = _watch_log(tmp_path, "term")

    assert code == 0
    assert _ENDED.search(log) and "Traceback" not in log


def test_watch_logs_when_it_is_terminated_while_starting(tmp_path):
    code, log = _watch_log(tmp_path, "term_at_start")

    assert code == 0
    assert _ENDED.search(log)


def test_watch_logs_when_it_fails_and_keeps_the_traceback(tmp_path):
    code, log = _watch_log(tmp_path, "fail")

    assert code == 1
    ended = _ENDED.search(log)
    assert ended and log.index("Traceback") > ended.start()
    assert "OSError: 模擬の失敗" in log


def test_enable_sends_errors_to_the_same_log(cfg, monkeypatch):
    launched = {}

    class _Proc:
        pid = 4242

    def popen(cmd, **kwargs):
        launched.update(kwargs)
        return _Proc()

    monkeypatch.setattr(watch, "running_pid", lambda cfg: None)
    monkeypatch.setattr(watch.subprocess, "Popen", popen)
    monkeypatch.setattr(watch, "notify", lambda *args: None)

    watch.enable(cfg)

    assert launched["stdin"] is subprocess.DEVNULL  # 親 PTY 切断後の EBADF を防ぐ
    assert launched["stdout"].name == str(cfg.logs_dir / "watch.log")
    assert launched["stderr"] is launched["stdout"]  # トレースバックも watch.log に残す


def test_watch_child_commands_detach_stdin(cfg, monkeypatch):
    """親の標準入力が失われても start / stop の子プロセスが EBADF で落ちない。"""
    seen = {}

    class _Completed:
        returncode = 0
        stdout = ""
        stderr = ""

    class _Proc:
        pid = 4243

    def fake_run(cmd, **kwargs):
        seen["start"] = kwargs
        return _Completed()

    def fake_popen(cmd, **kwargs):
        seen["stop"] = kwargs
        return _Proc()

    (cfg.sessions_dir / "s1").mkdir(parents=True)
    monkeypatch.setattr(watch.recorder, "load_state", lambda cfg: None)
    monkeypatch.setattr(watch.subprocess, "run", fake_run)
    monkeypatch.setattr(watch.subprocess, "Popen", fake_popen)

    watch._start(cfg)
    watch._stop(cfg, "s1")

    assert seen["start"]["stdin"] is subprocess.DEVNULL
    assert seen["stop"]["stdin"] is subprocess.DEVNULL
