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
# 1 日に 250 × 4 件を超える予定は想定しない。超えたら取りきれないので失敗として扱う
_MAX_PAGES = 4
_UTC_FORMAT = "%Y-%m-%dT%H:%M:%S"


def load(calendar_id: str, around: datetime) -> list[dict]:
    day = around.astimezone().date()
    # 終わりは翌日の 0 時から求める。開始のオフセットに 24 時間を足すと夏時間の切り替え日にずれる
    start = datetime.combine(day, time.min).astimezone()
    end = datetime.combine(day + timedelta(days=1), time.min).astimezone()
    try:
        items = _fetch(calendar_id, start, end)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        print(f"警告: gwscli で予定を読めませんでした: {e}", file=sys.stderr)
        return []
    events = []
    for item in items:
        try:
            if _is_meeting(item):
                events.append(_to_event(item))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as e:
            print(f"警告: gwscli の予定を 1 件読み飛ばしました: {e!r}", file=sys.stderr)
    return sorted(events, key=lambda e: e["start"])


def _fetch(calendar_id: str, start: datetime, end: datetime) -> list:
    # 時刻にはオフセットを付ける。付けないと gwscli は Google アカウント側のタイムゾーンで解釈する
    base = [_COMMAND, "calendar", "list_events", "--startTime", start.isoformat(), "--endTime", end.isoformat(),
            "--orderBy", "startTime", "--pageSize", str(_PAGE_SIZE)]
    for t in _EVENT_TYPES:
        base += ["--eventType", t]
    if calendar_id:
        base += ["--calendarId", calendar_id]
    items: list = []
    token = None
    seen: set[str] = set()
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
        items.extend(_events_of(page))
        token = page.get("nextPageToken")
        if "nextPageToken" in page and not isinstance(token, str):
            raise ValueError("イベント一覧の形ではない出力")
        if not token:
            return items
        if token in seen:
            raise ValueError("同じページを繰り返し返しました")
        seen.add(token)
    raise ValueError(f"予定が {_MAX_PAGES} ページを超え、取りきれません")


def _events_of(page) -> list:
    if not isinstance(page, dict):
        raise ValueError("イベント一覧の形ではない出力")
    # 予定の無い日は events を省いた応答になりうる。カレンダーの timeZone があれば一覧の応答とみなす
    has_time_zone = isinstance(page.get("timeZone"), str) and page["timeZone"] != ""
    events = page.get("events", [] if has_time_zone else None)
    if not isinstance(events, list):
        raise ValueError("イベント一覧の形ではない出力")
    return events


def _error_line(stderr: str) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    # gwscli は失敗の理由を Error: の行に書き、その後ろに使い方の説明を続ける
    reason = next((line for line in lines if line.startswith("Error:")), lines[-1] if lines else "")
    if "no valid cached token" in reason:
        reason += f'（{_COMMAND} auth login "calendar list_events" で認証する）'
    return reason


def _text(value) -> str:
    return value if isinstance(value, str) else ""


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
    if not isinstance(item["id"], str):
        raise TypeError(f"id が文字列ではない: {item['id']!r}")
    if item.get("availability") == "AVAILABILITY_FREE":
        show_as = "free"
    elif item.get("status") == "tentative" or _self_response(item) == "tentative":
        show_as = "tentative"
    else:
        show_as = "busy"
    conference = _text(item.get("conferenceData", {}).get("videoEntryPoint", {}).get("uri"))
    return {
        "id": item["id"],
        "subject": _text(item.get("summary")),
        "start": _utc(item["start"]["dateTime"]),
        "end": _utc(item["end"]["dateTime"]),
        "organizer": _text(item.get("organizer", {}).get("email")),
        "showAs": show_as,
        # conferenceUrl は gwscli のスキーマで非推奨。古い出力のために残す
        "joinUrl": conference or _text(item.get("conferenceUrl")),
    }


def _utc(s: str) -> str:
    dt = datetime.fromisoformat(s)
    aware = dt if dt.tzinfo else dt.astimezone()
    return aware.astimezone(timezone.utc).strftime(_UTC_FORMAT)
