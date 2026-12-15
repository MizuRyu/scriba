"""Google カレンダーの予定を公式の gwscli（Google Workspace CLI）で読み、イベント形式に変換する。

呼ぶのは読み取り専用の `gwscli calendar list_events` だけ。認証とアカウントの選択は gwscli に任せる。
"""

import json
import subprocess
import sys
from datetime import datetime, time, timedelta, timezone

_COMMAND = "gwscli"
# scriba start は照合を終えてから state.json を書く。gwscli が応答しなくても start を長く止めない
_TIMEOUT_SEC = 15
# 会議の種類だけを取る。不在・集中時間・勤務場所は録音と照合させない
_EVENT_TYPES = ("DEFAULT", "FROM_GMAIL")
_PAGE_SIZE = 250
# nextPageToken が尽きない応答で止まらないための上限（1 日に 250 × 4 件の予定は想定しない）
_MAX_PAGES = 4
_UTC_FORMAT = "%Y-%m-%dT%H:%M:%S"


def load(calendar_id: str, around: datetime) -> list[dict]:
    day = around.astimezone().date()
    start = datetime.combine(day, time.min).astimezone()
    try:
        items = _fetch(calendar_id, start, start + timedelta(days=1))
        events = [_to_event(item) for item in items if _is_meeting(item)]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"警告: gwscli で予定を読めませんでした: {e}", file=sys.stderr)
        return []
    return sorted(events, key=lambda e: e["start"])


def _fetch(calendar_id: str, start: datetime, end: datetime) -> list[dict]:
    # 時刻にはオフセットを付ける。付けないと gwscli は Google アカウント側のタイムゾーンで解釈する
    base = [_COMMAND, "calendar", "list_events", "--startTime", start.isoformat(), "--endTime", end.isoformat(),
            "--orderBy", "startTime", "--pageSize", str(_PAGE_SIZE)]
    for t in _EVENT_TYPES:
        base += ["--eventType", t]
    if calendar_id:
        base += ["--calendarId", calendar_id]
    items: list[dict] = []
    token = None
    for _ in range(_MAX_PAGES):
        args = base + (["--pageToken", token] if token else [])
        try:
            # 外部の人の予定に当たると gwscli は許可を標準入力で待つ。入力を閉じ、待たずに失敗させる
            r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_TIMEOUT_SEC)
        except FileNotFoundError:
            raise OSError(f"{_COMMAND} が見つかりません（PATH を確認）") from None
        if r.returncode != 0:
            raise OSError(_error_line(r.stderr) or f"{_COMMAND} が終了コード {r.returncode} で失敗")
        page = json.loads(r.stdout)
        if not isinstance(page, dict) or not isinstance(page.get("events", []), list):
            raise ValueError("イベント一覧の形ではない出力")
        items.extend(page.get("events", []))
        token = page.get("nextPageToken")
        if not token:
            break
    return items


def _error_line(stderr: str) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    # gwscli は失敗の理由を Error: の行に書き、その後ろに使い方の説明を続ける
    reason = next((line for line in lines if line.startswith("Error:")), lines[-1] if lines else "")
    if "no valid cached token" in reason:
        reason += f'（{_COMMAND} auth login "calendar list_events" で認証する）'
    return reason


def _self_response(item: dict) -> str:
    me = next((a for a in item.get("attendees", []) if a.get("self")), {})
    return me.get("responseStatus", "")


def _is_meeting(item: dict) -> bool:
    if item.get("status") == "cancelled":
        return False
    if "dateTime" not in item.get("start", {}):  # 終日の予定
        return False
    return _self_response(item) != "declined"


def _to_event(item: dict) -> dict:
    if item.get("availability") == "AVAILABILITY_FREE":
        show_as = "free"
    elif item.get("status") == "tentative" or _self_response(item) == "tentative":
        show_as = "tentative"
    else:
        show_as = "busy"
    conference = item.get("conferenceData", {}).get("videoEntryPoint", {}).get("uri", "")
    return {
        "id": item["id"],
        "subject": item.get("summary", ""),
        "start": _utc(item["start"]["dateTime"]),
        "end": _utc(item["end"]["dateTime"]),
        "organizer": item.get("organizer", {}).get("email", ""),
        "showAs": show_as,
        # conferenceUrl は gwscli のスキーマで非推奨。古い出力のために残す
        "joinUrl": conference or item.get("conferenceUrl", ""),
    }


def _utc(s: str) -> str:
    dt = datetime.fromisoformat(s)
    aware = dt if dt.tzinfo else dt.astimezone()
    return aware.astimezone(timezone.utc).strftime(_UTC_FORMAT)
