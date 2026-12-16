# ADR-009 Google カレンダーを gwscli で読む gws アダプタを足す

- 状態: 承認
- 日付: 2026-12-16
- 関連: [ADR-004](004-calendar-source-adapters.md)、[06 カレンダー照合・メタ情報付加](../specs/06-calendar-enrich.md)、`src/scriba/calendar/gws_source.py`

## 文脈

ADR-004 の `ics` は、Google カレンダーの「iCal 形式の非公開 URL」で読める。ただし組織の管理者がこの URL の発行を止めていると使えない。`json` は予定を書き出す定期実行を別に用意する必要がある。どちらも Google Meet の参加 URL を取り出す手段がない。

Google は公式の Google Workspace CLI（`gwscli`）を配布している。`gwscli calendar list_events` は読み取り専用のスコープ（`calendar.events.readonly`）で予定を JSON で返し、OAuth のログインとアカウントの切り替えを CLI 側で持つ。

## 決定

- 3 つ目のアダプタ `gws` を足す。`gwscli calendar list_events` を子プロセスで呼び、対象日の予定をイベント形式に変換する
- `calendar_path` はカレンダー ID として使う（空なら主カレンダー）。設定キーは増やさない
- 呼ぶ tool は `list_events` だけにする。予定の作成・変更・削除の tool はコードに書かない
- 会議の参加 URL をイベント形式の任意フィールド `joinUrl` に入れる。照合・分類・frontmatter は使わない
- gwscli が無い・認証切れ・応答なし・出力が壊れているときは、警告して空として扱う（録音と文字起こしは止めない）

## 却下した案

- **Google Calendar API を Python から直接呼ぶ**: OAuth クライアントの登録、トークンの保存と更新を scriba が持つことになる。google-api-python-client などの依存も増える
- **予定を JSON に書き出す定期実行を gwscli で組み、`json` アダプタで読む**: 動くが、定期実行の設定と、その停止を検知する仕組みを利用者が別に持つ必要がある

## 見直し条件

- gwscli の `list_events` の引数や出力の形が変わったとき（gwscli は tool とスキーマを実行時にサーバーから取得し、後方互換を保証しない）
- `joinUrl` を frontmatter や転送先で使いたくなったとき
