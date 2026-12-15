import io
import json
import os
import subprocess
import sys
import time
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from datetime import datetime, timedelta

import pytest

from scriba import cli
from scriba.config import Config, load
from scriba.listen import resident
from scriba.listen.backlog import Backlog
from scriba.listen.resident import _close, pausing
from scriba.listen.track import Track


def test_listen_sessions_live_apart_from_meeting_sessions(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path)
    assert cfg.for_listen().session_dir("s1") == tmp_path / "listen" / "s1"
    assert cfg.session_dir("s1") == tmp_path / "sessions" / "s1"
    # 置き場の名前は config.toml から変えられない
    (tmp_path / "config.toml").write_text('sessions_name = "elsewhere"\n', encoding="utf-8")
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    assert load().sessions_dir == tmp_path / "sessions"


class _Clock:
    def __init__(self, *times: str):
        self.times = [datetime.fromisoformat(t) for t in times]

    def __call__(self) -> datetime:
        return self.times.pop(0) if len(self.times) > 1 else self.times[0]


def _close_chunk(track: Track) -> None:
    """録音スレッドがチャンクを閉じたときと同じ順で進める。"""
    track.idx += 1
    track._chunk_closed()


def test_track_keeps_session_within_the_hour_and_switches_when_the_hour_changes(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    track = Track(cfg, now=_Clock("2026-01-05T10:57:00", "2026-01-05T10:59:00", "2026-01-05T11:01:00"))
    assert track.recording == ("20260105-105700", 0)

    _close_chunk(track)  # 10:59。同じ時なので同じセッションの次のチャンク
    assert track.recording == ("20260105-105700", 1)

    _close_chunk(track)  # 11:01。時が変わったので新しいセッションの最初のチャンク
    assert track.recording == ("20260105-110100", 0)
    assert track.dir == cfg.session_dir("20260105-110100") / "chunks"
    meta = json.loads((cfg.session_dir("20260105-110100") / "meta.json").read_text(encoding="utf-8"))
    assert meta["started_at"] == "2026-01-05T11:01:00"
    assert meta["tracks"] == ["mic"]


def test_track_opened_again_within_the_same_second_gets_its_own_session(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    first = Track(cfg, now=_Clock("2026-01-05T10:57:00"))
    again = Track(cfg, now=_Clock("2026-01-05T10:57:00"))  # 入力が続けて切り替わると、同じ秒に開き直す
    assert first.recording == ("20260105-105700", 0)
    assert again.recording == ("20260105-105701", 0)


def test_closing_right_after_the_hour_changes_keeps_the_new_session_in_the_backlog(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    backlog = Backlog(cfg)
    track = Track(cfg, now=_Clock("2026-01-05T10:59:00", "2026-01-05T11:01:00"))
    backlog.add(track.session_id)
    _close_chunk(track)  # 11:01。常駐のループが拾う前に新しいセッションへ替わる
    track.close = lambda: None  # ストリームを開いていない

    _close(track, backlog)

    assert "20260105-110100" in backlog.sessions


def _chunk(cfg: Config, session_id: str, idx: int):
    chunks = cfg.session_dir(session_id) / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    (cfg.session_dir(session_id) / "transcripts").mkdir(exist_ok=True)
    wav = chunks / f"mic_{idx:03d}.wav"
    wav.write_bytes(b"RIFF")
    return wav


def _backlog(cfg: Config, texts: dict[str, str], merged: list[str]) -> Backlog:
    """texts はチャンク名ごとの認識結果。空文字は発話なし、無いチャンクは失敗。"""

    def transcribe(cfg, session_id, wav):
        text = texts[wav.stem]
        out = cfg.session_dir(session_id) / "transcripts" / f"{wav.stem}.json"
        out.write_text(json.dumps({"text": text, "segments": []}), encoding="utf-8")
        return {"no_speech_skipped": not text}

    return Backlog(cfg, transcribe=transcribe, merge=lambda cfg, session_id: merged.append(session_id))


def test_backlog_leaves_the_chunk_being_written(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    done, writing = _chunk(cfg, "s1", 0), _chunk(cfg, "s1", 1)
    merged: list[str] = []
    backlog = _backlog(cfg, {"mic_000": "こんにちは"}, merged)

    assert backlog.step(("s1", 1), busy=False) is True
    assert backlog.step(("s1", 1), busy=False) is False
    assert merged == ["s1"]
    assert done.exists() and writing.exists()  # 発話のある音声は残す


def test_backlog_waits_while_another_app_uses_the_microphone(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    _chunk(cfg, "s1", 0)
    merged: list[str] = []
    backlog = _backlog(cfg, {"mic_000": "こんにちは"}, merged)

    assert backlog.step(("s1", 1), busy=True) is False
    assert merged == []
    assert backlog.step(("s1", 1), busy=False) is True


def test_backlog_drops_audio_without_speech_and_sessions_without_text(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    silent = _chunk(cfg, "s1", 0)
    _chunk(cfg, "s2", 0)
    merged: list[str] = []
    backlog = _backlog(cfg, {"mic_000": ""}, merged)

    assert backlog.step(("s2", 0), busy=False) is True
    assert not silent.exists()
    assert backlog.step(("s2", 0), busy=False) is False  # s1 は録音を終えていて、発話が無い
    assert not cfg.session_dir("s1").exists()
    assert cfg.session_dir("s2").exists()  # 録音中のセッションは消さない
    assert merged == []


def test_backlog_keeps_sessions_with_text_and_stops_scanning_them(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    _chunk(cfg, "s1", 0)
    backlog = _backlog(cfg, {"mic_000": "メモ"}, [])

    assert backlog.step(None, busy=False) is True
    assert backlog.step(None, busy=False) is False
    assert cfg.session_dir("s1").exists()
    assert backlog.sessions == []


def test_backlog_keeps_audio_when_transcription_fails(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    wav = _chunk(cfg, "s1", 0)
    backlog = _backlog(cfg, {}, [])  # 認識結果が無いので KeyError で失敗する

    assert backlog.step(None, busy=False) is True
    assert backlog.step(None, busy=False) is False  # 同じチャンクを繰り返し試さない
    assert wav.exists()
    assert cfg.session_dir("s1").exists()


def test_backlog_remembers_when_speech_was_last_heard(tmp_path):
    cfg = Config(base_dir=tmp_path).for_listen()
    _chunk(cfg, "s1", 0)
    _chunk(cfg, "s1", 1)
    backlog = _backlog(cfg, {"mic_000": "", "mic_001": "メモ"}, [])
    started = backlog.spoke_at = time.monotonic() - 3600

    backlog.step(None, busy=False)  # 発話なし
    assert backlog.spoke_at == started
    backlog.step(None, busy=False)  # 発話あり
    assert time.monotonic() - backlog.spoke_at < 60


def test_listening_pauses_only_at_night_without_input_and_speech(tmp_path):
    cfg = Config(base_dir=tmp_path, listen_pause_idle_min=30)
    night, day = datetime.fromisoformat("2026-01-05T02:00:00"), datetime.fromisoformat("2026-01-05T14:00:00")
    half_hour = 30 * 60

    assert pausing(cfg, night, idle_sec=half_hour, silent_sec=half_hour) is True
    assert pausing(cfg, night, idle_sec=5, silent_sec=half_hour) is False  # 入力があれば再開する
    assert pausing(cfg, night, idle_sec=half_hour, silent_sec=5) is False  # 触らずに話している間は止めない
    assert pausing(cfg, day, idle_sec=half_hour, silent_sec=half_hour) is False  # 時間帯が終われば再開する
    assert pausing(Config(base_dir=tmp_path), night, idle_sec=half_hour, silent_sec=half_hour) is False  # 既定は無効


def test_pause_hours_may_cross_midnight(tmp_path):
    cfg = Config(base_dir=tmp_path, listen_pause_idle_min=30, listen_pause_from_hour=22, listen_pause_until_hour=6)
    long = 3600

    assert pausing(cfg, datetime.fromisoformat("2026-01-05T23:00:00"), long, long) is True
    assert pausing(cfg, datetime.fromisoformat("2026-01-05T05:59:00"), long, long) is True
    assert pausing(cfg, datetime.fromisoformat("2026-01-05T06:00:00"), long, long) is False
    assert pausing(cfg, datetime.fromisoformat("2026-01-05T21:59:00"), long, long) is False


class _World:
    """常駐のループが読む外界（時計、電源、キー入力、発話）を模擬し、入力を開閉した場面を記録する。

    phases は (場面, 分, 変化) の列。変化は battery（電池で動いている）、typing（キーやマウスを触っている）、
    speaking（話している。入力が開いている間だけ届く）を切り替え、late_speech（閉じる直前のチャンクの文字起こしが
    終わり、発話が見つかる）を 1 度だけ起こす。do には場面に入ったときに呼ぶ関数を渡す。
    """

    def __init__(self, monkeypatch, start: str):
        self.started = datetime.fromisoformat(start)
        self.mono = 0.0
        self.phases: list = []
        self.battery = self.typing = self.speaking = self.late_speech = False
        self.last_input = 0.0
        self.track = None
        self.log: list[tuple[str, str]] = []
        self.phase = ""
        self.probe = None  # 場面ごとに 1 度、ループが 1 周した後で呼ぶ
        self.probed: dict[str, str] = {}
        world = self

        class _Clock:
            @staticmethod
            def monotonic() -> float:
                return world.mono

        class _Now:
            @staticmethod
            def now() -> datetime:
                return world.started + timedelta(seconds=world.mono)

        class _Detect:
            default_input_device = staticmethod(lambda: 1)
            on_battery = staticmethod(lambda: world.battery)
            input_idle_seconds = staticmethod(lambda: world.mono - world.last_input)
            mic_in_use = staticmethod(lambda apps: False)

        class _Backlog:
            def __init__(self, cfg):
                self.spoke_at = world.mono

            def add(self, session_id):
                pass

            def step(self, recording, busy):
                if world.speaking and world.track or world.late_speech:
                    self.spoke_at = world.mono
                    world.late_speech = False
                return False

        class _Track:
            session_id, recording = "s", None

            def __init__(self):
                self.heard_at = world.mono

            def close(self):
                world.track = None
                world.log.append((world.phase, "close"))

        def _open(cfg):
            world.track = _Track()
            world.log.append((world.phase, "open"))
            return world.track

        class _Stop:
            def set(self):
                pass

            def is_set(self) -> bool:
                return world.phase == "終了"

            def wait(self, sec: float) -> None:
                if world.probe and world.phase not in world.probed:
                    world.probed[world.phase] = world.probe()
                world.mono += sec
                world._enter_due_phases()
                if world.typing:
                    world.last_input = world.mono
                if world.track:
                    world.track.heard_at = world.mono  # 音声は途切れず届いている

        monkeypatch.setattr(resident, "time", _Clock)
        monkeypatch.setattr(resident, "datetime", _Now)
        monkeypatch.setattr(resident, "detect", _Detect)
        monkeypatch.setattr(resident, "Backlog", _Backlog)
        monkeypatch.setattr(resident, "_open", _open)
        monkeypatch.setattr(resident.threading, "Event", _Stop)
        monkeypatch.setattr(resident.signal, "signal", lambda *_: None)

    def run(self, cfg: Config, phases: list[tuple[str, float, dict]]) -> list[tuple[str, str]]:
        """phases を順に流し、(場面, open|close) の列を返す。終わりに常駐が入力を閉じる分は含めない。"""
        self.phases, at = [], 0.0
        for name, minutes, change in [*phases, ("終了", 0, {})]:
            self.phases.append((at, name, change))
            at += minutes * 60
        self._enter_due_phases()
        resident.run(cfg)
        return [entry for entry in self.log if entry[0] != "終了"]

    def _enter_due_phases(self) -> None:
        while self.phases and self.phases[0][0] <= self.mono:
            _, self.phase, change = self.phases.pop(0)
            for key, value in change.items():
                value() if key == "do" else setattr(self, key, value)
            if self.typing:
                self.last_input = self.mono


def test_battery_closes_the_input_and_power_reopens_it(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True)
    world = _World(monkeypatch, "2026-01-05T14:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 10, {"battery": True}),
        ("給電復帰", 10, {"battery": False}),
        ("アイドル継続", 60, {"typing": False}),
        ("発話再開", 10, {"speaking": True}),
    ])

    assert log == [("給電", "open"), ("電池", "close"), ("給電復帰", "open")]


def test_battery_keeps_the_input_open_unless_the_setting_is_on(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path)  # listen_pause_on_battery は既定で無効
    world = _World(monkeypatch, "2026-01-05T14:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 10, {"battery": True}),
        ("給電復帰", 10, {"battery": False}),
    ])

    assert log == [("給電", "open")]


def test_power_back_at_night_stays_closed_while_the_idle_pause_holds(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T01:00:00")  # 既定の時間帯（0 時から 6 時）の中

    log = world.run(cfg, [
        ("電池", 40, {"battery": True}),  # 入力も発話も無いまま 30 分を超える
        ("給電復帰", 10, {"battery": False}),
        ("発話再開", 10, {"speaking": True}),  # 入力を閉じている間は発話が届かない
        ("キー入力", 5, {"typing": True}),
    ])

    assert log == [("キー入力", "open")]


def test_power_back_at_night_reopens_until_the_idle_pause_starts(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T01:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 10, {"battery": True, "typing": False}),
        ("給電復帰", 10, {"battery": False}),  # 入力も発話も無いのはまだ 20 分
        ("アイドル継続", 30, {}),
        ("発話再開", 10, {"speaking": True}),
    ])

    assert log == [("給電", "open"), ("電池", "close"), ("給電復帰", "open"), ("アイドル継続", "close")]


def test_speech_keeps_the_input_open_at_night_without_typing(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T01:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("発話", 60, {"typing": False, "speaking": True}),
    ])

    assert log == [("給電", "open")]


def test_power_back_at_night_reopens_when_the_pause_hours_end(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T05:00:00")

    log = world.run(cfg, [
        ("電池", 40, {"battery": True}),
        ("給電復帰", 20, {"battery": False}),  # 6 時に時間帯が終わる
        ("朝", 5, {}),
    ])

    assert log == [("朝", "open")]


def _status(monkeypatch) -> str | None:
    """scriba status の常時録音の行。出なければ None。"""
    monkeypatch.setattr(sys, "argv", ["scriba", "status"])
    out = io.StringIO()
    with redirect_stdout(out):
        cli.main()
    return next((line for line in out.getvalue().splitlines() if line.startswith("常時録音")), None)


def _dead_pid() -> int:
    """終わったプロセスの pid（落ちた常駐の代わり）。"""
    proc = subprocess.Popen([sys.executable, "-c", ""])
    proc.wait()
    return proc.pid


def _residents(monkeypatch, *pids: int) -> None:
    """pids のプロセスだけを、動いている常駐とみなす（生存確認と ps の結果を差し替える）。"""
    run = subprocess.run

    def ps(cmd, **kwargs):
        if cmd[:2] != ["ps", "-p"]:
            return run(cmd, **kwargs)
        return subprocess.CompletedProcess(cmd, 0, "python -m scriba listen run\n" if int(cmd[2]) in pids else "", "")

    monkeypatch.setattr(resident.recorder, "_alive", lambda pid: pid in pids)
    monkeypatch.setattr(resident.subprocess, "run", ps)


def _launched(monkeypatch, cfg: Config, pid: int) -> Path:
    """起動元が pid の常駐を起動し、listen.json に記録した状態にする。その常駐の印の場所を返す。

    pid がテスト自身なら、このテストのループで動かす常駐が、その起動 ID を受け取る。
    """
    launch = uuid.uuid4().hex
    resident._pid_file(cfg).write_text(json.dumps({"pid": pid, "id": launch}), encoding="utf-8")
    _residents(monkeypatch, pid)
    if pid == os.getpid():
        monkeypatch.setenv(resident.LAUNCH_ENV, launch)
    return resident._pause_file(cfg, pid, launch)


def test_status_ignores_the_mark_of_an_ended_resident_with_the_same_pid(tmp_path, monkeypatch):
    """電池で入力を閉じたまま落ちた常駐の pid を、給電中に起動した常駐が再利用する。"""
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path)
    _launched(monkeypatch, cfg, 4242).write_text("電池で動いています", encoding="utf-8")

    _launched(monkeypatch, cfg, 4242)  # 新しい常駐は、まだ印を何も書いていない

    assert _status(monkeypatch) == "常時録音: 動作中"


def test_starting_keeps_the_mark_of_a_resident_that_reused_an_ended_pid(tmp_path, monkeypatch):
    """起動時の掃除が落ちた常駐の終了を確かめた直後、消す前に、その pid を再利用した常駐が電池で入力を閉じる。"""
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path)
    crashed = _dead_pid()
    _launched(monkeypatch, cfg, crashed).write_text("電池で動いています", encoding="utf-8")
    reused = _launched(monkeypatch, cfg, crashed)
    ended, checked = resident._ended, []

    def reused_right_after_the_check(pid: int) -> bool:
        if pid != crashed:
            return ended(pid)
        if checked:
            return False  # pid を再利用した常駐が動いている
        checked.append(pid)
        reused.write_text("電池で動いています", encoding="utf-8")
        return True

    monkeypatch.setattr(resident, "_ended", reused_right_after_the_check)
    _World(monkeypatch, "2026-01-05T14:00:00").run(cfg, [("掃除する常駐", 1, {"typing": True})])

    assert checked
    assert _status(monkeypatch) == "常時録音: 一時停止中（電池で動いています）"


def test_status_reads_the_mark_of_the_resident_that_listen_on_started(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True)
    started = {}

    class _Proc:
        pid = os.getpid()  # このテストのループで動かす常駐

    def popen(cmd, env, **kwargs):
        started.update(env)
        return _Proc()

    monkeypatch.setattr(resident.subprocess, "Popen", popen)
    monkeypatch.setattr(resident, "notify", lambda *_: None)
    assert resident.enable(cfg)
    monkeypatch.setenv(resident.LAUNCH_ENV, started[resident.LAUNCH_ENV])
    _residents(monkeypatch, os.getpid())
    world = _World(monkeypatch, "2026-01-05T14:00:00")
    world.probe = lambda: _status(monkeypatch)

    world.run(cfg, [("給電", 1, {"typing": True}), ("電池", 1, {"battery": True})])

    assert world.probed == {"給電": "常時録音: 動作中", "電池": "常時録音: 一時停止中（電池で動いています）"}


def test_status_reads_no_mark_for_a_malformed_launch_id(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path)
    mark = _launched(monkeypatch, cfg, 4242)
    staged = mark.with_name(f"{mark.name}.tmp")
    staged.write_text("電池で動いています", encoding="utf-8")  # 書きかけの印
    launch = mark.name.rsplit(".", 1)[1]
    resident._pid_file(cfg).write_text(json.dumps({"pid": 4242, "id": f"{launch}.tmp"}), encoding="utf-8")

    assert _status(monkeypatch) == "常時録音: 動作中"


def test_status_keeps_the_reason_when_listen_off_follows_the_liveness_check(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path)
    _launched(monkeypatch, cfg, 4242).write_text("電池で動いています", encoding="utf-8")
    alive = resident.recorder._alive

    def off_right_after(pid: int) -> bool:
        resident._pid_file(cfg).unlink(missing_ok=True)  # listen off が listen.json を消す
        return alive(pid)

    monkeypatch.setattr(resident.recorder, "_alive", off_right_after)

    assert _status(monkeypatch) == "常時録音: 一時停止中（電池で動いています）"


@pytest.mark.xfail(
    strict=True,
    reason="既知の窓。起動前に listen.json を消せば塞がるが、listen on が重なると先の常駐の記録を消し、"
    "status にも listen off にも見えない常駐が残る。表示が一瞬ずれるほうを選んだ",
)
def test_status_shows_no_old_pause_while_listen_on_starts_a_resident_on_a_reused_pid(tmp_path, monkeypatch):
    """電池で入力を閉じたまま落ちた常駐の pid を、listen on が起動した新しい常駐が再利用する。"""
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path)
    _launched(monkeypatch, cfg, 4242).write_text("電池で動いています", encoding="utf-8")
    _residents(monkeypatch)  # 落ちた
    seen = []

    class _Proc:
        pid = 4242

    def popen(cmd, env, **kwargs):
        _residents(monkeypatch, 4242)  # 新しい常駐が pid を再利用して動き出す
        seen.append(_status(monkeypatch))  # listen.json を書き換える前
        return _Proc()

    monkeypatch.setattr(resident.subprocess, "Popen", popen)
    monkeypatch.setattr(resident, "notify", lambda *_: None)
    assert resident.enable(cfg)

    assert seen == [None]
    assert _status(monkeypatch) == "常時録音: 動作中"


def test_status_tells_when_the_input_is_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T05:00:00")
    world.probe = lambda: _status(monkeypatch)
    crashed = _launched(monkeypatch, cfg, _dead_pid())
    crashed.write_text("電池で動いています", encoding="utf-8")  # 前回の常駐が入力を閉じたまま落ちた
    _launched(monkeypatch, cfg, os.getpid())

    world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 10, {"battery": True, "typing": False}),
        ("給電復帰", 20, {"battery": False}),
        ("アイドル継続", 25, {}),  # 入力も発話も無いのが 30 分になったところから
        ("朝", 5, {}),
        ("電池のまま停止", 5, {"battery": True}),
    ])

    assert world.probed == {
        "給電": "常時録音: 動作中",
        "電池": "常時録音: 一時停止中（電池で動いています）",
        "給電復帰": "常時録音: 動作中",
        "アイドル継続": "常時録音: 一時停止中（入力も発話も 30 分ありません）",
        "朝": "常時録音: 動作中",
        "電池のまま停止": "常時録音: 一時停止中（電池で動いています）",
    }
    assert _status(monkeypatch) == "常時録音: 動作中"  # 止まった後に一時停止の印を残さない
    assert not crashed.exists()  # 落ちた常駐の印は次の起動で消す


