"""Haas と Cohere Transcribe のローカル認識。speech.cpp の固定版を検証して別プロセスで呼ぶ。"""

import hashlib
import json
import os
import platform
import subprocess
import tempfile
import urllib.request
import wave
import zipfile
from pathlib import Path

VERSION = "0.14.0"
RUNTIME_URL = (
    f"https://github.com/nyosegawa/speech.cpp/releases/download/v{VERSION}/"
    f"speech-{VERSION}-macos-arm64-metal.zip"
)
ARCHIVE_SHA256 = "b1b75241d7a925b65568080520bf488e3c2664afb475ee92a6d1af0ed5c16a88"
RUNTIME_FILES = {
    "speech": "f62cd915392e57017a4155a9786c11b486a8f66a23c4c9398045ac79c9c35605",
    "libspeech.4.dylib": "5dfbcfe18c87154934213d65d8c1a5cb11b7a6e5c596e25c100f1bdc25d8454b",
}


class HaasError(Exception):
    pass


def _matches(path: Path, expected: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == expected


def prepare(base_dir: Path) -> Path:
    """実行ファイルと共有ライブラリを取得し、SHA256 が一致したものだけ返す。"""
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise HaasError("Haas は Apple Silicon の macOS で実行してください")
    root = base_dir / "models" / f"speech-{VERSION}"
    root.mkdir(parents=True, exist_ok=True)
    if all(_matches(root / name, sha) for name, sha in RUNTIME_FILES.items()):
        return root / "speech"

    try:
        with tempfile.TemporaryDirectory(dir=root) as staging:
            stage = Path(staging)
            archive = stage / "runtime.zip"
            with urllib.request.urlopen(RUNTIME_URL, timeout=60) as response, archive.open("wb") as out:
                while block := response.read(1024 * 1024):
                    out.write(block)
            if not _matches(archive, ARCHIVE_SHA256):
                raise HaasError("speech.cpp の配布物の SHA256 が一致しません")
            with zipfile.ZipFile(archive) as bundle:
                for name, sha in RUNTIME_FILES.items():
                    member = next(p for p in bundle.namelist() if p.split("/")[-1] == name)
                    target = stage / name
                    target.write_bytes(bundle.read(member))
                    if not _matches(target, sha):
                        raise HaasError(f"speech.cpp の {name} の SHA256 が一致しません")
            for name in RUNTIME_FILES:
                (stage / name).chmod(0o700 if name == "speech" else 0o600)
                os.replace(stage / name, root / name)
    except (OSError, ValueError, zipfile.BadZipFile, StopIteration) as e:
        raise HaasError("speech.cpp を準備できませんでした。接続と保存先を確認してください") from e
    return root / "speech"


def recognizes(model: str) -> bool:
    """speech.cpp で認識するモデルか。それ以外の名前は従来の mlx-whisper に渡す。"""
    return model.startswith(("haas-", "cohere-transcribe-"))


def takes_keywords(model: str) -> bool:
    # Cohere は keywords を渡すと要求ごと拒否する。表記は辞書の置換でそろえる。
    return model.startswith("haas-")


def _run(base_dir: Path, *args: str, timeout: int = 900) -> str:
    executable = prepare(base_dir)
    try:
        result = subprocess.run(
            [str(executable), *args], capture_output=True, text=True, check=True, timeout=timeout,
        )
    except subprocess.CalledProcessError as e:
        # 3 は上限で止めた認識があったことを示し、全ファイルの結果は書かれている。扱いは stop で決める。
        if e.returncode == 3:
            return e.stdout
        raise HaasError("Haas の処理に失敗しました。scriba setup-model と設定を確認してください") from e
    except (OSError, subprocess.SubprocessError) as e:
        # 上流の stderr に発話が混ざっても、通常の診断には出さない。
        raise HaasError("Haas の処理に失敗しました。scriba setup-model と設定を確認してください") from e
    return result.stdout


def setup(base_dir: Path, model: str) -> None:
    """speech.cpp のカタログが固定した重みを取得・検証する。"""
    # Cohere 2B は約1.2 GB ある。止まった取得は次回に続きから再開される。
    _run(base_dir, "pull", model, "silero-vad", timeout=3600)


def speech_intervals(base_dir: Path, wav: Path) -> list[list[float]]:
    raw = _run(
        base_dir, "vad", "silero-vad", "--format", "json",
        "--threshold", "0.35", "--speech-pad-ms", "200", "--min-speech-duration-ms", "100", str(wav),
    )
    try:
        return [[r["start"], r["end"]] for r in json.loads(raw)["regions"]]
    except (ValueError, TypeError, KeyError) as e:
        raise HaasError("Haas の発話検出結果が不正です") from e


def _complete(result: dict) -> str:
    if result["stop"] != "complete" or not isinstance(result["text"], str):
        raise ValueError("incomplete recognition")
    return result["text"]


def _join(texts, language: str) -> str:
    # speech.cpp の区間の連結と同じく、日本語と中国語は空白なしで、それ以外は空白でつなぐ。
    return ("" if language in ("ja", "zh") else " ").join(texts)


def _halves(base_dir: Path, asr: list[str], language: str, wav: Path) -> str:
    """上限まで書いた区間を二分して 1 回だけ認識し直す。同じ音声は同じ反復をたどるため。"""
    with wave.open(str(wav), "rb") as source:
        params = source.getparams()
        frames = source.readframes(params.nframes)
    width = params.sampwidth * params.nchannels
    middle = len(frames) // width // 2 * width
    parts = []
    for i, body in enumerate((frames[:middle], frames[middle:])):
        part = wav.with_name(f"{wav.stem}-{i}.wav")
        with wave.open(str(part), "wb") as out:
            out.setparams(params)
            out.writeframes(body)
        parts.append(str(part))
    lines = _run(base_dir, *asr, *parts).splitlines()
    if len(lines) != len(parts):
        raise ValueError("missing recognition results")
    return _join((_complete(json.loads(line)) for line in lines), language)


def _by_regions(base_dir: Path, model: str, language: str, wav: Path, words: list[str]) -> dict:
    # 発話区間ごとに認識し、区間の時刻を保持する。speech.cpp は keywords と timestamps を併用できず、
    # Cohere は区間が 1 つでも時刻を付けられないとファイル全体の時刻を捨てるため。
    with tempfile.TemporaryDirectory(dir=base_dir) as staging:
        raw = _run(
            base_dir, "vad", "silero-vad", "--format", "json", "--split", staging,
            "--threshold", "0.35", "--speech-pad-ms", "200", "--min-speech-duration-ms", "100",
            "--min-silence-duration-ms", "500", "--max-speech-duration-s", "12", str(wav),
        )
        regions = json.loads(raw)["regions"]
        files = sorted(Path(staging).glob("*.wav"))
        if len(files) != len(regions):
            raise ValueError("missing speech regions")
        asr = ["asr", model, "--language", language, "--format", "json", "--threads", "4"]
        if words:
            asr += ["--keywords", "\n".join(words)]
        segments = []
        if files:
            results = _run(base_dir, *asr, *map(str, files)).splitlines()
            if len(results) != len(regions):
                raise ValueError("missing recognition results")
            for region, file, line in zip(regions, files, results):
                result = json.loads(line)
                limited = result["stop"] == "model_limit"
                text = _halves(base_dir, asr, language, file) if limited else _complete(result)
                segments.append({"start": region["start"], "end": region["end"], "text": text})
        return {"stop": "complete", "text": _join((s["text"] for s in segments), language), "segments": segments}


def transcribe(base_dir: Path, model: str, language: str, wav: Path, words: list[str]) -> dict:
    args = [
        "asr", model, "--language", language, "--format", "json", "--timestamps",
        "--vad", "silero-vad", "--threads", "4",
        "--threshold", "0.35", "--speech-pad-ms", "200", "--min-speech-duration-ms", "100",
        "--max-speech-duration-s", "12",
    ]
    try:
        by_regions = bool(words)
        if not by_regions:
            data = json.loads(_run(base_dir, *args, str(wav)))
            # 区間が 1 つでも上限に達するとファイル全体の stop が model_limit になり、
            # 時刻を付けられない区間が 1 つでもあると全時刻が捨てられる。区間ごとに認識し直す。
            by_regions = data.get("stop") == "model_limit" or "untimed" in data
        if by_regions:
            data = _by_regions(base_dir, model, language, wav, words)
        if data.get("stop") != "complete" or not isinstance(data.get("text"), str):
            raise ValueError("incomplete recognition")
        segments = data.get("segments")
        if not isinstance(segments, list) or (data["text"].strip() and not segments):
            raise ValueError("missing timestamps")
        for seg in segments:
            if not (0 <= seg["start"] <= seg["end"] and isinstance(seg["text"], str)):
                raise ValueError("invalid segment")
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise HaasError("Haas の結果が不正です。音声を残したまま処理を中止しました") from e
    return {
        "text": data["text"], "segments": segments, "language": language, "model": model,
        "timestamp_source": "vad" if by_regions else "asr",
    }
