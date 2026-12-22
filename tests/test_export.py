import json
import os

from scriba import export
from scriba.config import Config


def _make_session(cfg: Config, sid: str, *, meta: dict, combined: bool = True) -> None:
    sdir = cfg.session_dir(sid)
    (sdir / "transcripts").mkdir(parents=True)
    (sdir / "meta.json").write_text(json.dumps({"session_id": sid, **meta}, ensure_ascii=False), encoding="utf-8")
    if combined:
        (sdir / "transcripts" / "combined.txt").write_text("本文", encoding="utf-8")


def _cfg(tmp_path) -> Config:
    return Config(base_dir=tmp_path / "scriba", export_dir=str(tmp_path / "inbox"))


def test_project_override_exports_untitled_as_timestamp_name(tmp_path):
    """title 無しでも project を指定すれば yymmdd_hhmm.txt で転送される。"""
    cfg = _cfg(tmp_path)
    _make_session(cfg, "20261025-093000", meta={"started_at": "2026-10-25T09:30:00"})
    from scriba.transcription import transcriber
    combined = transcriber.find_combined(cfg, "20261025-093000")
    combined.rename(combined.parent / transcriber.combined_filename(cfg, "20261025-093000"))

    result = export.export_session(cfg, "20261025-093000", project_override="acme")

    assert result["project"] == "acme"
    assert result["path"] == str(tmp_path / "inbox" / "transcript" / "acme" / "261025_0930.txt")
    meta = json.loads((cfg.session_dir("20261025-093000") / "meta.json").read_text(encoding="utf-8"))
    assert meta["exported_at"]


def test_unclassified_without_project_is_skipped(tmp_path):
    cfg = _cfg(tmp_path)
    _make_session(cfg, "20261025-093000", meta={"started_at": "2026-10-25T09:30:00"})

    result = export.export_session(cfg, "20261025-093000")

    assert result == {"skipped": True, "reason": "unclassified"}
    assert not (tmp_path / "inbox").exists()


def test_list_unexported_returns_only_pending(tmp_path):
    """転送済み・combined 無し・録音中は除き、未転送だけを返す。"""
    cfg = _cfg(tmp_path)
    _make_session(cfg, "a-pending", meta={"title": "定例", "started_at": "2026-10-25T09:30:00"})
    _make_session(cfg, "b-exported", meta={"exported_at": "2026-10-25T10:00:00"})
    _make_session(cfg, "c-no-combined", meta={}, combined=False)
    _make_session(cfg, "d-recording", meta={})
    cfg.state_file.write_text(json.dumps({"session_id": "d-recording"}), encoding="utf-8")

    assert export.list_unexported(cfg) == [
        {"id": "a-pending", "title": "定例", "started_at": "2026-10-25T09:30:00", "reason": "unclassified"},
    ]


def test_export_subdir_template(tmp_path):
    cfg = Config(base_dir=tmp_path / "scriba", export_dir=str(tmp_path / "inbox"), export_subdir="{project}/meetings")
    _make_session(cfg, "20261025-093000", meta={"started_at": "2026-10-25T09:30:00"})

    result = export.export_session(cfg, "20261025-093000", project_override="acme")

    assert result["path"] == str(tmp_path / "inbox" / "acme" / "meetings" / "combined.txt")


def test_without_export_dir_nothing_is_exported_or_counted(tmp_path):
    cfg = Config(base_dir=tmp_path / "scriba")
    _make_session(cfg, "20261025-093000", meta={"started_at": "2026-10-25T09:30:00"})

    assert export.export_session(cfg, "20261025-093000", project_override="acme") == {
        "skipped": True, "reason": "export_dir not set",
    }
    assert export.list_unexported(cfg) == []