def test_status_ignores_a_mark_when_no_resident_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    _launched(monkeypatch, Config(base_dir=tmp_path), 4242).write_text("電池で動いています", encoding="utf-8")  # 閉じたまま落ちた
    _residents(monkeypatch)

    assert _status(monkeypatch) is None


def test_status_treats_an_unreadable_mark_as_none(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    _launched(monkeypatch, Config(base_dir=tmp_path), 4242).write_bytes(b"\xff\xfe")

    assert _status(monkeypatch) == "常時録音: 動作中"
    assert "一時停止の印を読めません" in capsys.readouterr().err


def test_starting_keeps_the_marks_of_residents_still_running(tmp_path, monkeypatch):
    """listen on が重なると、後から起動した常駐の掃除が、先に入力を閉じた常駐の印より後に走る。"""
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    running = os.getppid()  # 動いているほかの常駐の代わり
    cfg = Config(base_dir=tmp_path)
    _launched(monkeypatch, cfg, running).write_text("電池で動いています", encoding="utf-8")

    _World(monkeypatch, "2026-01-05T14:00:00").run(cfg, [("後から起動した常駐", 1, {"typing": True})])

    assert _status(monkeypatch) == "常時録音: 一時停止中（電池で動いています）"


def test_starting_removes_only_pause_marks(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path)
    mark = _launched(monkeypatch, cfg, _dead_pid())
    mark.write_text("電池で動いています", encoding="utf-8")
    staged = mark.with_name(f"{mark.name}.tmp")  # 書きかけで落ちた
    staged.write_text("電池で動いています", encoding="utf-8")
    names = ("listen_paused.bak", f"{mark.name}.bak", "listen_paused.12a", f"{mark.name.rsplit('.', 1)[0]}.12a")
    unrelated = [tmp_path / name for name in names]
    for path in unrelated:
        path.write_text("x", encoding="utf-8")

    _World(monkeypatch, "2026-01-05T14:00:00").run(cfg, [("起動", 1, {"typing": True})])

    assert not mark.exists() and not staged.exists()
    assert all(path.exists() for path in unrelated)


def test_starting_keeps_marks_it_cannot_tell_have_ended(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path)
    crashed, launch = _dead_pid(), uuid.uuid4().hex
    names = [
        f"listen_paused.0{crashed}.{launch}",  # 先頭のゼロ
        "listen_paused." + str(crashed).translate(str.maketrans("0123456789", "０１２３４５６７８９")) + f".{launch}",  # 全角
        f"listen_paused.0.{launch}",
        f"listen_paused.99999999999999999999.{launch}",  # pid の範囲を超える
        f"listen_paused.1.{launch}",  # 他人（root）のプロセスで、生存を確かめる権限が無い
    ]
    for name in names:
        (tmp_path / name).write_text("電池で動いています", encoding="utf-8")

    _World(monkeypatch, "2026-01-05T14:00:00").run(cfg, [("起動", 1, {"typing": True})])

    assert [name for name in names if not (tmp_path / name).exists()] == []


def test_mark_is_not_written_through_a_link(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True)
    mark = _launched(monkeypatch, cfg, os.getpid())
    victim = tmp_path / "victim.txt"
    victim.write_text("触れてはいけない", encoding="utf-8")
    world = _World(monkeypatch, "2026-01-05T14:00:00")
    world.probe = lambda: _status(monkeypatch)
    plant = lambda: mark.with_name(f"{mark.name}.tmp").symlink_to(victim)  # noqa: E731

    world.run(cfg, [("給電", 1, {"typing": True}), ("書きかけがリンク", 1, {"do": plant}), ("電池", 1, {"battery": True})])

    assert victim.read_text(encoding="utf-8") == "触れてはいけない"
    assert world.probed["電池"] == "常時録音: 一時停止中（電池で動いています）"


def test_old_resident_ending_keeps_the_mark_of_the_new_one(tmp_path, monkeypatch):
    """off の直後に on すると、古い常駐は文字起こしを終えてから止まる。その前に新しい常駐が入力を閉じることがある。"""
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True)
    new = _launched(monkeypatch, cfg, os.getpid() + 1)  # listen.json は新しい常駐を指す

    _World(monkeypatch, "2026-01-05T14:00:00").run(cfg, [
        ("古い常駐", 1, {"typing": True}),
        ("新しい常駐が電池で入力を閉じる", 1, {"do": lambda: new.write_text("電池で動いています", encoding="utf-8")}),
    ])

    assert _status(monkeypatch) == "常時録音: 一時停止中（電池で動いています）"


