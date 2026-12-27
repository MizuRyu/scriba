# 02 Architecture

## コンポーネント構成

```
┌─────────────────────────────────────────────────┐
│  Raycast Script Command                         │
│  (録音 ON/OFF トグル)                             │
└──────────────┬──────────────────────────────────┘
               │ 呼び出し
               ▼
┌─────────────────────────────────────────────────┐
│  scriba CLI                                 │
│  ┌─────────┐ ┌──────────┐ ┌──────────────────┐  │
│  │ start   │ │ stop     │ │ status / config  │  │
│  └────┬────┘ └────┬─────┘ └──────────────────┘  │
│       │           │                              │
│       ▼           ▼                              │
│  ┌─────────────────────────────────────────┐     │
│  │  Audio Guard (start/stop時)              │     │
│  │  - 出力デバイスの検証・自動切替             │     │
│  │  - 入力デバイスの検証（BlackHole誤設定検知） │     │
│  │  - stop時に元の出力へ復元                  │     │
│  └──────────────┬──────────────────────────┘     │
│                 │                                │
│                 ▼                                │
│  ┌─────────────────────────────────────────┐     │
│  │  Recording Manager                      │     │
│  │  - sounddevice録音プロセス管理            │     │
│  │    （2トラック同時録音、PortAudio経由）     │     │
│  │  - state.jsonで状態管理                   │     │
│  │  - チャンクファイル出力（system_*/mic_*）   │     │
│  └──────────────┬──────────────────────────┘     │
│                 │ チャンク完成通知                  │
│                 ▼                                │
│  ┌─────────────────────────────────────────┐     │
│  │  Transcription Worker                   │     │
│  │  - 新規チャンク検出（ポーリング）           │     │
│  │  - 辞書読込 → 認識ヒント生成         │     │
│  │  - Haas / mlx-whisper（2トラック個別）    │     │
│  │  - タイムスタンプで話者ラベル付きマージ      │     │
│  │  - 置換辞書の適用                          │     │
│  │  - パフォーマンスログ出力（JSONL）          │     │
│  └──────────────┬──────────────────────────┘     │
│                 │                                │
│                 ▼                                │
│  ┌─────────────────────────────────────────┐     │
│  │  Output                                 │     │
│  │  - transcripts/{session}/*.txt           │     │
│  │  - transcripts/{session}/combined.txt    │     │
│  │  - logs/{session}.jsonl                  │     │
│  └─────────────────────────────────────────┘     │
└─────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────┐
│  HTML Viewer (静的HTML)                          │
│  - 文字起こし結果の閲覧                           │
│  - パフォーマンスグラフ                            │
│  - ファイルを直接開く（localhost不要）              │
└─────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────┐
│  Housekeeping (cron or launchd)                  │
│  - N日以上前の録音ファイル自動削除                  │
└─────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────┐
│  Listen Resident (scriba listen on)              │
│  - 上の録音とは独立に動く常駐プロセス               │
│  - OS の既定の入力を mic トラックとして録り続ける    │
│  - 完成チャンクを発話検出 → 発話があれば文字起こし   │
│  - 発話の無い音声とセッションを削除                 │
│  - {base_dir}/listen/ に出力（state.json を使わない）│
└─────────────────────────────────────────────────┘
```

## 外部文字起こし

`external` では Audio Guard と文字起こしワーカーを起動しない。外部文字起こしの取得・形式変換は scriba の外で行う。[ADR-010](../adr/010-external-transcript-import.md)

1. `start` は `record --no-audio` を起動する。`capture_screen = true` の場合、Swift が待機プロセスの PID を監視する。
2. `stop` は待機プロセスを停止し、画面取得の終了後に Apple Vision で画面索引を作成する。
3. `import` は外部文字起こしを検証し、入力と時刻差を `transcripts/external.json` に原子的に保存する。`meta.json` の `external` に `source`・`source_id`・`imported_at`・`offset_sec` を記録する。
4. `merge_session` が combined を生成し、既存の予定照合・frontmatter・転送処理を利用する。画面索引の時刻補正は転送時のコピーに限定する。

## 状態管理

- 録音プロセス・ワーカーの PID と切り替え前の出力デバイスを `{base_dir}/state.json` に保存
- `external` は `record_pid` に待機プロセスの PID を保存し、`worker_pid`・`prev_output` は null。`meta.json` の `mode`・`model` は `external`、`tracks` は空配列
- 会議画面の取得を開始した場合だけ `screen_pid` を追加する。Swift の常駐プロセスが録音 PID の終了を監視する
- 録音中かどうかは state.json の有無 + 録音プロセスの生存確認で判定
- セッション = 1回のstart〜stopを1セッションとして管理
- 常時録音（listen）は state.json を使わない。常駐プロセスの PID と起動 ID を `{base_dir}/listen.json` に持ち、セッションは `{base_dir}/listen/` に置く（[ADR-007](../adr/007-listen-resident.md)）

## ディレクトリ構成

```
{base_dir}/                          # 設定で指定可能
├── config.toml                      # 設定ファイル
├── dict.yaml                        # 辞書（initial-prompt用語 + 置換パターン）
├── sessions/
│   └── {session_id}/                # e.g. 20260629-143000
│       ├── chunks/
│       │   ├── system_000.wav       # 相手の声（BlackHole 2ch。旧名 teams_000.wav）
│       │   ├── mic_000.wav          # 自分の声（外部マイク）
│       │   └── ...
│       ├── screens/                 # 任意。JPEG 原本、events.jsonl、停止後の ocr.json
│       ├── transcripts/
│       │   ├── system_000.json
│       │   ├── mic_000.json / mic_000.vad.json
│       │   ├── external.json        # 外部文字起こしと時刻差
│       │   └── yymmdd_hhmm[_会議名].txt  # combined。時刻順の本文
│       └── meta.json                # セッション情報
├── listen/
│   └── {session_id}/                # 常時録音。構成は sessions/ と同じで、mic トラックだけを持つ
├── logs/
│   ├── performance.jsonl            # 全セッション共通
│   └── listen.log                   # 常時録音の常駐プロセスのログ
├── listen.json                      # 常時録音の常駐プロセスの PID と起動 ID
└── state.json                       # 会議の録音中の状態
```

## 実装言語

Python 3.11+。依存は uv が管理する。録音、ワーカー、自動録音、常時録音は別プロセス。ビューアは Python 標準ライブラリの HTTP サーバーと HTML / CSS / JavaScript を使う。

画面取得と文字認識には同梱の Swift 6 ソースを使う。利用時に Apple Silicon・macOS 14.2 向けにコンパイルし、ソースの SHA-256 ごとに `{base_dir}/bin/` へキャッシュする。

## モデルの実行

Haas と Silero VAD は speech.cpp の別プロセスで呼ぶ。実行ファイルは `{base_dir}/models/speech-0.14.0/`、重みは speech.cpp のキャッシュに置く。従来の Whisper を指定した場合は `uvx` / `uv run --with` を使う。モデルを常駐させない判断は [ADR-003](../adr/003-heavy-deps-in-subprocess.md)、Haas の取得と発話区間の扱いは [ADR-006](../adr/006-haas-default.md)。
