# ckt.py

> Gitが使えない納品先のための、Python 1ファイル完結のファイル改ざん検知ツール

[![License: BSD 3-Clause](https://img.shields.io/badge/License-BSD%203--Clause-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.6+-blue.svg)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-none-green.svg)]()
[![Single File](https://img.shields.io/badge/single--file-yes-green.svg)]()
[![tests](https://github.com/monou-jp/ChksumTree/actions/workflows/test.yml/badge.svg)](https://github.com/monou-jp/ChksumTree/actions/workflows/test.yml)
[![Version](https://img.shields.io/badge/version-1.1.0-orange.svg)](CHANGELOG.md)

📘 **ドキュメント**: https://monou-jp.github.io/ChksumTree/ ／ 📝 **変更履歴**: [CHANGELOG.md](CHANGELOG.md)

![ckt.py のワークフロー](docs/assets/workflow.svg)

---

## 概要

受託開発でシステムを納品した後、本番環境で意図しないファイル改変が起きていないかを確認するためのCLIツールです。SHA-256などのハッシュ値を全ファイル分まとめた**マニフェストファイル**を生成し、後日それと現在のファイル群を比較することで「どのファイルが変更/追加/削除されたか」を一覧化します。

- Python 3.6 以降
- **標準ライブラリのみ**(外部依存ゼロ)
- **単一ファイル**(`ckt.py` 1つだけ)
- Windows / macOS / Linux 対応

## v1.1.0 の新機能(2026-12-23)

- 🔏 **署名付きマニフェスト**(HMAC-SHA256): `generate --key-file` / `verify --key-file`。マニフェストごと書き換えられても検出し、終了コード `3` を返します
- 🧾 **マニフェストのダイジェスト照合**: `generate` が表示する SHA-256 を納品書に記録し、`verify --expect-digest` で照合
- 🔑 `keygen`: 署名用の鍵を生成 ／ 📋 `list`: 追跡対象をハッシュ計算なしで一覧表示
- ✍️ 否定パターン `!pattern`・設定ファイルのインラインコメント
- 🤖 `verify --report FILE` / `--quiet`、`-x` / `-i` で除外・対象パターンを追加
- 🛡️ セキュリティ強化: シンボリックリンクの先を読まない、FIFO で処理が止まらない、ファイル名に改行が含まれても行を偽装されない、マニフェストをアトミックに書き込む
- 🐛 BOM付き設定ファイルが無視される、インラインコメントで除外が効かない、などの不具合を修正

詳しくは [CHANGELOG.md](CHANGELOG.md) を参照してください。v1.0.0 で作ったマニフェストはそのまま検証できます。

## なぜ作ったか

受託開発の納品先がGitやその他のバージョン管理を使えないケースは珍しくありません。共有レンタルサーバー、医療機関の閉域網、お客様社内の制約環境など。そうした環境で「納品後にファイルが変わっていないか」を後から検証する手段が、意外と整備されていません。

- `sha256sum` は除外パターンを扱えず、`uploads/` や DB ファイルを巻き込んでしまう
- `hashdeep` は便利だがバイナリ配布で、Windows導入や端末への持ち込みに気を使う
- アーカイブ単位の検証だと、DBやアップロードファイルを毎回除外する仕組みが必要で運用しにくい
- 「**どのファイルが**変わったか」までを差分として出したい

これらを「Pythonさえ入っていれば動く、コピペで済む1ファイル」で解決するのが本ツールです。

## 主な機能

- ✅ `.gitignore` 風の除外パターン(`uploads/`、`*.sqlite`、`__pycache__/` などをデフォルトで除外。`!` で再び含めることも可)
- ✅ ハッシュアルゴリズム選択(SHA-256 / SHA-384 / SHA-512 / SHA3 / BLAKE2 / SHA-1 / MD5)
- ✅ **署名付きマニフェスト**(HMAC-SHA256)とマニフェストのダイジェスト照合
- ✅ 追跡対象のプレビュー(`list`)
- ✅ 変更 / 追加 / 削除を色分けして一覧表示
- ✅ 空ディレクトリの追跡 (ディレクトリ構造の維持を確認)
- ✅ 拡張子別の統計表示 (`--stats`)
- ✅ 詳細な進捗表示 (`--verbose`)
- ✅ JSON出力モード・レポートファイル出力(CI/CD・他システム連携用)
- ✅ シンボリックリンクを安全に記録(リンク先は読まない)
- ✅ マニフェスト同士の差分比較(`diff` サブコマンド)
- ✅ 終了コードで成否判定(0=一致、1=差分あり、2=エラー)
- ✅ 日本語ファイル名対応(UTF-8。macOS の NFD も NFC に揃えて比較)

## インストール

`ckt.py` をプロジェクトのルートに置くだけです。`pip install` 不要。

```bash
curl -O https://raw.githubusercontent.com/monou-jp/ChksumTree/main/ckt.py
```

または GitHub からダウンロードして配置してください。

## クイックスタート

```bash
# 1. 設定ファイルを生成
python ckt.py init

# 2. 必要に応じて manifest.ini を編集し、追跡対象を確認
python ckt.py list

# 3. マニフェストを作成(納品時にこれを実行)
python ckt.py generate
#    → 最後に表示される「Manifest SHA-256」を納品書などに記録しておく

# 4. 後日、現状と比較して改ざん検知
python ckt.py verify
```

### 出力例

```
File integrity verification
  Manifest : MANIFEST.sha256
  Digest   : 8d96c23f361987293ff651d82a4a48ec15b370ae6eb8609859240722b7778410
  Signature: valid (HMAC-SHA256)
  Root     : /var/www/myapp
  Algorithm: sha256
  Checked  : 2026-12-23T10:30:00+00:00

  Unchanged:    142
  Modified :      2
  Added    :      1
  Removed  :      0

Modified files:
  M app/config.py
      old: a3f5b2c1d8e9f4a0...  1284 bytes
      new: 91e8d4c2f0a5b7d3...  1296 bytes
  M templates/login.html
      old: ...
      new: ...

Added files:
  + scripts/cleanup.sh

DIFF: changes detected.
```

## マニフェスト自体の改ざん対策(v1.1.0〜)

![署名付きマニフェストの仕組み](docs/assets/signing.svg)

サーバーに侵入した攻撃者は、ファイルを改ざんしたあとで `generate` を実行し直し、マニフェストも書き換えるかもしれません。これに備えて、次のどちらか(または両方)を使ってください。

**A. 鍵で署名する(推奨)** — 鍵は納品先に置かず、納品元だけが持ちます。

```bash
python ckt.py keygen -o ~/keys/client-a.key            # 256bit の鍵を作成(パーミッション 600)
python ckt.py generate --key-file ~/keys/client-a.key  # 署名付きで生成
python ckt.py verify   --key-file /media/usb/client-a.key
# 署名が一致しない(マニフェストが書き換えられた)→ 終了コード 3
```

鍵は環境変数 `CKT_HMAC_KEY` でも指定できます。

**B. ダイジェストを控える** — `generate` の最後に表示される `Manifest SHA-256` を納品書やメールなど別の場所に残しておき、後日照合します。

```bash
python ckt.py verify --expect-digest 8d96c23f3619...
```

## コマンドリファレンス

| コマンド | 用途 |
|---|---|
| `init` | デフォルトの設定ファイル `manifest.ini` を生成 |
| `list` (`ls`) | 追跡対象のファイルを一覧表示(ハッシュ計算なし)**NEW** |
| `generate` (`gen`) | マニフェストファイルを生成 |
| `verify` | 現状のファイルとマニフェストを比較 |
| `diff` | 2つのマニフェストファイル同士を比較 |
| `keygen` | 署名用のランダム鍵を生成 **NEW** |

### 主なオプション

```
python ckt.py list     [--root DIR] [-x PATTERN] [-i PATTERN] [--dirs]
python ckt.py generate [--root DIR] [-o FILE] [-a ALGO] [-k KEYFILE] [-x PATTERN] [-i PATTERN]
                       [--symlinks {record,follow}] [-q]
python ckt.py verify   [--root DIR] [-m FILE] [-k KEYFILE] [--expect-digest SHA256]
                       [--json] [-r REPORT.json] [--stats] [-v] [-q] [-x PATTERN] [-i PATTERN]
python ckt.py diff OLD_MANIFEST NEW_MANIFEST [--json]
python ckt.py keygen [-o FILE] [--force]
python ckt.py --no-color <command>     # ANSIカラーを無効化
```

| オプション | 説明 |
|---|---|
| `-a, --algorithm` | `sha256`(既定) / `sha384` / `sha512` / `sha3_256` / `sha3_512` / `blake2b` / `blake2s` / `sha224` / `sha1` / `md5` |
| `-x, --exclude` / `-i, --include` | 設定ファイルに追加する除外 / 対象パターン(複数回指定可) |
| `-k, --key-file` | HMAC-SHA256 署名の鍵ファイル(環境変数 `CKT_HMAC_KEY` でも指定可) |
| `--expect-digest` | マニフェスト自体の SHA-256 が一致することを要求 |
| `-r, --report` | verify の結果を JSON ファイルに保存(ルート内に置いても自動で除外) |
| `-q, --quiet` | verify: レポートを出さず、差分があるときだけ stderr に1行のサマリを表示 |
| `--symlinks` | `record`(既定): リンク先のパスを記録 / `follow`: リンク先ファイルの内容をハッシュ |

> ⚠️ `verify --json > result.json` のようにルート内へリダイレクトすると、`result.json` 自体が「追加」として検出されます。代わりに `--report result.json` を使ってください。

## 設定ファイル

```ini
[settings]
algorithm = sha256
manifest_file = MANIFEST.sha256
symlinks = record           # record(既定) / follow

[exclude]
# .gitignore風サブセット
.git/
__pycache__/
*.pyc
uploads/        # 行末コメントも書けます(空白 + #)
*.sqlite
*.log
!audit.log      # 否定パターン: 除外したものを再び含める

[include]
# 任意。指定するとここにマッチするファイルのみ追跡
```

### 対応パターン

| パターン | 意味 |
|---|---|
| `*.ext` | 拡張子マッチ |
| `name/` | `name` という名前のディレクトリ(階層問わず) |
| `path/to/file` | ルート起点の相対パス |
| `**/pattern` | 任意の階層下にあるパターン |
| `prefix*` | プレフィックスマッチ |
| `/name` | ルート直下の `name` のみ |
| `!pattern` | 先に除外したものを再び含める(後に書いたルールが優先。除外したディレクトリの中のファイルは再び含められません) |
| `\#name` / `\!name` | 先頭の `#` / `!` を文字として扱う |

設定ファイルは BOM 付き UTF-8(Windows のメモ帳で保存したもの)でも読み込めます。設定ファイルが見つからない場合は、除外パターンが適用されないことを警告します。

## マニフェストファイル形式

人間にも `sha256sum` 系ツールにも理解しやすい形式です。

```
# ckt.py v1.1.0
# algorithm: sha256
# symlinks: record
# generated: 2026-12-23T10:30:00+00:00
# root: /var/www/myapp
# files: 142
#
# Format: <hash>  <size>  <relative_path>
#
a3f5b2c1d8e9f4a0c7b6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0b9c8d7e6f5a4  1284  app/config.py
directory  0  empty_dir/
91e8d4c2f0a5b7d3...  854  app/main.py
symlink:5f2a...  21  current
...
# signature: hmac-sha256:7c1e09d4...    ← --key-file 指定時のみ
```

- ディレクトリは `directory`、シンボリックリンクは `symlink:<リンク先パスのハッシュ>`、FIFO などの特殊ファイルは `special` として記録します。
- パスに `\`・改行・CR が含まれる行は、先頭に `\` を付けてエスケープします(GNU coreutils と同じ形式)。
- `sha256sum` 形式(`hash  path` / `hash *path`)のファイルも `verify` / `diff` で読み込めます。

## ユースケース

### 1. システム開発の納品ファイル検証
納品時に `generate` でマニフェストを作成し、納品物とともに `ckt.py`、`manifest.ini`、`MANIFEST.sha256` を渡します。後日トラブル時には `verify` で改変有無を確認できます。

### 2. 医療機関・士業など閉域網システムの保守
セキュリティ要件でGitが導入できない環境でも、Python 3.6 以降があれば動作します。USBで持ち込んだスクリプト一つでファイル整合性を確認できます。

### 3. CI/CD パイプラインでのファイル監視
`--report` / `--json` 出力と終了コード(0/1/2/3)を組み合わせて、ビルドアーティファクトや本番デプロイ後のファイル監視に利用できます。

### 4. リリース成果物の改ざん証明
マニフェストファイルをリリースノートに添付することで、ダウンロードした人が完全性を検証できます。マニフェストの SHA-256 をリリースページにも掲載すれば、マニフェストの差し替えにも気づけます(タイムスタンプサービスを併用すると、さらに証拠力が高まります)。

### 5. バックアップの整合性確認
バックアップ取得時にマニフェストを生成しておけば、リストア後に完全に復元できたかを検証できます。

## 終了コード

| コード | 意味 | 用途 |
|---|---|---|
| `0` | 成功・差分なし | `verify` / `diff` で一致 |
| `1` | 差分あり | `verify` / `diff` で不一致 |
| `2` | エラー | 設定ファイル不正、マニフェスト未検出、読み取れないファイルがある など |
| `3` | マニフェスト改ざんの疑い | 署名不一致・署名なし(`--key-file` 指定時)、`--expect-digest` 不一致 |

CI/CD では `if [ $? -ne 0 ]` で異常検知が可能です。

## FAQ

### Q. なぜ `git` を使わないのか?
納品先によってはGit導入そのものができません(共有サーバー、医療系閉域網、お客様社内ポリシー等)。本ツールはそのような環境向けです。Git環境ではGitを使うのが最適です。

### Q. アーカイブ形式(zip/tar) ではダメか?
DBファイルやアップロード済みファイルを毎回除外する手間があり、また「**どのファイルが**変わったか」までを差分表示するのが難しい場面が多いためです。

### Q. ハッシュは何を選ぶべきか?
特別な理由がなければ **SHA-256** を推奨します。改ざん検知のための事実上の標準です。MD5/SHA-1 は衝突攻撃が成立しているため、悪意ある改ざんの検知用途には推奨しません。

### Q. マニフェストごと書き換えられたら?
`generate --key-file` で署名しておけば、鍵を持たない人は正しい署名を作れないため、`verify --key-file` が終了コード `3` で検出します。鍵を使わない場合は、マニフェストの SHA-256 を別の場所に控えておき、`--expect-digest` で照合してください。詳しくは [SECURITY.md](SECURITY.md) を参照してください。

### Q. シンボリックリンクはどう扱われる?
v1.1.0 からは、既定でリンク先を読まずにリンク先のパスを記録します(ルート外のファイルを読むことがなく、リンクの張り替えも検知できます)。v1.0.0 と同じようにリンク先ファイルの内容をハッシュしたい場合は `symlinks = follow` を指定してください。v1.0.0 で作ったマニフェストは自動的に `follow` で検証します。

### Q. 法的証拠力が必要な場合は?
本ツールは「同じか違うか」を確認するものです。「いつ作成されたか」を第三者に証明する場合は、生成したマニフェストファイルに **タイムスタンプ局(TSA)** によるタイムスタンプを付与することを推奨します。

## 開発
### テストの実行
```bash
python tests/test_ckt.py -v
```

GitHub Actions で Linux / Windows / macOS × Python 3.8〜3.13 のテストを実行しています。

## ライセンス

[BSD 3-Clause License](LICENSE)

## 開発元

[門王 (monou.jp)](https://monou.jp) — 受託システム開発・Webサイト制作

実務での課題から生まれたツールです。改善提案・PRは歓迎します。

## 貢献

Issue・Pull Request をお待ちしています。

- バグ報告: [Issues](https://github.com/monou-jp/ChksumTree/issues)
- 機能提案: ディスカッションかIssue
- コードコントリビューション: PRをお送りください
