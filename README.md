# guix-harness-kit

ローカル LLM を頭脳にする、小さなエージェントハーネスです。
モデルは llama.cpp の llama-server（OpenAI 互換 API）が動かし、
エージェントが使うシェルコマンドは Guix のサンドボックス
（`guix shell --container`）の中で実行されます。使える道具は
manifest ファイルで宣言します。システムプロンプトと記憶は
プレーンテキストのファイルです。

## 必要なもの

- Guix（Guix System でも、他のディストリビューション上の Guix でも可）
- GGUF 形式のモデルファイル（llama.cpp で動くもの）
- Vulkan が使える GPU。`harness.scm` の llama.cpp は Vulkan
  バックエンド付きでビルドされ、ハーネスは全レイヤーを GPU に
  載せて起動します。NVIDIA の場合は実行時に Vulkan ICD が
  見える必要があります

## 使い方

1. このリポジトリを取得し、そのフォルダへ移動します。

2. ハーネスを起動します。

   ```
   guix shell -f harness.scm -- harness
   ```

   `harness.scm` は llama.cpp とハーネス本体の Guix パッケージ
   定義です。上のコマンドで両方が入った環境が作られ、ハーネスが
   起動します。初回は llama.cpp のビルドに時間がかかります。

   初回起動時に、設定フォルダ `~/.config/harness/` へ初期ファイル
   一式（`tools.scm` / `system.md` / `MEMORY.md` / `model.path`）が
   自動で作られます。既にあるファイルは上書きされません。

3. モデルの場所を書きます。`~/.config/harness/model.path` の
   1行目に、モデルファイル（GGUF）のパスを書いてください。
   vision モデルを使う場合は、2行目に mmproj ファイルのパスも
   書きます。

4. もう一度ハーネスを起動します。llama-server が動いていなければ
   ハーネスが自動で起動し、モデルの読み込みが終わるまで待ってから
   会話が始まります。あとは話しかけるだけです。エージェントは
   シェルコマンドやファイルの読み書きを使って作業します。

サーバーはハーネスを終了しても残ります。止めるときは
`pkill llama-server` を実行してください。サーバーの出力と
監査ログ（全ツール呼び出しの記録）は `~/.local/state/harness/`
に残ります。

自動起動する llama-server の引数は速度寄りに固定してあります:
待ち受けホストとポートは `HARNESS_API_BASE` に合わせ、全レイヤーを
GPU に載せ（`-ngl 99`）、flash attention を有効にし、文脈は 8192、
テンプレートは jinja 評価にします。追加の引数は
`HARNESS_SERVER_ARGS` で末尾に足せます。自分でサーバーを立てる
場合も同じ引数で立ててください（特にポートは 8080 を明示します）。

Qwen3 系モデルの思考モードは既定で切ってあります（ターンのたびに
思考トレースを生成すると応答が大きく遅れるためです）。思考が
欲しいときは `HARNESS_NO_THINK=0` を付けて起動してください。

## 道具を増やす

エージェントのシェルで使えるコマンドは、
`~/.config/harness/tools.scm`（Guix の manifest）に書かれた
パッケージだけです。増やす方法は2つあります。

- 自分で足す: `tools.scm` のリストにパッケージ名を1行追加します。
- エージェントに足させる: 作業中にコマンドが足りないと、
  エージェントが専用ツール `add_tool` でパッケージ名を指定して
  追加します。manifest の編集はハーネスが行い、モデルは名前を
  言うだけです。追加は1セッション最大5個までです。

サンドボックスは実行ごとに manifest から作り直されるので、本体を
再起動せずに道具だけが入れ替わります。道具の環境を世代で管理
したい場合は、manifest をプロファイルとして固定してください。

```
guix package -m ~/.config/harness/tools.scm -p ~/.local/share/harness/profiles/tools
guix package -p ~/.local/share/harness/profiles/tools --list-generations
guix package -p ~/.local/share/harness/profiles/tools --roll-back
```

## 自分用に変える

設定フォルダ `~/.config/harness/` のファイルを編集してください。

| ファイル | 内容 |
|---|---|
| `system.md` | システムプロンプト。エージェントへの指示 |
| `MEMORY.md` | 記憶。起動のたびにシステムプロンプトと一緒に渡される |
| `tools.scm` | サンドボックスで使える道具の manifest |
| `model.path` | 自動起動するモデルの場所 |

これらを Guix Home の home-files-service で配置すれば、home の
世代と一緒に管理できます。リポジトリの `texts/` フォルダには、
初期ファイルと同じ内容が入っています。

## DeepSeek につなぐ

クラウド API のキーをエージェントに渡さないために、認証プロキシ
`auth_proxy.py` を挟みます。キーはプロキシのプロセスだけが持ち、
ハーネス側には価値の低いローカルトークンだけを置きます。
エージェントのシェルから環境変数を読まれても、漏れるのは
トークンまでです。

1. キーをファイルに書きます（権限 600、作業場の外に置きます）。

   ```
   mkdir -p ~/.config/harness
   printf '%s' 'sk-...' > ~/.config/harness/deepseek.key
   chmod 600 ~/.config/harness/deepseek.key
   ```

2. プロキシを起動します。トークンは
   `~/.config/harness/proxy.token` に自動生成されます。

   ```
   python3 auth_proxy.py
   ```

