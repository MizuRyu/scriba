"""常時録音の常駐プロセス。`scriba listen on` で起動する。

OS の既定の入力を録り続け、完成したチャンクを順に文字起こしする。会議の録音（state.json）とは
独立に動く。マイクの許可は watch と同じく起動元のものが使われる。
listen_pause_idle_min を設定すると、寝ている時間帯に入力も発話も無い間は、入力を閉じて待つ。
listen_pause_on_battery を設定すると、電池で動いている間は、入力を閉じて待つ。
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import sounddevice as sd

from scriba.config import Config
from scriba.listen.backlog import Backlog
from scriba.listen.track import Track
from scriba.meeting import detect
from scriba.notify import notify
from scriba.recording import recorder

POLL_SEC = 3
LAUNCH_ENV = "SCRIBA_LISTEN_ID"  # 起動元が常駐へ起動 ID を渡す
_LAUNCH_ID = re.compile(r"[0-9a-f]{32}")
_MARK_NAME = re.compile(rf"listen_paused\.([1-9][0-9]*)\.{_LAUNCH_ID.pattern}(\.tmp)?")  # _pause_file の印と、その書きかけ
STALL_SEC = 10  # 音声がこれだけ届かなければ、デバイスが消えたとみなして開き直す


def run(cfg: Config) -> None:
    cfg = cfg.for_listen()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    backlog = Backlog(cfg)
    track: Track | None = None
    device = session = None
    warned = False
    mark = _pause_file(cfg, os.getpid(), _launch_id())
    paused: str | None = None  # 印の名前は起動ごとに新しいので、起動した時点で印は無い
    mark_failed = False
    _clear_old_marks(cfg)
    print("listen 開始", flush=True)
    while not stop.is_set():
        current = detect.default_input_device()
        pause = _pause_reason(cfg, backlog)
        if pause != paused:
            try:
                _mark_paused(mark, pause)
                paused, mark_failed = pause, False
            except OSError as e:  # 印は status の表示のためだけにある。入力の開閉は続け、次の周回で書き直す
                if not mark_failed:
                    print(f"一時停止の印を更新できません（次の周回で再試行）: {e}", flush=True)
                mark_failed = True
        if track and pause:
            print(f"{pause}。入力を閉じます", flush=True)
            _close(track, backlog)
            track = None
        elif track and (current != device or time.monotonic() - track.heard_at > STALL_SEC):
            # 開き直すと新しいセッションになる。途切れた時間をまたいで本文の時刻をずらさないため
            print("入力デバイスが変わったか、音声が途絶えました。開き直します", flush=True)
            _close(track, backlog)
            track = None
        if track is None and current is not None and not pause:
            track = _open(cfg)
            device = current
            if track is None and not warned:
                notify("Scriba 警告", "常時録音の入力デバイスを開けません")
            warned = track is None
        recording = track.recording if track else None
        if recording:
            backlog.add(recording[0])
            if recording[0] != session:
                session = recording[0]
                for removed in recorder.cleanup(cfg):
                    print(f"クリーンアップ: {removed}", flush=True)
        worked = backlog.step(recording, detect.mic_in_use(cfg.listen_yield_apps))
        stop.wait(0 if worked else POLL_SEC)
    if track:
        track.close()
    try:
        _mark_paused(mark, None)
    except OSError as e:
        print(f"一時停止の印を消せません: {e}", flush=True)
    print("listen 終了", flush=True)


def _pause_reason(cfg: Config, backlog: Backlog) -> str | None:
    """入力を閉じておく理由。開いてよければ None。"""
    if cfg.listen_pause_on_battery and detect.on_battery():
        return "電池で動いています"
    if pausing(cfg, datetime.now(), detect.input_idle_seconds(), time.monotonic() - backlog.spoke_at):
        return f"入力も発話も {cfg.listen_pause_idle_min} 分ありません"
    return None


def pausing(cfg: Config, now: datetime, idle_sec: float, silent_sec: float) -> bool:
    """入力を閉じておく間は True。設定した時間帯の中で、入力も発話も listen_pause_idle_min 分無い間。

    why not 発話で再開: 入力を閉じている間は音声が届かない。再開の合図は、キーボードやマウスの入力と、時間帯の終わりだけになる。
    """
    limit = cfg.listen_pause_idle_min * 60
    start, end = cfg.listen_pause_from_hour, cfg.listen_pause_until_hour
    # 開始が終了より後なら日付をまたぐ（22 時から 6 時）。同じ値なら終日
    in_hours = start <= now.hour < end if start < end else now.hour >= start or now.hour < end
    return limit > 0 and in_hours and idle_sec >= limit and silent_sec >= limit


def _close(track: Track, backlog: Backlog) -> None:
    """入力を閉じ、最後のセッションを文字起こし待ちに入れる。"""
    track.close()
    # 時が変わった直後に閉じると、ループがまだ拾っていない新しいセッションに最後のチャンクが入っている
    backlog.add(track.session_id)


def _open(cfg: Config) -> Track | None:
    # PortAudio はデバイスの一覧を初期化の時点で固定する。抜き差しの後は初期化し直さないと新しい既定の入力を開けない
    sd._terminate()
    sd._initialize()
    track = Track(cfg)
    try:
        track.start()
    except Exception as e:
        print(f"入力デバイスを開けません: {e}", flush=True)
        shutil.rmtree(cfg.session_dir(track.session_id), ignore_errors=True)
        return None
    return track


def paused_reason(cfg: Config, pid: int, launch: str | None) -> str | None:
    """running が返した常駐が入力を閉じている理由。開いていれば None。"""
    if launch is None:
        return None
    try:
        return _pause_file(cfg, pid, launch).read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:  # 読めない印は無いものとして扱う
        print(f"一時停止の印を読めません: {e}", file=sys.stderr)
        return None


def _mark_paused(path: Path, reason: str | None) -> None:
    """自分の印を reason に合わせる。できなければ OSError。"""
    # why not listen.json に書く: listen.json は起動元が常駐の起動直後に書くので、常駐の書いた理由を上書きしうる
    # why 常駐ごとのファイル: off の直後に on すると、止まる途中の古い常駐と新しい常駐が同時に動く。共有すると互いの印を上書き・削除しうる
    if reason:
        staged = path.with_name(f"{path.name}.tmp")
        staged.unlink(missing_ok=True)  # 残った書きかけを消す。リンクならリンクだけが消え、リンク先には触れない
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(reason)
        staged.replace(path)  # 書きかけを status に読ませない
    else:
        path.unlink(missing_ok=True)


def _clear_old_marks(cfg: Config) -> None:
    """落ちた常駐が残した印を消す。status は読まないが、残すと溜まる。動いている常駐（止まる途中も含む）の印は残す。"""
    for path in cfg.base_dir.glob("listen_paused.*"):
        mark = _MARK_NAME.fullmatch(path.name)
        if not mark or not _ended(int(mark.group(1))):
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            print(f"古い一時停止の印を消せません: {e}", flush=True)


def _launch_id() -> str:
    """この常駐の起動 ID。起動元が渡したものを使い、無ければ作る（その印は status に読まれない）。"""
    return _valid_launch_id(os.environ.get(LAUNCH_ENV)) or uuid.uuid4().hex


def _valid_launch_id(value: object) -> str | None:
    """起動 ID の形なら value、そうでなければ None。印の名前に使う値は、必ずここを通す。"""
    return value if isinstance(value, str) and _LAUNCH_ID.fullmatch(value) else None


def _ended(pid: int) -> bool:
    """pid のプロセスが終わったと確かめられれば True。確かめられなければ印を消さない側に倒す。"""
    # why not recorder._alive: 権限が無い（EPERM、他人のプロセスが動いている）ときも終わった扱いにする
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):  # EPERM と、pid の範囲を超える数字
        return False
    return False


def running(cfg: Config) -> tuple[int, str | None] | None:
    """listen.json の常駐の pid と起動 ID。動いていなければ None。起動 ID を書かない版が起動した常駐の ID は None。"""
    # why listen.json を 1 回だけ読む: 生存確認の後に読み直すと、その間の listen off で中身が消えている
    try:
        launched = json.loads(_pid_file(cfg).read_text(encoding="utf-8"))
        pid = launched["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not recorder._alive(pid):
        return None
    # 落ちた後に pid が別のプロセスへ再利用されていたら、常駐とはみなさない
    cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    return (pid, _valid_launch_id(launched.get("id"))) if "scriba listen run" in cmd else None


def running_pid(cfg: Config) -> int | None:
    listening = running(cfg)
    return listening[0] if listening else None


def enable(cfg: Config) -> bool:
    """常駐プロセスを起動する。既に動いていれば False。"""
    if running_pid(cfg):
        return False
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    log = open(cfg.logs_dir / "listen.log", "a")
    launch = uuid.uuid4().hex
    # why not 起動前に listen.json を消す: listen on が重なると、先に起動した常駐の記録を消しうる。
    # その後こちらの起動が失敗すると、先の常駐は status に出ず、listen off でも止められない
    proc = subprocess.Popen(
        [sys.executable, "-m", "scriba", "listen", "run"],
        stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        env={**os.environ, LAUNCH_ENV: launch},
    )
    _pid_file(cfg).write_text(json.dumps({"pid": proc.pid, "id": launch}), encoding="utf-8")
    notify("Scriba", "常時録音を開始しました")
    return True


def disable(cfg: Config) -> bool:
    """常駐プロセスを止める。動いていなければ False。文字起こしの途中なら、そのチャンクを終えてから止まる。"""
    pid = running_pid(cfg)
    _pid_file(cfg).unlink(missing_ok=True)
    if not pid:
        return False
    os.kill(pid, signal.SIGTERM)
    notify("Scriba", "常時録音を停止しました")
    return True


def _pid_file(cfg: Config):
    return cfg.base_dir / "listen.json"


def _pause_file(cfg: Config, pid: int, launch: str) -> Path:
    # why 起動 ID を名前に含める: pid だけだと、落ちた常駐の pid を再利用した常駐と印が同じファイルになり、
    # 古い理由を読んだり、終了を確かめてから消すまでの間に書かれた新しい印を消したりする
    return cfg.base_dir / f"listen_paused.{pid}.{launch}"
