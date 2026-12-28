# 使い方

## 前提

- macOS 14.2 以降 / Apple Silicon
- [uv](https://docs.astral.sh/uv/)（文字起こしと VAD を別プロセスで呼ぶのに使う）
- 音声を録音する場合は [BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole)、[switchaudio-osx](https://github.com/deweller/switchaudio-osx)、ffmpeg

## セットアップ

外部文字起こしだけを利用する場合は `uv tool install --editable .` を実行し、[外部文字起こしを取り込む](#外部文字起こしを取り込む) へ進む。下記の音声設定とモデルの準備は不要。

```bash
brew install blackhole-2ch switchaudio-osx ffmpeg
uv tool install --editable .
scriba setup-model
```

1. **Audio MIDI 設定で複数出力装置を作る。** メンバーは BlackHole 2ch とヘッドフォン。日本語の macOS では「複数出力装置」、英語では "Multi-Output Device" という名前になる。名前が違うときは `multi_output_device` に設定する
2. **会議アプリのスピーカーを複数出力装置にする。** Teams なら「設定 > デバイス > スピーカー」。会議アプリはシステム既定ではなくアプリ内で選んだデバイスへ出力するため、ここが物理デバイスのままだと相手の声が BlackHole に届かない
3. 録音中だけ、scriba が OS の出力を複数出力装置へ切り替え、停止時に元へ戻す（イヤフォンの抜き差しに OS が追従できるように、普段は物理デバイスのままにしておく）

Haas と発話検出用の Silero VAD は端末内で動く。`setup-model` は固定版 speech.cpp と `model` の重み（Haas は約353 MB、Cohere 2B は約1.22 GB、Nano は約267 MB）を取得・検証する。初回の文字起こしでも自動取得する。ffmpeg は従来の mlx-whisper に必要で、録音開始時にも存在を確認する。

## コマンド

```bash
scriba start                      # 録音開始（live: 逐次文字起こし）
scriba start --mode record-only   # 録音のみ（stop後にまとめて文字起こし）
scriba start --mode external      # 音声を録音せずセッションを開始
scriba status                     # 状態確認（自動録音の有効/無効、未転送の件数も出す）
scriba mode [live|external|toggle] # 既定の録音モードを確認・切替（toggle は external⇄live）
scriba stop                       # 停止（残チャンクの文字起こしを待って完了通知）

scriba setup-model                # Haas の実行ファイルと重みを事前に準備
scriba transcribe <session-id>    # 未処理チャンクの一括文字起こし
scriba transcribe --all
scriba import <session-id|latest> [file] [--project <案件>]           # 外部文字起こしを取り込む
scriba merge <session-id> [--until <分>] [--track system|mic|both]   # combined を作り直す
scriba title <session-id|latest> <会議名>                             # 会議名を後から付ける
scriba enrich <session-id|latest>                                    # 予定との照合をやり直す
scriba export [<session-id>] [--project <案件>]                       # transcript を転送する

scriba view                       # HTMLビューアを生成して開く（静的）
scriba view --serve               # HTTPサーバー配信（5秒自動更新、Discard、辞書・Enrich 編集）
scriba discard [<session-id>]     # セッションを破棄（録音中なら中止して破棄、IDなしなら最新）
scriba dict show | validate       # 辞書の確認（Whisper の initial-prompt は上限224トークン）
scriba cleanup                    # 保持期間を超えた会議のWAVを削除（start時にも自動実行）
scriba watch on | off | toggle    # 自動録音
scriba listen on | off | toggle   # 常時録音
```

`uv tool install` していなければ `uv run scriba` で呼べる。

## 自分の声も録る（2 トラック）

`capture_mic = true` にすると、マイクを併録して `[自分]` / `[相手]` のラベルで分ける。ヘッドフォンを使うこと（スピーカーだとマイクに相手の声が入る）。mic トラックは Silero VAD で発話区間を求め、区間外の幻聴を捨てる。

自分が一言も話さなかった会議では、`scriba merge <id> --track system` かビューアの「相手のみ」で mic トラックを外せる。

## 会議画面も保存する

`config.toml` の先頭で `capture_screen = true` を指定すると、手動・自動の会議録音中だけ、変化後に安定した画面を JPEG で保存する。既定は無効。常時録音では取得しない。

- 参加者の同意と資料の保存・転送範囲を確認し、起動元アプリに macOS の画面収録を許可する。初回と同梱ソースの変更時は Swift 6 の `swiftc` が必要。画面取得に失敗しても録音は継続する。権限不足などの診断はセッションの `screen.log` に残る。
- Teams と Zoom のデスクトップ版、Chrome・Edge・ego lite の Teams と Google Meet に対応。現在の Space にある会議ウィンドウのうち、初回検出時に最大のものを選ぶ。別タブへの切り替え、最小化、別 Space への移動中は対象外。判定にはウィンドウ名を使うため、誤判定や短時間の表示の見逃しがあり得る。
- **保存対象はウィンドウ全体**。参加者の映像や名前、会議内のチャットも含み得る。停止後に Apple Vision で文字を認識し、資料と推定した画像だけを転送する。分類は推定のため、カメラ映像や操作画面が転送対象に入る可能性がある。
- 新しい録音と重なった場合は文字認識と転送を延期する。録音終了後の `scriba export <id> --project <案件>` で再試行できる。原本は不採用分も含めて保持する。`cleanup_target = "all"` の場合だけ、保持期間後にセッションごと削除する。

## 外部文字起こしを取り込む

会議中は scriba で画面だけを取得し、終了後に別のツールで作成した文字起こしを取り込める。音声の録音・出力デバイスの切り替え・無音による自動停止は行わない。常時録音は独立して動作する。

1. 画面を保存する場合は[会議画面の設定](#会議画面も保存する)を確認し、`config.toml` の先頭に `capture_screen = true` を指定する。既定のままでは画面も取得しない。
2. 会議開始時に `scriba start --mode external` を実行する。毎回使用する場合は `mode = "external"` を設定する。
3. 会議終了時に `scriba stop` を実行する。画面の文字認識を実行し、外部文字起こしの取り込みを待つ。**既定では 60 秒未満のセッションを破棄する**。短時間でも保存する場合は開始前に `min_keep_sec = 0` を設定する。
4. 外部文字起こしを次の形式の UTF-8 JSON に変換し、`scriba import latest meeting.json` で取り込む。別の会議を開始済みなら `latest` の位置に対象のセッション ID を指定する。

```json
{
  "source": "demo",
  "source_id": "meeting-1",
  "started_at": "2026-12-01T09:00:00+09:00",
  "title": "定例",
  "organizer": "host@acme.example",
  "segments": [
    {"start": 1.5, "end": 3, "speaker": "司会", "text": "開始します。"},
    {"start": 4, "speaker": "参加者", "text": "はい。"}
  ]
}
```

- `source`・`source_id` は取得元と文字起こしの ID を表す空でない文字列。`segments` は 1 件以上の配列で、各発話に開始秒 `start` と文字列 `text` が必要。秒数は 0 以上の数値とし、空白以外の発話を 1 件以上含める。`end`・`speaker` は任意。
- `started_at` は外部文字起こしの経過 0 秒に対応する ISO 8601 日時。`Z` と時差指定に対応し、時差なしは Mac の現地時刻、項目省略時は画面と同時に開始したものとして扱う。先に開始した側を 0 秒として本文と転送先の画面索引をそろえる。
- `title`・`organizer` は任意。予定が特定できない場合は既存の会議名を優先し、未設定なら入力の会議名を使う。本文は `scriba view` で閲覧でき、`scriba merge <session-id>` で置換辞書を再適用できる。音声チャンクの認識結果がある場合はそちらを優先する。
- ファイル名を省略するか `-` を指定すると標準入力を読む。例として `scriba import latest - --project demo < meeting.json` は転送先の案件も指定する。転送には `export_dir` が必要。タイムアウト時は自動転送しない。転送済みのファイルは再取り込みで上書きしない。

## 自動録音

```bash
scriba watch on
```

会議アプリがマイクを使い始めて約 4 秒で録音を始め、使わなくなって約 10 秒で止める。

- 会議アプリは `meeting_apps`（bundle id の接頭辞）で指定する。既定は Teams（`com.microsoft.teams`）。Zoom を足すなら `["com.microsoft.teams", "us.zoom.xos"]`
- 参加前の待機画面でもアプリはマイクを開くので録音が始まる。`min_keep_sec`（既定 60 秒）未満で終わった録音は破棄する
- 会議中に手で止めた録音は、その会議では再開しない
- **マイクの許可を持つアプリ（Raycast など）から有効にする。** 録音プロセスはマイクの許可を起動元から受け継ぐ。許可のないターミナルから起動すると無音で録れることがある
- 再起動・ログアウトで常駐プロセスは止まる
- ログ: `{base_dir}/logs/watch.log`。止まると `watch 終了: 時刻` を出す。その後にトレースバックが無ければ、無効化・再起動・ログアウトで止まった

## 常時録音

```bash
scriba listen on     # 始める
scriba listen off    # 止める
```

会議の外で話したことを残すための機能。OS の既定の入力を録り続け、発話のある部分だけを文字にして `{base_dir}/listen/` に残す。会議の録音や自動録音と同時に使える。

### 残るもの

- 本文は、時計の 1 時間ごとに 1 つのファイル（`listen/{session_id}/transcripts/yymmdd_hhmm.txt`）になる。ファイル名が開始時刻を示し、本文の `[mm:ss]` は開始からの経過を示す。話者ラベルは付かない
- 2 分のチャンクごとに発話検出にかけ、発話が無ければ音声をその場で消す。発話が 1 つも無かった時間帯は、フォルダも残らない
- 発話のある音声は `retention_days`（既定 7 日）の後に消え、本文は残る。`cleanup_target = "all"` にしていると、本文も同じ日数で消える
- 探すときは `rg <語> ~/scriba/listen` のように本文のファイルを検索する。ビューア、`merge`、`discard` は常時録音を扱わない
- 消すときは `listen/{session_id}/` のフォルダを削除する

### 入力

- 録るのは OS の既定の入力で、デバイス名の設定は無い。既定の入力が変わると（イヤフォンの抜き差しなど）、新しい入力で録り直す
- 話者は区別しない。周りの人の声や再生した音も、発話と判定されれば文字になる
- **マイクの許可を持つアプリ（Raycast など）から有効にする。** 許可のないターミナルから起動すると無音で録れることがあり、その場合はすべての音声が発話なしとして消える

### 音声入力アプリとの併用

`listen_yield_apps` に音声入力アプリの bundle id を書くと、そのアプリがマイクを使っている間は文字起こしを待つ。録音は続ける。常時録音の文字起こしが、音声入力アプリの認識を遅らせないための設定。

```toml
listen_yield_apps = ["com.example.voiceinput"]
```

### 寝ている間は止める

```toml
listen_pause_idle_min = 30     # 入力も発話も 30 分無ければ、マイクを閉じる（0 で無効）
listen_pause_from_hour = 0     # 閉じてよい時間帯の開始（時）
listen_pause_until_hour = 6    # 閉じてよい時間帯の終了（時）
```

設定した時間帯の間に、キーボードとマウスの入力も発話も `listen_pause_idle_min` 分無ければ、マイクを閉じる。入力があるか、時間帯が終わると、マイクを開き直す。既定は無効。

- マイクを閉じている間は録れない。その間にキーボードに触れずに話した分は残らない
- 無操作でも、話している間は閉じない
- 日付をまたぐ時間帯は `listen_pause_from_hour = 22`、`listen_pause_until_hour = 6` のように書く

### 電池で動いている間は止める

```toml
listen_pause_on_battery = true
```

電源アダプタを外して電池で動いている間は、マイクを閉じる。電源アダプタをつなぐと、マイクを開き直す。既定は無効。

- マイクを開いている間は、macOS の音声処理（coreaudiod）が電力を使い続ける。電池の減りを抑えたいときに使う
- 電池で動いている間に話した分は残らない。会議の録音と自動録音は、この設定に関係なく録る
- 時間帯の休止と併用すると、どちらかが成り立つ間はマイクを閉じる。夜中に電源アダプタをつないでも、入力も発話も無ければ閉じたままになる

### 止まるとき

- `scriba listen off` は、文字起こし中のチャンクが終わってから反映される。その間はマイクも開いている
- 再起動・ログアウトで常駐プロセスは止まる
- Mac がスリープしている間は録れない。常時録音がマイクを開いている間、macOS は操作が無くても自動ではスリープしない（画面は消える）。蓋を閉じるか、手でスリープさせたとき、または上の設定でマイクを閉じている間だけスリープする
- 動いているかは `scriba status` の「常時録音: 動作中」で確かめる。上の設定でマイクを閉じている間は「常時録音: 一時停止中（電池で動いています）」のように理由が出る。ログは `{base_dir}/logs/listen.log`

## Raycast

`raycast/` の Script Command を Raycast に登録する。

| スクリプト | 動作 |
|---|---|
| `toggle-scriba.sh` | 録音の開始・停止 |
| `toggle-scriba-record-only.sh` | record-only での開始・停止 |
| `toggle-scriba-watch.sh` | 自動録音の有効・無効 |
| `toggle-scriba-mode.sh` | 録音モード（external ⇄ live）の切替 |
| `toggle-scriba-listen.sh` | 常時録音の開始・停止 |
| `scriba-status.sh` / `scriba-view.sh` / `scriba-serve.sh` | 状態、ビューア |

スクリプトは `scriba` が PATH にあることを前提にする。`uv tool install` の置き場（`~/.local/bin`）が Raycast の PATH にないときは、スクリプトの `PATH` を自分の環境に合わせる。

## 予定との照合（任意）

録音開始時刻の ±10 分にある予定から会議名を付け、組織と案件を推定して frontmatter に書く。詳しい仕様は [06](specs/06-calendar-enrich.md)。

```toml
# iCalendar（Google カレンダーの「iCal 形式の非公開 URL」、Outlook の公開 URL、.ics ファイル）
calendar_source = "ics"
calendar_path = "https://calendar.example.com/private/basic.ics"

# または、外部の定期実行が書き出すイベント形式の JSON
calendar_source = "json"
calendar_path = "~/Sync/today-calendar.json"

# または、公式の Google Workspace CLI（gwscli）で Google カレンダーを読む。calendar_path を空にすると主カレンダー
calendar_source = "gws"
calendar_path = ""

[enrich.organizations]
"acme.example" = "ACME"

[[enrich.projects]]
alias = "acme"
keywords = ["ACME"]
```

非公開の iCal URL は予定へのアクセス権そのもの。config.toml を共有したり、Issue に貼ったりしない。

## 転送（任意）

案件が決まったセッションの combined を `{export_dir}/{export_subdir}` にコピーする。`export_dir` が未設定なら転送しない。
画面の採用がある場合は、同じ場所に本文と同名の `.screens/` を先に配置する。採用した JPEG とその索引 `ocr.json` を収録し、本文は変更しない。

```toml
export_dir = "~/notes/inbox"
export_subdir = "transcript/{project}"   # 既定
```

- `scriba stop` は、会議名と照合結果がそろっていれば自動で転送する
- 未分類のセッションは `scriba export <id> --project <案件>` か、ビューアのドロップダウンで案件を選んで転送する。選んだ案件は仕訳ルールとして覚え、次回から同じ定例を自動で分類する
- `scriba export --project <案件>`（session 省略）は、未転送のうち未分類のものだけにその案件を当てる

## 設定

`{base_dir}/config.toml`。`base_dir` の既定は `~/scriba` で、環境変数 `SCRIBA_HOME` で変えられる。

| キー | 既定 | 内容 |
|---|---|---|
| `device_system` | `BlackHole 2ch` | 相手の声（システム音声）の入力デバイス |
| `device_mic` | `外部マイク` | 自分の声の入力デバイス（`capture_mic = true` のときだけ使う）。英語の macOS では "External Microphone" など |
| `multi_output_device` | `複数出力装置` | 録音中に切り替える出力（英語の macOS では "Multi-Output Device"） |
| `chunk_duration` | `120` | チャンク長（秒） |
| `sample_rate` | `16000` | サンプリングレート（開けないデバイスは 48000 で録る） |
| `mode` | `live` | `live`（逐次）\| `record-only`（録音のみ）\| `external`（音声録音なし） |
| `model` | `haas-ja-v1.0:q4_k` | `haas-` か `cohere-transcribe-` で始まる名前は speech.cpp、それ以外は従来の mlx-whisper のモデル。Cohere は `cohere-transcribe-2.0:q4_k`（2B）か `cohere-transcribe-2.0-nano:q4_k`（Nano） |
| `language` | `ja` | 文字起こしの言語 |
| `transcribe_on_stop` | `true` | record-only の stop 時にまとめて文字起こしする |
| `capture_mic` | `false` | マイクを併録して 2 トラックにする |
| `capture_screen` | `false` | 会議中の画面取得と停止後の文字認識を有効にする |
| `screen_interval` | `3` | 画面の変化を確認する間隔。1〜86400 秒の整数 |
| `screen_max_frames` | `200` | 1 会議で保存する画像の上限。正の整数で最大 200 枚 |
| `session_format` | `%Y%m%d-%H%M%S` | セッション ID（strftime） |
| `retention_days` | `7` | WAV の保持日数 |
| `cleanup_target` | `chunks` | `chunks`（WAV だけ削除）\| `all`（セッションごと削除） |
| `max_recording_min` | `180` | 切り忘れ対策のタイムアウト（分） |
| `auto_stop` | `true` | system・mic とも 2 分チャンク丸ごと発話がなければ自動停止 |
| `min_keep_sec` | `60` | これより短い録音は停止時に破棄する（秒。0 で無効）。手動で始めた録音も対象 |
| `serve_timeout_min` | `180` | `view --serve` の自動停止（分。0 で無効） |
| `dict_path` | 空 | 辞書のパス（空なら `{base_dir}/dict.yaml`） |
| `filters_enabled` | `true` | 幻聴定型・単独相槌のフィルタ |
| `calendar_source` | 空 | `json` \| `ics` \| `gws`（空で `calendar_path` があれば `json`） |
| `calendar_path` | 空 | json: ファイル / ics: ファイルまたは http(s) URL / gws: カレンダー ID（空なら主カレンダー） |
| `export_dir` | 空 | 転送先のルート（空なら転送しない） |
| `export_subdir` | `transcript/{project}` | 転送先ルート配下のフォルダ |
| `meeting_apps` | `["com.microsoft.teams"]` | 自動録音で会議中とみなすアプリ（bundle id の接頭辞） |
| `listen_yield_apps` | `[]` | 常時録音で、マイクを使っている間は文字起こしを待つアプリ（bundle id の接頭辞） |
| `listen_pause_idle_min` | `0` | 常時録音で、入力も発話も無い状態がこの分数だけ続いたらマイクを閉じる（0 で無効） |
| `listen_pause_from_hour` / `listen_pause_until_hour` | `0` / `6` | マイクを閉じてよい時間帯（時）。開始が終了より後なら日付をまたぐ |
| `listen_pause_on_battery` | `false` | 常時録音で、電池で動いている間はマイクを閉じる |
| `[enrich.organizations]` | なし | メールドメイン → 組織名 |
| `[[enrich.projects]]` | なし | 案件の `alias` と `keywords`（定義順に評価） |

## 辞書

`{base_dir}/dict.yaml`。ビューア（`view --serve` の Dictionary タブ）からも編集できる。

```yaml
terms:          # priority: high の語を Haas の keywords / Whisper の initial-prompt に渡す
  - word: GPT-Realtime
    priority: high
replacements:   # 文字起こし後の一括置換（誤: 正）
  設計ショー: 設計書
filters:        # この文言だけのセグメントを捨てる（内蔵の幻聴定型に加える）
  - ご視聴ありがとうございました
```

Haas の用語には `word: Haas=ハース` の形で読みも指定できる。用語を渡す場合の時刻は最大12秒の発話区間を示す。用語なしでは認識結果のセグメント時刻を使う。

置換・フィルタを変えた後は `scriba merge <id>` で過去のセッションにも反映できる。認識ヒントの変更には元音声の再認識が必要。

## データの場所

```
{base_dir}/
├── config.toml
├── dict.yaml
├── bin/scriba-screen-<hash>     # 画面取得と文字認識の実行ファイル
├── models/speech-0.14.0/         # 検証済みの実行ファイルと共有ライブラリ
├── state.json                   # 録音中の状態
├── watch.json                   # 自動録音の常駐プロセス
├── listen.json                  # 常時録音の常駐プロセス
├── listen_paused.{pid}.{起動 ID} # 常時録音がマイクを閉じている理由（閉じている間だけ）
├── classification_rules.jsonl   # 仕訳ルール
├── logs/                        # performance.jsonl, watch.log, listen.log
├── listen/{session_id}/         # 常時録音。構成は sessions/ と同じ（mic トラックだけ、meta は開始時刻だけ）
├── view/index.html              # scriba view の出力
└── sessions/{session_id}/
    ├── meta.json
    ├── chunks/                  # system_000.wav / mic_000.wav（retention_days 後に削除）
    ├── screen.log               # 画面処理の診断
    ├── screens/                 # slide-00001.jpg などの原本、events.jsonl、ocr.json
    └── transcripts/
        ├── system_000.json ...  # 認識結果（mic は .vad.json も）
        ├── external.json        # 外部文字起こしの入力と時刻差
        └── yymmdd_hhmm[_会議名].txt   # combined（話者ラベル付きの最終テキスト）
```

Haas / Cohere / Silero の重みは speech.cpp のキャッシュ（macOS は `~/Library/Caches/speech.cpp/models`）に置く。`SPEECH_MODEL_DIR` で変更できる。Whisper を使う既存設定は `model` をそのまま保てば引き続き動く。

録音・文字起こし・ログはすべて端末内に置く。外部へ送るのは、`calendar_path` に URL を設定したときの ics の取得、`calendar_source = "gws"` のときの gwscli による予定の取得と、初回のモデル・依存の取得だけ。

## トラブルシュート

| 症状 | 確認すること |
|---|---|
| 「system トラックが無音です」と通知される | 会議アプリのスピーカーが複数出力装置か。複数出力装置に BlackHole 2ch が入っているか |
| BlackHole が見つからない | インストール後に `sudo killall coreaudiod` で CoreAudio を再起動する |
| 自動録音で無音になる | マイクの許可を持つアプリ（Raycast など）から `scriba watch on` したか |
| 常時録音の本文が増えない | `scriba status` に「常時録音: 動作中」が出るか。`logs/listen.log` の `処理:` の行がすべて `speech=False` なら、マイクの許可を持つアプリから `scriba listen on` したか |
| ffmpeg が見つからない（Raycast から起動） | Raycast のスクリプトの `PATH` に ffmpeg の置き場があるか |
| Haas の処理に失敗する | `scriba setup-model` で準備を確認。`language = "ja"` を使い、残った音声は `scriba transcribe <id>` で再試行する |
| 会議名が付かない | `calendar_source` / `calendar_path` の設定、予定の開始が録音開始の ±10 分か。`scriba enrich latest` でやり直せる |
| 「gwscli で予定を読めませんでした」と出る | `gwscli` が PATH にあるか。認証切れなら `gwscli auth login "calendar list_events"` で許可し、`scriba enrich latest` でやり直す |
