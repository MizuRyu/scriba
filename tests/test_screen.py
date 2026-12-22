import json
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scriba import config, export, screen
from scriba.recording import recorder


def test_swift_screen(tmp_path):
    binary = tmp_path / "check"
    subprocess.run([
        "swiftc", "-O", "-parse-as-library", "-swift-version", "6", "-target", "arm64-apple-macos14.2",
        "-D", "SCREEN_TEST", str(Path(screen.__file__).with_name("scriba_screen.swift")),
        str(Path(__file__).with_name("ScreenTests.swift")), "-o", str(binary),
    ], check=True, timeout=120)
    subprocess.run([str(binary), str(tmp_path)], check=True, timeout=120)
    with subprocess.Popen(["sleep", "10"]) as record:
        try:
            with subprocess.Popen(
                [str(binary), "monitor", str(record.pid)], stdout=subprocess.PIPE, text=True,
            ) as watcher:
                assert watcher.stdout.readline() == "ready\n"
                record.kill()
                record.wait()
                assert watcher.wait(timeout=3) == 0
        finally:
            record.kill()


def test_settings_and_compile_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = config.load()
    assert (cfg.capture_screen, cfg.screen_interval, cfg.screen_max_frames) == (False, 3, 200)
    (tmp_path / "config.toml").write_text("capture_screen=true\nscreen_interval=4\nscreen_max_frames=20\n")
    cfg = config.load()
    assert (cfg.capture_screen, cfg.screen_interval, cfg.screen_max_frames) == (True, 4, 20)
    calls = []

    def compile_swift(cmd, **kwargs):
        calls.append(cmd)
        out = Path(cmd[-1])
        out.touch(mode=0o700)

    monkeypatch.setattr(subprocess, "run", compile_swift)
    binary = screen.prepare_binary(tmp_path)
    assert binary.parent == tmp_path / "bin" and binary.name.startswith("scriba-screen-")
    assert screen.prepare_binary(tmp_path) == binary
    assert len(calls) == 1 and "arm64-apple-macos14.2" in calls[0]