def test_resident_keeps_opening_and_closing_when_the_mark_cannot_be_written(tmp_path, monkeypatch, capsys):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True)
    _launched(monkeypatch, cfg, os.getpid()).mkdir()  # 印を書けず、消せもしない
    world = _World(monkeypatch, "2026-01-05T14:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 5, {"battery": True}),
        ("給電復帰", 5, {"battery": False}),
    ])

    assert log == [("給電", "open"), ("電池", "close"), ("給電復帰", "open")]
    assert "一時停止の印" in capsys.readouterr().out  # 失敗はログに残す


def test_status_catches_up_when_removing_the_mark_fails_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True)
    _launched(monkeypatch, cfg, os.getpid())
    world = _World(monkeypatch, "2026-01-05T14:00:00")
    world.probe = lambda: _status(monkeypatch)
    unlink, failed = Path.unlink, []

    def unlink_fails_once(path, missing_ok=False):
        if world.phase == "給電復帰" and not failed:
            failed.append(path)
            raise PermissionError("模擬: 一度だけ消せない")
        return unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink_fails_once)
    world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 5, {"battery": True}),
        ("給電復帰", 5, {"battery": False}),
        ("給電継続", 5, {}),
    ])

    assert failed
    assert world.probed["給電継続"] == "常時録音: 動作中"  # 次の周回で消し直す
    assert "一時停止の印" in capsys.readouterr().out


