import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from scriba import calendar, cli, config, export, screen
from scriba.recording import recorder
from scriba.transcription import transcriber
from scriba.viewer import render


SID = "20261201-090000"
START = datetime(2026, 12, 1, 9)
PAYLOAD = {"source": "demo", "source_id": "meeting-1", "segments": [{"start": 1, "text": "議題です"}]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    monkeypatch.setattr(export, "notify", lambda *_: None)
    return config.load()


@pytest.fixture
def session(home):
    directory = home.session_dir(SID)
    (directory / "transcripts").mkdir(parents=True)
    (directory / "meta.json").write_text(json.dumps({
        "session_id": SID, "mode": "external", "tracks": [],
        "started_at": START.isoformat(), "stopped_at": (START + timedelta(minutes=30)).isoformat(),
    }))
    return directory


def run_cli(monkeypatch, *args, payload=None):
    monkeypatch.setattr(sys, "argv", ["scriba", *args])
    if payload is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload, ensure_ascii=False)))
    cli.main()


@pytest.mark.parametrize("min_keep", [0, 60])
def test_external_start_stop_without_audio(home, monkeypatch, min_keep):
    (home.base_dir / "config.toml").write_text(
        f'mode = "external"\ncapture_screen = true\ncapture_mic = true\nmin_keep_sec = {min_keep}\n'
    )
    assert config.load().mode == "external"
    calls = []

    def forbidden(*args):
        pytest.fail(f"音声処理を呼び出しました: {args}")

    monkeypatch.setattr(recorder.shutil, "which", forbidden)
    monkeypatch.setattr(recorder.audio, "validate_and_switch", forbidden)
    monkeypatch.setattr(recorder.time, "sleep", forbidden)
    monkeypatch.setattr(transcriber, "transcribe_session", forbidden)
    monkeypatch.setattr(recorder, "notify", lambda *_: None)
    monkeypatch.setattr(recorder, "_alive", lambda pid: pid == 123)
    monkeypatch.setattr(recorder, "_terminate", lambda *args, **kwargs: None)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(
        pid=123, poll=lambda: None))
    monkeypatch.setattr(screen, "start_process", lambda *_: calls.append("screen") or 124)
    monkeypatch.setattr(screen, "request_stop", lambda *_: None)
    monkeypatch.setattr(screen, "wait_stopped", lambda *_: calls.append("wait") or True)
    monkeypatch.setattr(screen, "finalize_session", lambda *_: calls.append("ocr") or True)

    run_cli(monkeypatch, "start", "--mode", "external")
    state = json.loads(home.state_file.read_text())
    sid = state["session_id"]
    directory = home.session_dir(sid)
    assert calls == [[sys.executable, "-m", "scriba", "record", sid, "--no-audio"], "screen"]
    assert state["worker_pid"] is None and state["screen_pid"] == 124
    meta = json.loads((directory / "meta.json").read_text())
    assert (meta["mode"], meta["model"], meta["tracks"]) == ("external", "external", [])

    if min_keep:
        with pytest.raises(recorder.RecorderError, match="未満"):
            recorder.stop(config.load())
        assert not directory.exists() and calls[-1] == "wait"
    else:
        run_cli(monkeypatch, "stop")
        assert calls[2:] == ["wait", "ocr"]
        assert "stopped_at" in json.loads((directory / "meta.json").read_text())
        assert not list((directory / "transcripts").iterdir())
    assert not home.state_file.exists()


def test_no_audio_child_never_imports_audio_libraries(home, session):
    (home.base_dir / "config.toml").write_text("max_recording_min = 0\n")
    code = """
import runpy, sys
class Guard:
    def find_spec(self, name, *args):
        if name in {"sounddevice", "soundfile"}:
            raise AssertionError(name)
sys.meta_path.insert(0, Guard())
runpy.run_module("scriba", run_name="__main__")
assert not {"sounddevice", "soundfile"}.intersection(sys.modules)
"""
    subprocess.run([sys.executable, "-c", code, "record", SID, "--no-audio"], check=True, timeout=10)
    assert (session / "timeout").exists()


