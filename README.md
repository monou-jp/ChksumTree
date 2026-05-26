# ckt.py

> Gitが使えない納品先のための、Python 1ファイル完結のファイル改ざん検知ツール

[![License: BSD 3-Clause](https://img.shields.io/badge/License-BSD%203--Clause-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.6+-blue.svg)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-none-green.svg)]()
[![Single File](https://img.shields.io/badge/single--file-yes-green.svg)]()

---

## 概要

受託開発でシステムを納品した後、本番環境で意図しないファイル改変が起きていないかを確認するためのCLIツールです。SHA-256などのハッシュ値を全ファイル分まとめた**マニフェストファイル**を生成し、後日それと現在のファイル群を比較することで「どのファイルが変更/追加/削除されたか」を一覧化します。

- Python 3.6 以降
- **標準ライブラリのみ**(外部依存ゼロ)
- **単一ファイル**(`ckt.py` 1つだけ)
- Windows / macOS / Linux 対応

## なぜ作ったか

受託開発の納品先がGitやその他のバージョン管理を使えないケースは珍しくありません。共有レンタルサーバー、医療機関の閉域網、お客様社内の制約環境など。そうした環境で「納品後にファイルが変わっていないか」を後から検証する手段が、意外と整備されていません。

- `sha256sum` は除外パターンを扱えず、`uploads/` や DB ファイルを巻き込んでしまう
- `hashdeep` は便利だがバイナリ配布で、Windows導入や端末への持ち込みに気を使う
- アーカイブ単位の検証だと、DBやアップロードファイルを毎回除外する仕組みが必要で運用しにくい
- 「**どのファイルが**変わったか」までを差分として出したい

これらを「Pythonさえ入っていれば動く、コピペで済む1ファイル」で解決するのが本ツールです。

## 主な機能

- ✅ `.gitignore` 風の除外パターン(`uploads/`、`*.sqlite`、`__pycache__/` などをデフォルトで除外)
- ✅ ハッシュアルゴリズム選択(SHA-256 / SHA-512 / SHA-1 / MD5 / BLAKE2b)
- ✅ 変更 / 追加 / 削除を色分けして一覧表示
- ✅ 空ディレクトリの追跡 (ディレクトリ構造の維持を確認)
- ✅ 拡張子別の統計表示 (`--stats`)
- ✅ 詳細な進捗表示 (`--verbose`)
- ✅ JSON出力モード(CI/CD・他システム連携用)
- ✅ マニフェスト同士の差分比較(`diff` サブコマンド)
- ✅ 終了コードで成否判定(0=一致、1=差分あり、2=エラー)
- ✅ 日本語ファイル名対応(UTF-8)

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

# 2. 必要に応じて manifest.ini を編集(除外パターンの調整)

# 3. マニフェストを作成(納品時にこれを実行)
python ckt.py generate

# 4. 後日、現状と比較して改ざん検知
python ckt.py verify
```

### 出力例

```
File integrity verification
  Manifest : MANIFEST.sha256
  Root     : /var/www/myapp
  Algorithm: sha256
  Checked  : 2026-05-25T10:30:00+00:00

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

## コマンドリファレンス

| コマンド | 用途 |
|---|---|
| `init` | デフォルトの設定ファイル `manifest.ini` を生成 |
| `generate` (`gen`) | マニフェストファイルを生成 |
| `verify` | 現状のファイルとマニフェストを比較 |
| `diff` | 2つのマニフェストファイル同士を比較 |

### 主なオプション

```
python ckt.py generate [--root DIR] [--output FILE] [--algorithm ALGO] [--quiet]
python ckt.py verify   [--root DIR] [--manifest FILE] [--json] [--stats] [--verbose]
python ckt.py diff OLD_MANIFEST NEW_MANIFEST [--json]
python ckt.py --no-color <command>     # ANSIカラーを無効化
```

## 設定ファイル

```ini
[settings]
algorithm = sha256
manifest_file = MANIFEST.sha256

[exclude]
# .gitignore風サブセット
.git/
__pycache__/
*.pyc
uploads/
*.sqlite
*.log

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

## マニフェストファイル形式

人間にも `sha256sum` 系ツールにも理解しやすい形式です。

```
# ckt.py v1.0.0
# algorithm: sha256
# generated: 2026-05-25T10:30:00+00:00
# root: /var/www/myapp
# files: 142
#
# Format: <hash>  <size>  <relative_path>
#
a3f5b2c1d8e9f4a0c7b6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0b9c8d7e6f5a4  1284  app/config.py
directory  0  empty_dir/
91e8d4c2f0a5b7d3...  854  app/main.py
...
```

## ユースケース

### 1. システム開発の納品ファイル検証
納品時に `generate` でマニフェストを作成し、納品物とともに `ckt.py`、`manifest.ini`、`MANIFEST.sha256` を渡します。後日トラブル時には `verify` で改変有無を確認できます。

### 2. 医療機関・士業など閉域網システムの保守
セキュリティ要件でGitが導入できない環境でも、Python 3.6 以降があれば動作します。USBで持ち込んだスクリプト一つでファイル整合性を確認できます。

### 3. CI/CD パイプラインでのファイル監視
`--json` 出力 + 終了コード(0/1/2)を組み合わせて、ビルドアーティファクトや本番デプロイ後のファイル監視に利用できます。

### 4. リリース成果物の改ざん証明
マニフェストファイルをリリースノートに添付することで、ダウンロード者が完整性を検証できます(タイムスタンプサービス併用でさらに証拠力を強化)。

### 5. バックアップの整合性確認
バックアップ取得時にマニフェストを生成しておけば、リストア後に完全に復元できたかを検証できます。

## 終了コード

| コード | 意味 | 用途 |
|---|---|---|
| `0` | 成功・差分なし | `verify` / `diff` で一致 |
| `1` | 差分あり | `verify` / `diff` で不一致 |
| `2` | エラー | 設定ファイル不正、マニフェスト未検出など |

CI/CD では `if [ $? -ne 0 ]` で異常検知が可能です。

## FAQ

### Q. なぜ `git` を使わないのか?
納品先によってはGit導入そのものができません(共有サーバー、医療系閉域網、お客様社内ポリシー等)。本ツールはそのような環境向けです。Git環境ではGitを使うのが最適です。

### Q. アーカイブ形式(zip/tar) ではダメか?
DBファイルやアップロード済みファイルを毎回除外する手間があり、また「**どのファイルが**変わったか」までを差分表示するのが難しい場面が多いためです。

### Q. ハッシュは何を選ぶべきか?
特別な理由がなければ **SHA-256** を推奨します。改ざん検知のための事実上の標準です。MD5/SHA-1 は衝突攻撃が成立しているため、悪意ある改ざんの検知用途には推奨しません。

### Q. 法的証拠力が必要な場合は?
本ツールは「同じか違うか」を確認するものです。「いつ作成されたか」を第三者に証明する場合は、生成したマニフェストファイルに **タイムスタンプ局(TSA)** によるタイムスタンプを付与することを推奨します。

## 開発
### テストの実行
```bash
python tests/test_ckt.py
```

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
