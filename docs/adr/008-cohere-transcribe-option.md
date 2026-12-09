# ADR-008 Cohere Transcribe 2.0 を設定で選べるようにする

- 状態: 承認
- 日付: 2026-12-09
- 関連: [ADR-006](006-haas-default.md)、[モデル選定](../specs/05-model-selection.md)

## 文脈

speech.cpp 0.13.0 が Cohere Transcribe 2.0 と Nano に対応し、0.14.0 で語ごとの時刻を付けるようになった。公開ベンチ（asr-ja-bench）の CER は 2B Q4_K が 5.77%、Haas Q4_K が 6.16%、Nano Q4_K が 8.76% で、2B は Haas より約 3 倍のメモリと約 4 倍の時間を使う。音声入力の録音での比較でも Haas と 2B の精度はほぼ互角で、Cohere は句読点と文の区切りを多く書く。会議音声で比べた結果はまだ無く、実際の会議で使って比べるために選択肢として加える。

## 決定

- 既定は `haas-ja-v1.0:q4_k` のまま変えない。`model` に `cohere-transcribe-2.0:q4_k`（2B）か `cohere-transcribe-2.0-nano:q4_k`（Nano）を書くと、Haas と同じ speech.cpp と Silero VAD で認識する。`haas-` か `cohere-transcribe-` で始まる名前を speech.cpp に、それ以外を従来の mlx-whisper に渡す。
- speech.cpp を 0.14.0 に上げる。245 本の録音チャンクで Haas の出力は 243 本が 0.10.0 と同じで、2 本は 1 区間の終了時刻か数文字が変わった。
- Cohere には `keywords` を渡さない。Cohere は `keywords` を含む要求を拒否する。用語の表記は辞書の置換でそろえる。
- `--vad` の区間が 1 つでも上限（`model_limit`）に達すると、speech.cpp はファイル全体の `stop` を `model_limit` にする。時刻を付けられない（`untimed`）区間が 1 つでもあると、ファイル全体の時刻を捨てる。どちらのときも発話区間ごとに認識し直して区間の時刻を保存する。区間の本文は speech.cpp と同じく、日本語と中国語では空白なしで、それ以外の言語では空白でつなぐ。上限に達した区間は二分して 1 回だけ認識し直し、それでも達したらチャンクを処理済みにせず WAV を残す。同じ音声は同じ反復をたどるため、二分して入力を変える。
- `transcript_mode` は speech.cpp の既定の `verbatim` のままにし、フィラーを残す。`clean` との比較は会議音声での比較と合わせて行う。
- `setup-model` の取得は 60 分まで待つ。2B の重みは約 1.22 GB あり、止まった取得は次回に続きから再開される。

## 制約と見直し条件

- Cohere の重みは Apache-2.0。会議音声での優劣は確かめていない。会議の音声と人手の正解文が数本そろったら、Haas と 2B・Nano を辞書の置換後の最終出力で比べ、既定を見直す。
- speech.cpp が Cohere の `keywords` に対応したら、用語ありの精度と時刻を確かめて採否を決める。
- 区間の二分は区間の中央で切る。発話の途中で切れることがある。二分しても上限に達するチャンクが実際に出たら、区間長や `clean` を比べる。

## 一次情報

- [speech.cpp の Cohere Transcribe](https://github.com/nyosegawa/speech.cpp/blob/v0.14.0/docs/models/cohere-transcribe.md)
- [CLI の asr（終了コード 3 と `untimed`）](https://github.com/nyosegawa/speech.cpp/blob/v0.14.0/tools/cli/asr.cpp)
- [区間の結合で上限と時刻の欠落がファイル全体に及ぶ処理](https://github.com/nyosegawa/speech.cpp/blob/v0.14.0/tools/common/transcript.cpp)
- [Cohere Transcribe 2.0](https://huggingface.co/CohereLabs/cohere-transcribe-2.0)、[Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