3. ハーネスを起動します。`HARNESS_API_KEY` にはキーの代わりに
   トークンを入れます。

   ```
   HARNESS_API_BASE=http://127.0.0.1:18080/v1 \
   HARNESS_API_KEY=$(cat ~/.config/harness/proxy.token) \
   HARNESS_MODEL=deepseek-flash python3 harness.py
   ```

プロキシの動き:

- 127.0.0.1:18080 だけで待ち受け、ローカルトークン（Bearer）を
  照合します。Host が `127.0.0.1:18080` でないリクエストは拒否します
- 転送先は api.deepseek.com に固定し、パスは許可制です
  （`POST /v1/chat/completions`、`GET /v1/models`、`GET /health`）
- クライアントの Authorization や Cookie は破棄し、転送ヘッダは
  プロキシが組み立てて自分のキーを注入します
- リクエストは Content-Length 必須で、Transfer-Encoding は拒否し、
  ボディに上限があります。JSON を検証し、llama.cpp 専用フィールド
  （chat_template_kwargs）を除いて再構成します。不正な JSON は
  拒否します
- 上流へは直接つなぎ（環境プロキシ不使用、リダイレクト追従なし、
  証明書検証あり）、応答は逐次中継します
- 同時実行数に上限があります。ログにはパス・状態・バイト数だけを
  出し、キー・トークン・本文は出しません

注意点:

- プロキシとハーネスが同じ OS ユーザーで動いていると、ハーネスの
  ファイル読み書きでキーファイル自体を読めてしまいます。完全に
  隔離するには、プロキシを別ユーザーで動かし、キーファイルも
  そのユーザーだけが読める場所に置いてください
- トークンが漏れた場合の被害は、プロキシ経由の API 利用（課金）
  までです。キーの予算上限と合わせて使ってください

`HARNESS_API_BASE` がローカルホストでない場合、ハーネスは
llama-server の自動起動をしません。DeepSeek の API へ直接つなぐ
こともできますが、その場合はキーがハーネスの環境変数に入ります。

## 画像の中の場所を聞く（vision_probe.py）

vision モデルに画像を見せて、探し物の中心座標を聞く道具です。
llama-server が vision モデル（mmproj 付き）で
127.0.0.1:8080 に動いている状態で使います。

```
python3 vision_probe.py /tmp/shot.png 再挑戦ボタン
```

座標は x・y ともに 0〜1000 の相対値で、JSON で返ります。
見つからなければ `{"x": -1, "y": -1}` です。

## 起動時の表示

起動時は、サーバーの用意のあとにサンドボックス環境の構築
（ウォームアップ）を先に済ませます。manifest が変わった直後の
初回構築は数分かかることがありますが、その間は guix 自身の進捗
表示がそのまま流れます。会話中のシェル実行ではスピナーと経過
秒数が表示され、結果にも所要時間が付きます。

モデルの応答はストリーミングで受け取ります。待っている間は
「考え中...」の状態表示が回り、思考トークンが流れてきたら
`[思考]` としてその場で表示します。各ターンの終わりには
`[思考ログ]` として、最初のトークンまでの秒数・生成秒数・
トークン数・生成速度を1行出します。監査ログ
（`~/.local/state/harness/audit.log` の `llm_turn`）にも残ります。

## 環境変数

| 変数 | 内容 |
|---|---|
| `HARNESS_API_BASE` | API の接続先。既定 `http://127.0.0.1:8080/v1` |
| `HARNESS_API_KEY` | リモート API 用のキー（Authorization: Bearer で送る） |
| `HARNESS_MODEL` | モデル名。既定 `local-model` |
| `HARNESS_MODEL_FILE` | 自動起動するモデルの GGUF パス（model.path より優先） |
| `HARNESS_MMPROJ_FILE` | mmproj の GGUF パス（model.path の2行目より優先） |
| `HARNESS_HOME` | 設定フォルダ。既定 `~/.config/harness` |
| `HARNESS_STATE_DIR` | ログの置き場。既定 `~/.local/state/harness` |
| `HARNESS_SANDBOX=0` | サンドボックスを切って素の bash で実行 |
| `HARNESS_MAX_TURNS` | ツールループの上限。既定 20 |
| `HARNESS_MAX_NEW_TOOLS` | 1セッションの道具追加の上限。既定 5 |
| `HARNESS_SERVER_ARGS` | 自動起動時に llama-server へ渡す追加の引数 |
| `HARNESS_NO_THINK=0` | Qwen3 系の思考モードを有効に戻す（既定は無効） |
| `HARNESS_SHELL_TIMEOUT` | シェル実行1回の制限時間（秒）。既定 600 |

## ファイル一覧

| ファイル | 役割 |
|---|---|
| `harness.py` | ハーネス本体。標準ライブラリだけの Python スクリプト |
| `harness.scm` | llama.cpp とハーネスの Guix パッケージ定義。llama.cpp は伝播入力で一緒に並ぶ |
| `auth_proxy.py` | DeepSeek 用の認証プロキシ |
| `vision_probe.py` | vision モデルに画像中の座標を聞く道具 |
| `texts/` | 初期ファイル（tools.scm / system.md / MEMORY.md / model.path） |