@pytest.mark.parametrize("segments", [
    [], {}, [None], [{"text": "発話"}], [{"start": -1, "text": "発話"}],
    [{"start": True, "text": "発話"}], [{"start": float("nan"), "text": "発話"}],
    [{"start": 0, "text": None}], [{"start": 0, "text": "  "}],
])
def test_invalid_import_does_not_write(session, monkeypatch, segments):
    before = (session / "meta.json").read_bytes()
    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, "import", SID, "-", payload={**PAYLOAD, "segments": segments})
    assert exc.value.code == 1
    assert (session / "meta.json").read_bytes() == before
    assert not list((session / "transcripts").iterdir())


def test_active_or_missing_session_rejected(home, session, monkeypatch):
    home.state_file.write_text(json.dumps({
        "session_id": SID, "record_pid": os.getpid(), "started_at": START.isoformat(),
    }))
    for sid in ("latest", SID, "missing"):
        with pytest.raises(SystemExit) as exc:
            run_cli(monkeypatch, "import", sid, payload=PAYLOAD)
        assert exc.value.code == 1
    assert not list((session / "transcripts").iterdir())


def test_import_and_merge_preserve_speakers_frontmatter_and_view(home, session, monkeypatch):
    home.dictionary_path.write_text("replacements:\n  設計ショー: 設計書\n")
    started = (START + timedelta(seconds=10)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    payload = {**PAYLOAD, "started_at": started, "title": "定例", "organizer": "host@acme.example",
               "segments": [
                   {"start": 1, "speaker": "司会", "text": "はい"},
                   {"start": 2, "speaker": "司会", "text": "はい。"},
                   {"start": 3, "speaker": "参加者", "text": "はい"},
                   {"start": 4, "speaker": "参加者", "text": "設計ショー"},
                   {"start": 50, "speaker": " ", "text": "確認確認確認"},
               ]}
    run_cli(monkeypatch, "import", "latest", payload=payload)
    meta = json.loads((session / "meta.json").read_text())
    assert meta["external"]["offset_sec"] == 10
    assert meta["external"]["source_id"] == "meeting-1" and meta["external"]["imported_at"]
    assert meta["enrich"]["showAs"] == "busy"
    raw = json.loads((session / "transcripts/external.json").read_text())
    assert raw["offset_sec"] == 10 and raw["segments"] == payload["segments"]
    combined = transcriber.find_combined(home, SID)
    text = combined.read_text()
    assert text.startswith("---\ntitle: 定例\n") and "organization: acme.example" in text
    assert text.endswith("\n\n[00:11] [司会]\nはい\n\n[00:13] [参加者]\nはい\n設計書\n\n[01:00] [不明]\n確認\n")
    run_cli(monkeypatch, "merge", SID)
    assert combined.read_text() == text
    html = render.session_detail(home, SID)
    assert html.count('class="t-chunk"') == 3
    assert '<div class="t-time">[00:13] [参加者]</div><p class="t-text">はい設計書</p>' in html
    run_cli(monkeypatch, "merge", SID, "--until", "1")
    assert "[不明]" not in combined.read_text()


def test_screen_offset_applied_only_to_export_and_retry(home, session, monkeypatch):
    (home.base_dir / "config.toml").write_text(f'export_dir = "{home.base_dir / "out"}"\n')
    screens = session / "screens"
    screens.mkdir()
    (screens / "slide.jpg").write_bytes(b"image")
    appearances = [{"onset_sec": n, "end_sec": n+2} for n in (0.5, 3600)]
    index = screens / "ocr.json"
    index.write_text(json.dumps({"schema_version": 1, "session_id": SID, "frames": [
        {"adopted": True, "file": "slide.jpg", "appearances": appearances},
    ]}))
    original = index.read_bytes()
    started = (START - timedelta(seconds=59)).astimezone().isoformat()
    source = home.base_dir / "input.json"
    source.write_text(json.dumps({**PAYLOAD, "started_at": started}, ensure_ascii=False))
    dest = home.base_dir / "out/transcript/demo/261201_0900.txt"
    published = dest.with_suffix(".screens") / "ocr.json"
    replace = os.replace

    def interrupt(src, dst):
        if dst == dest:
            assert published.is_file()
            raise OSError("中断")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        run_cli(patch, "import", SID, str(source), "--project", "demo")
    assert not dest.exists()
    assert json.loads(published.read_text())["frames"][0]["appearances"] == [
        {"onset_sec": 59.5, "end_sec": 61.5, "onset_time": "00:59", "end_time": "01:01"},
        {"onset_sec": 3659, "end_sec": 3661, "onset_time": "60:59", "end_time": "61:01"},
    ]
    first = published.read_bytes()
    run_cli(monkeypatch, "export", SID, "--project", "demo")
    assert dest.read_text() == "[00:01]\n議題です\n"
    assert published.read_bytes() == first and index.read_bytes() == original


def test_calendar_and_time_only_blocks(home, session, monkeypatch):
    event = {"id": "event", "subject": "予定", "start": START.astimezone(timezone.utc).isoformat(),
             "end": (START + timedelta(minutes=30)).astimezone(timezone.utc).isoformat()}
    monkeypatch.setattr(calendar, "load_events", lambda cfg, around: [event] if around == START else [])
    payload = {**PAYLOAD, "title": "入力", "segments": [{"start": n, "text": str(n)} for n in [120, 0, 3]]}
    transcriber.import_external(home, SID, payload)
    text = transcriber.find_combined(home, SID).read_text()
    assert "title: 予定\n" in text and text.endswith("[00:00]\n0\n3\n\n[02:00]\n120\n")


def test_empty_merge_rejected_and_chunks_preferred(home, session):
    with pytest.raises(ValueError):
        transcriber.merge_session(home, SID)
    assert not list((session / "transcripts").glob("*.txt"))
    (session / "transcripts/teams_000.json").write_text(json.dumps(PAYLOAD))
    (session / "transcripts/external.json").write_text("invalid")
    assert transcriber.merge_session(home, SID).read_text() == "[00:01]\n議題です\n"


@pytest.mark.parametrize("consumed", [True, False])
def test_timeout_prevents_automatic_export(home, session, monkeypatch, consumed):
    home.export_dir = str(home.base_dir / "out")
    if consumed:
        path = session / "meta.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "stopped_reason": "timeout"}))
    else:
        (session / "timeout").touch()
    notices = []
    monkeypatch.setattr(export, "notify", lambda *args: notices.append(args))
    transcriber.import_external(home, SID, PAYLOAD, project_override="demo")
    assert notices and not Path(home.export_dir).exists()


def test_static_view_preserves_markup_as_text(home, session):
    payload = {**PAYLOAD, "segments": [{"start": 1, "text": "終了タグ </script> の説明"}]}
    transcriber.import_external(home, SID, payload)
    html = render.generate(home).read_text()
    assert r"終了タグ \u003c/script> の説明" in html


def test_existing_title_and_naive_start(home, session):
    path = session / "meta.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "title": "手動設定"}))
    home.enrich_projects = [{"alias": "demo", "keywords": ["手動設定"]}]
    home.export_dir = str(home.base_dir / "out")
    payload = {**PAYLOAD, "title": "入力", "started_at": (START + timedelta(seconds=2)).isoformat()}
    result = transcriber.import_external(home, SID, payload)
    assert result["offset_sec"] == 2 and result["export"]["project"] == "demo"
    assert json.loads(path.read_text())["enrich"]["subject"] == "手動設定"
