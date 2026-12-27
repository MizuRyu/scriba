# ADR

技術判断の理由と見直し条件。判断をやり直す前に読む。既存の ADR は書き換えず、変わったら新しい番号で追加する。

| 番号 | 判断 |
|---|---|
| [001](001-local-chunked-transcription.md) | 録音はチャンク単位でローカルに文字起こしする（ストリーミングにしない） |
| [002](002-sounddevice-capture.md) | 録音は sounddevice（PortAudio）で行い、ffmpeg の avfoundation を使わない |
| [003](003-heavy-deps-in-subprocess.md) | mlx-whisper と Silero VAD は本体の依存にせず別プロセスで呼ぶ |
| [004](004-calendar-source-adapters.md) | 予定の取得元を json / ics のアダプタに分ける |
| [005](005-system-track-name.md) | 相手側のトラックを system と呼ぶ（旧名 teams も読む） |
| [006](006-haas-default.md) | Haas Q4_K を既定にし、speech.cpp の別プロセスで認識する |
| [007](007-listen-resident.md) | 常時録音を会議の録音とは別の常駐プロセスにする |
| [008](008-cohere-transcribe-option.md) | Cohere Transcribe 2.0 を設定で選べるようにし、speech.cpp を 0.14.0 に上げる |
| [009](009-calendar-gws-source.md) | Google カレンダーを gwscli で読む gws アダプタを足す |
| [010](010-external-transcript-import.md) | 音声を録音せず、外部文字起こしを停止後に JSON で取り込む |
