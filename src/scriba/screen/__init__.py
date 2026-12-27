"""会議画面の取得と停止後の文字認識。画像処理は同梱の Swift に閉じる。"""

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from scriba.config import Config


def prepare_binary(base_dir: Path) -> Path:
    source = Path(__file__).with_name("scriba_screen.swift")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    binary = base_dir / "bin" / f"scriba-screen-{digest}"
    if not os.access(binary, os.X_OK):
        binary.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=binary.parent) as tmp:
            output = Path(tmp) / "scriba-screen"
            subprocess.run([
                "swiftc", "-O", "-parse-as-library", "-swift-version", "6",
                "-target", "arm64-apple-macos14.2", str(source), "-o", str(output),
            ], check=True, timeout=60)
            os.replace(output, binary)
    return binary


def _origin(session: Path, started_at: str) -> float:
    try:
        return (session / "chunks/system_000.wav").stat().st_birthtime
    except (OSError, AttributeError):
        return datetime.fromisoformat(started_at).timestamp()


def start_process(cfg: Config, session: Path, record: subprocess.Popen, started_at: str) -> int | None:
    try:
        binary = prepare_binary(cfg.base_dir)
        if record.poll() is not None:
            return None
        directory = session / "screens"
        directory.mkdir()
        with (session / "screen.log").open("a") as log:
            # 子の stdout/stderr が開いている間だけロックを保持する。権限不足等で
            # 早期終了した PID が再利用されても、別プロセスに停止信号を送らない。
            fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return subprocess.Popen([
                str(binary), "watch", "--dir", str(directory), "--record-pid", str(record.pid),
                "--start", str(_origin(session, started_at)), "--interval", str(cfg.screen_interval),
                "--max-frames", str(cfg.screen_max_frames),
            ], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True).pid
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        print(f"警告: 画面取得を開始できませんでした。音声録音を継続します: {e}", file=sys.stderr)
        return None


def _busy(session: Path) -> bool:
    try:
        with (session / "screen.log").open("r") as log:
            fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def request_stop(session: Path, pid: int | None) -> None:
    try:
        if pid and pid > 0 and _busy(session):
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass  # 録音 PID の終了も Swift が監視する


def wait_stopped(session: Path) -> bool:
    deadline = time.monotonic() + 0.5
    try:
        while _busy(session):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
    except OSError:
        return False
    return True


def _recording(cfg: Config) -> bool:
    try:
        pid = json.loads(cfg.state_file.read_text(encoding="utf-8"))["record_pid"]
        if pid > 0:
            os.kill(pid, 0)
            return True
    except (FileNotFoundError, ProcessLookupError):
        pass
    return False


def finalize_session(cfg: Config, session_id: str) -> bool:
    """索引確定済みか画像がないときだけ転送可能。延期時は次の export で再試行する。"""
    session = cfg.session_dir(session_id)
    directory = session / "screens"
    index = directory / "ocr.json"
    if not directory.is_dir() or index.is_file():
        return True
    try:
        if _busy(session):
            return False
        events = directory / "events.jsonl"
        if not any(directory.glob("*.jpg")) and (not events.exists() or not events.stat().st_size):
            return True
        if _recording(cfg):
            print("録音中のため画面の文字認識を延期します", file=sys.stderr)
            return False
        meta = json.loads((session / "meta.json").read_text(encoding="utf-8"))
        duration = 0.0
        if meta.get("stopped_at"):
            duration = datetime.fromisoformat(meta["stopped_at"]).timestamp() - _origin(session, meta["started_at"])
        with (session / "screen.log").open("a") as log:
            fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
            subprocess.run([
                str(prepare_binary(cfg.base_dir)), "ocr", "--dir", str(directory),
                "--duration", str(max(0.0, duration)),
            ], stdin=subprocess.DEVNULL, check=True, timeout=900, stdout=log, stderr=log)
        return index.is_file()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
        print(f"警告: 画面の文字認識と転送を延期します: {e}", file=sys.stderr)
        return False