def test_screens_published_before_unchanged_transcript(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _make_session(cfg, "demo", meta={})
    screens = cfg.session_dir("demo") / "screens"
    screens.mkdir()
    frames = [{"adopted": keep, "file": f"slide-{i:05}.jpg"} for i, keep in enumerate([True, False], 1)]
    for frame in frames:
        (screens / frame["file"]).write_bytes(b"image")
    index = {"schema_version": 1, "session_id": "demo", "frames": frames}
    (screens / "ocr.json").write_text(json.dumps(index))
    dest = tmp_path / "inbox/transcript/acme"
    bundle = dest / "combined.screens"
    transcript = dest / "combined.txt"
    original = b"\xef\xbb\xbftext\r\n"
    (cfg.session_dir("demo") / "transcripts/combined.txt").write_bytes(original)
    replace = os.replace
    published = []

    def observe(src, dst):
        if dst == bundle:
            assert src == dest / ".combined.screens.tmp"
            assert not transcript.exists()
            published.append("screens")
        if dst == transcript:
            assert bundle.is_dir()
            published.append("text")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", observe)
    export.export_session(cfg, "demo", "acme")
    assert published == ["screens", "text"]
    assert transcript.read_bytes() == original
    assert sorted(p.name for p in bundle.iterdir()) == ["ocr.json", "slide-00001.jpg"]
    assert json.loads((bundle / "ocr.json").read_text()) == {**index, "frames": frames[:1]}
    assert json.loads((screens / "ocr.json").read_text()) == index


def test_no_adopted_frames_exports_only_text(tmp_path):
    cfg = _cfg(tmp_path)
    _make_session(cfg, "demo", meta={})
    screens = cfg.session_dir("demo") / "screens"
    screens.mkdir()
    (screens / "ocr.json").write_text(json.dumps({
        "schema_version": 1, "session_id": "demo", "frames": [{"adopted": False}],
    }))
    export.export_session(cfg, "demo", "acme")
    assert [p.name for p in (tmp_path / "inbox/transcript/acme").iterdir()] == ["combined.txt"]


def test_pending_screens_block_export_until_retry(tmp_path):
    cfg = _cfg(tmp_path)
    _make_session(cfg, "demo", meta={})
    session = cfg.session_dir("demo")
    screens = session / "screens"
    screens.mkdir()
    (screens / "events.jsonl").write_text("{}\n")
    (screens / "slide-00001.jpg").write_bytes(b"image")
    cfg.state_file.write_text(json.dumps({"session_id": "next", "record_pid": os.getpid()}))
    assert export.export_session(cfg, "demo", "acme")["skipped"]
    assert "exported_at" not in json.loads((session / "meta.json").read_text())
    assert not (tmp_path / "inbox").exists()
    cfg.state_file.unlink()
    (screens / "ocr.json").write_text(json.dumps({
        "schema_version": 1, "session_id": "demo", "frames": [{"adopted": True, "file": "slide-00001.jpg"}],
    }))
    assert export.export_session(cfg, "demo", "acme")["project"] == "acme"


def test_interrupted_publication_retries_with_matching_screens(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _make_session(cfg, "demo", meta={})
    session = cfg.session_dir("demo")
    screens = session / "screens"
    screens.mkdir()
    image = screens / "slide-00001.jpg"
    (screens / "ocr.json").write_text(json.dumps({
        "session_id": "demo", "schema_version": 1, "frames": [{"adopted": True, "file": image.name}],
    }))
    dest = tmp_path / "inbox/transcript/acme"
    assert export.export_session(cfg, "demo", "acme")["skipped"]
    assert not list(dest.iterdir())
    image.write_bytes(b"image")
    replace = os.replace

    def interrupt(src, dst):
        if dst.suffix == ".txt":
            raise OSError("interrupted")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        assert export.export_session(cfg, "demo", "acme")["skipped"]
    assert "exported_at" not in json.loads((session / "meta.json").read_text())
    assert [p.name for p in dest.iterdir()] == ["combined.screens"]
    assert export.export_session(cfg, "demo", "acme")["project"] == "acme"
    assert (dest / "combined.txt").read_text() == "本文"
