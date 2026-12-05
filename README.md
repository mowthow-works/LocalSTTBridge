# LocalSTTBridge

![version](https://img.shields.io/badge/version-v0.2.0-blue)
![platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011%20(Native%20%2F%20WSL2)-0078D6)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[LocalTTSBridge](https://github.com/mowthow-works/LocalTTSBridge) と対になる、**日本語固定・PC ローカル音声認識（STT）HTTP ブリッジサーバー**です。  
Muse Gadget（M5Stack CoreS3 SE）等から 16kHz モノラル PCM WAV を `POST /stt` で受け取り、WSL2 上の `faster-whisper`（**`language="ja"` 固定**）で文字起こしして JSON で返却します。

## 主な特徴

- **日本語固定（`language="ja"`）**: 短い発話や子どもの声で他言語（韓国語等）に誤認される問題をなくすため、推論言語をコード上で `"ja"` に固定（設定変更不可）
- **ホスト Windows を汚さない 2 段構成**:
  - **Windows 側 (`server.py`)**: Python 3 標準ライブラリのみで動作し、`0.0.0.0:8081` で待ち受け
  - **WSL2 側 (`engine_server.py`)**: WSL2 内の専用 venv（`~/venvs/local-stt-bridge`）で `faster-whisper` を実行
- **GPU VRAM を温存する既定設定**: Irodori-TTS 等と共存できるよう、既定値は `model="small"` / `device="cpu"` / `compute_type="int8"`（設定で `cuda` / `float16` へ切替可能）
- **起動時ウォームアップ**: モデルロード後に短い無音 WAV でダミー推論を 1 回完了してから `GET /health` を `200` 応答に切り替え、初回リクエストの遅延を抑制
- **音声長上限なし**: 当面の入力は最大 20 秒想定ですが、ブリッジ側に長さ上限を設けず 60 秒以上の WAV も受付可能
- **家庭内 LAN 向け無認証構成**: LAN 内のガジェットから `http://<PCのIP>:8081/stt` へ直接送信可能

---

## 構成ファイル

| ファイル | 役割 |
|---|---|
| `local_stt_app.py` | Windows ネイティブ単一プロセス本体（トレイ常駐 / `--headless` モード、`language="ja"` 固定） |
| `packaging/local_stt_bridge.spec` | PyInstaller（`--onedir`）ビルド設定 |
| `packaging/installer.iss` | Inno Setup インストーラ定義（`LocalSTTBridge-Setup.exe`、`/VERYSILENT` 対応） |
| `.github/workflows/build-windows.yml` | GitHub Actions（`windows-latest`）によるインストーラ＆ポータブル ZIP 自動ビルド |
| `server.py` | WSL2 構成用 Windows ホスト側 HTTP ブリッジ（標準ライブラリのみ、`0.0.0.0:8081`） |
| `engine_server.py` | WSL2 構成用 `faster-whisper` 推論エンジン（`127.0.0.1:8089`、`language="ja"` 固定） |
| `wav_validator.py` | WAV ヘッダ／PCM フレーム検証および無音 WAV 生成（標準ライブラリのみ） |
| `config.json` | 既定設定ファイル |
| `setup_wsl_env.sh` | WSL2 内 Python 3.12 venv 構築＆ `faster-whisper` 導入スクリプト |
| `start_stt.ps1` / `start_stt.cmd` | WSL2 エンジンの自動起動・ヘルスチェック・終了管理を含むランチャー |
| `test_server.py` / `test_local_stt_app.py` | 標準ライブラリ `unittest` による単体テスト |

---

## Windows 単体版の利用（WSL2・Python 不要 / 推奨）

GitHub Actions の Artifacts または Releases から配布物を取得して利用できます。

### 1. 単体インストーラ（`LocalSTTBridge-Setup.exe`）

1. `LocalSTTBridge-Setup.exe` を実行してインストールします（サイレント導入時は `/VERYSILENT` を指定可能）。
   - **追加オプション**:
     - Windows 起動時の自動起動登録
     - LAN 内からの接続許可（Windows ファイアウォール `8081/TCP` プライベートネットワーク自動登録）
2. 起動するとコンソールを表示せず、**システムトレイに常駐**します。
   - 初回起動時は `small` モデル（約 480MB）が自動で ASCII パス（既定：`C:\ProgramData\LocalSTTBridge\models`）へダウンロードされ、トレイアイコンのツールチップおよびメニューに「モデル DL 中 (XX%)」→「ウォームアップ中...」→「待機中」と進捗が表示されます。
   - トレイメニューから `config.json`・モデルフォルダ・ログを開く操作や、終了が行えます。

> **Windows Defender SmartScreen の警告について**  
> 本インストーラは個人開発（未署名）のため、初回実行時に「Windows によって PC が保護されました」と表示される場合があります。その場合は **「詳細情報」→「実行」** を選択してください。

### 2. Desktop Mascot for Muse 同梱用ポータブル版（`LocalSTTBridge-win-x64-portable.zip`）

`LocalSTTBridge-win-x64-portable.zip` を展開し、`--headless` を指定して起動すると、トレイアイコンを表示せずに子プロセスとして制御・終了できます。

```powershell
.\LocalSTTBridge.exe --headless --host 127.0.0.1 --port 8081 --model-dir C:\ProgramData\LocalSTTBridge\models
```

主な CLI オプション：
- `--headless` : トレイアイコン非表示（標準出力・ログファイルへ出力、`SIGINT`/`SIGTERM` で終了）
- `--host <HOST>` / `--port <PORT>` : 待受ホスト・ポートの上書き
- `--model-dir <DIR>` : モデルキャッシュ保存先（日本語ユーザー名パス回避のため ASCII パス推奨）
- `--model <NAME>` / `--device <DEV>` / `--compute-type <TYPE>` / `--no-warmup`

---

## 開発者向けセットアップ（WSL2 2段構成）

### 前提環境
- Windows 10 / 11 + Python 3（標準ライブラリのみ使用）
- WSL2（Ubuntu）+ `uv`（`~/.local/bin/uv`）

### 1. WSL2 推論環境の構築（初回のみ）

`setup_wsl_env.sh` を実行し、WSL2 内に Python 3.12 の venv（`~/venvs/local-stt-bridge`）と `faster-whisper` を導入します。  
（※ `faster-whisper==1.2.1` と PyAV 19 の非互換を避けるため、`av>=11,<16` を指定しています）

```powershell
wsl bash setup_wsl_env.sh
```

---

## 起動と動作確認

### 起動方法

`start_stt.cmd` をダブルクリック、または PowerShell から `start_stt.ps1` を実行します（終了は `Ctrl + C`）。  
初回起動時は Hugging Face から `small` モデルが自動ダウンロードされます。

```powershell
.\start_stt.ps1
```

起動時パラメータでの一時オーバーライド例：

```powershell
.\start_stt.ps1 -Model base -Port 8081
.\start_stt.ps1 -Device cuda -ComputeType float16
```

### 動作確認（ローカル / LAN）

1. ヘルスチェック（モデル読み込み＆ウォームアップ完了後に `200` を返却）：
   ```powershell
   curl.exe -s http://127.0.0.1:8081/health
   ```
2. 音声認識テスト（LAN 内の別端末からは `http://<PCのIP>:8081/stt` を指定）：
   ```powershell
   curl.exe -s -X POST -H "Content-Type: audio/wav" --data-binary "@sample.wav" http://<PCのIP>:8081/stt
   ```

---

## HTTP API 仕様

### `GET /health`

モデル読み込みおよびウォームアップ完了後に HTTP `200` を返します（準備未完了・停止時は `503`）。

```json
{"status": "ok", "model": "small", "device": "cpu", "compute_type": "int8"}
```

### `POST /stt`

- **Request**: Body に WAV ファイルそのもの（16kHz モノラル 16bit PCM 推奨、`Content-Type: audio/wav`）
- **Response `200`**:
  ```json
  {"text": "認識結果", "language": "ja", "duration_sec": 3.2}
  ```
  - `text` は前後の空白を除去した確定テキスト。無音等で結果が空の場合は `""` を返します。
- **Response `400`**: 空ボディまたは WAV として解釈できない入力
- **Response `500`**: 推論処理またはエンジン通信の内部エラー

---

## 設定（`config.json` / 環境変数）

`config.json` の各項目は、対応する環境変数や起動引数で上書きできます。  
なお、**認識言語（`language="ja"`）は本ブリッジの設計上固定であり、設定で変更できません。**

| `config.json` キー | 環境変数 | 既定値 | 説明 |
|---|---|---|---|
| `host` | `STT_HOST` | `"0.0.0.0"` | ブリッジ待受ホスト |
| `port` | `STT_PORT` | `8081` | ブリッジ待受ポート |
| `engine_url` | `STT_ENGINE_URL` | `"http://127.0.0.1:8089"` | WSL2 推論エンジン URL |
| `model` | `STT_MODEL` | `"small"` | faster-whisper モデル名（`base`, `small`, `medium` 等） |
| `device` | `STT_DEVICE` | `"cpu"` | 推論デバイス（`cpu` / `cuda`） |
| `compute_type` | `STT_COMPUTE_TYPE` | `"int8"` | 計算精度（`int8` / `float16` 等） |
| `request_timeout_sec` | `STT_TIMEOUT_SEC` | `60` | ブリッジ→エンジン間タイムアウト秒 |
| `warmup_on_start` | - | `true` | 起動時の無音ダミー推論ウォームアップ有無 |
| `engine_startup_timeout_sec` | - | `180` | `start_stt.ps1` のエンジン起動待機上限秒 |
| `wsl_venv` | - | `"~/venvs/local-stt-bridge"` | WSL2 側 venv パス |
| `beam_size` | - | `5` | Whisper ビーム幅 |
| `vad_filter` | - | `true` | Silero VAD フィルタ有効化 |
| `model_dir` | `STT_MODEL_DIR` | ASCII 自動解決 | Windows 単体版のモデル保存先（既定は `C:\ProgramData\LocalSTTBridge\models` 等の ASCII パス） |

---

## テストと実測結果

### 単体テスト

```powershell
python -m unittest discover -s . -p "test_*.py" -v
```

### 実測結果（既定構成：`small` / `cpu` / `int8` / ウォームアップ有効）

16kHz モノラル 16bit PCM WAV を用いた `start_stt.ps1` 経由のエンドツーエンド実測結果（2026-12-02 実施）：

| 項目 | 入力長 | HTTP 応答 | 所要時間（E2E / エンジン内） | 結果概要 |
|---|---|---|---|---|
| モデル初回 DL + ロード | - | - | `50.51s` | Hugging Face から `small` 取得 |
| モデルロード（キャッシュ済） | - | - | `1.41s` | 2回目以降の起動時 |
| 起動時無音ウォームアップ | `0.50s` | - | `55.91s` | `GET /health` `200` 応答開始まで計 `59.69s` |
| 短い日本語発話 | `3.114s` | `200` | `3.093s` (`3024 ms`) | `おはよう、今日の天気はどうかな` |
| 約 21 秒の日本語発話 | `21.191s` | `200` | `10.407s` (`10371 ms`) | 4 文の日本語を誤認なく文字起こし（ガジェット側 15 秒タイムアウト内に収まる） |
| 無音 WAV | `1.000s` | `200` | `0.078s` (`69 ms`) | `text: ""` |
| 不正バイト列 | - | `400` | `0.000s` | `invalid_wav` エラーを返却 |