def test_old_resident_closing_the_input_keeps_the_mark_of_the_new_one(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIBA_HOME", str(tmp_path))
    cfg = Config(base_dir=tmp_path, listen_pause_idle_min=30)
    new = _launched(monkeypatch, cfg, os.getpid() + 1)
    world = _World(monkeypatch, "2026-01-05T01:00:00")
    world.probe = lambda: _status(monkeypatch)

    world.run(cfg, [
        ("古い常駐", 1, {}),
        ("新しい常駐が電池で入力を閉じる", 30, {"do": lambda: new.write_text("電池で動いています", encoding="utf-8")}),
        ("古い常駐が夜間休止", 1, {}),  # 止まる前の古い常駐も印を書く
    ])

    assert world.probed["古い常駐が夜間休止"] == "常時録音: 一時停止中（電池で動いています）"


def test_speech_found_in_the_last_chunk_ends_the_night_pause(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T01:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("アイドル継続", 35, {"typing": False}),
        ("直前のチャンクに発話", 5, {"late_speech": True}),  # 入力を閉じた後で、閉じる前の発話が見つかる
    ])

    assert log == [("給電", "open"), ("アイドル継続", "close"), ("直前のチャンクに発話", "open")]


def test_speech_found_in_the_last_chunk_keeps_the_battery_pause(tmp_path, monkeypatch):
    cfg = Config(base_dir=tmp_path, listen_pause_on_battery=True, listen_pause_idle_min=30)
    world = _World(monkeypatch, "2026-01-05T01:00:00")

    log = world.run(cfg, [
        ("給電", 5, {"typing": True}),
        ("電池", 5, {"battery": True}),
        ("直前のチャンクに発話", 5, {"late_speech": True}),
    ])

    assert log == [("給電", "open"), ("電池", "close")]