@pytest.fixture
def recording(cfg, monkeypatch):
    cfg.capture_screen = True
    cfg.min_keep_sec = 0
    cfg.transcribe_on_stop = False
    monkeypatch.setattr(recorder.audio, "validate_and_switch", lambda _: "output")
    monkeypatch.setattr(recorder.shutil, "which", lambda name: name)
    monkeypatch.setattr(recorder.time, "sleep", lambda _: None)
    monkeypatch.setattr(recorder, "notify", lambda *args: None)
    monkeypatch.setattr(recorder, "_announce_calendar_match", lambda *args: None)
    monkeypatch.setattr(screen, "prepare_binary", lambda _: Path("scriba-screen-stub"))
    calls = []

    def launch(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(pid=100 + len(calls), poll=lambda: None)

    monkeypatch.setattr(subprocess, "Popen", launch)
    return calls


@pytest.mark.parametrize("action", ["stop", "discard", "short"])
def test_recording_controls_one_watcher(cfg, recording, monkeypatch, action):
    sid = recorder.start(cfg, "record-only")
    session = cfg.session_dir(sid)
    state = json.loads(cfg.state_file.read_text())
    assert len(recording) == 2 and state["screen_pid"] == 102
    cmd = recording[1]
    assert cmd[:4] == ["scriba-screen-stub", "watch", "--dir", str(session / "screens")]
    assert cmd[cmd.index("--record-pid") + 1] == str(state["record_pid"])
    assert cmd[-4:] == ["--interval", "3", "--max-frames", "200"]
    (session / "chunks/system_000.wav").touch()
    order = []
    monkeypatch.setattr(recorder, "_alive", lambda pid: pid == 101)
    monkeypatch.setattr(screen, "_busy", lambda _: True)
    monkeypatch.setattr(os, "kill", lambda pid, sig: order.append((pid, sig)))
    monkeypatch.setattr(recorder, "_terminate", lambda pid, sig=None: order.append((pid, sig)) if pid else None)
    monkeypatch.setattr(recorder.audio, "restore_output", lambda _: order.append("restore"))
    monkeypatch.setattr(screen, "wait_stopped", lambda _: order.append("wait") or session.exists())
    monkeypatch.setattr(screen, "finalize_session", lambda *_: order.append("ocr") or True)
    if action == "discard":
        recorder.discard(cfg)
    elif action == "short":
        cfg.min_keep_sec = 60
        with pytest.raises(recorder.RecorderError, match="未満"):
            recorder.stop(cfg)
    else:
        recorder.stop(cfg)
    assert order[:4] == [(102, signal.SIGTERM), (101, signal.SIGINT), "restore", "wait"]
    assert order[4:] == (["ocr"] if action == "stop" else [])
    assert session.exists() == (action == "stop")
    assert not cfg.state_file.exists()


def test_missing_compiler_keeps_recording_stoppable(cfg, recording, monkeypatch, capsys):
    def missing(_):
        raise FileNotFoundError("swiftc")

    monkeypatch.setattr(screen, "prepare_binary", missing)
    recorder.start(cfg, "record-only")
    state = json.loads(cfg.state_file.read_text())
    assert state["record_pid"] == 101 and "screen_pid" not in state and len(recording) == 1
    assert "swiftc" in capsys.readouterr().err


def test_listen_never_launches_watcher(cfg, recording):
    recorder.start(cfg.for_listen(), "record-only")
    assert len(recording) == 1 and "screen_pid" not in json.loads(cfg.state_file.read_text())


def test_watcher_exit_releases_lock(cfg, monkeypatch):
    # stdout/stderr の継承と終了時のロック解放を、画面権限の不要な子で検証する。
    session = cfg.session_dir("demo")
    session.mkdir(parents=True)
    monkeypatch.setattr(screen, "prepare_binary", lambda _: Path("stub"))
    popen = subprocess.Popen
    child = None

    def spawn(cmd, **kwargs):
        nonlocal child
        child = popen(["sleep", "30"], **kwargs)
        return child

    monkeypatch.setattr(subprocess, "Popen", spawn)
    record = SimpleNamespace(pid=os.getpid(), poll=lambda: None)
    pid = screen.start_process(cfg, session, record, "2026-12-01T09:00:00")
    try:
        assert screen._busy(session)
        screen.request_stop(session, pid)
        assert child.wait(timeout=2) == -signal.SIGTERM
        assert screen.wait_stopped(session)
        monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("再利用された PID へ送信"))
        screen.request_stop(session, pid)
    finally:
        if child and child.poll() is None:
            child.kill()
            child.wait()


def test_ocr_failure_is_retryable(cfg, monkeypatch):
    cfg.export_dir = str(cfg.base_dir / "out")
    session = cfg.session_dir("demo")
    directory = session / "screens"
    directory.mkdir(parents=True)
    (directory / "slide-00001.jpg").write_bytes(b"image")
    (session / "transcripts").mkdir()
    (session / "transcripts/combined.txt").write_bytes(b"text")
    meta = session / "meta.json"
    meta.write_text(json.dumps({"started_at": "2026-12-01T09:00:00", "stopped_at": "2026-12-01T09:10:00"}))
    monkeypatch.setattr(screen, "prepare_binary", lambda _: Path("stub"))
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert cmd == ["stub", "ocr", "--dir", str(directory), "--duration", "600.0"]
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, cmd)
        (directory / "ocr.json").write_text(json.dumps({
            "session_id": "demo", "schema_version": 1, "frames": [{"file": "slide-00001.jpg", "adopted": True}],
        }))

    monkeypatch.setattr(subprocess, "run", run)
    assert export.export_session(cfg, "demo", "acme")["skipped"]
    assert "exported_at" not in json.loads(meta.read_text())
    assert export.export_session(cfg, "demo", "acme")["project"] == "acme"
    assert screen.finalize_session(cfg, "demo") and len(calls) == 2


def test_stop_during_compile_does_not_overwrite_next_recording(cfg, recording, monkeypatch):
    def compile_during_stop(_):
        assert json.loads(cfg.state_file.read_text())["record_pid"] == 101
        cfg.state_file.unlink()
        cfg.state_file.write_text(json.dumps({"session_id": "next", "record_pid": 202}))
        return Path("stub")

    monkeypatch.setattr(screen, "prepare_binary", compile_during_stop)
    recorder.start(cfg, "record-only")
    assert json.loads(cfg.state_file.read_text()) == {"session_id": "next", "record_pid": 202}
