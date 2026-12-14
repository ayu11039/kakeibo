# 家計簿アプリ Ver.14（Python + Flask）

このリポジトリの本体は **Python + Flask + SQLite** で動く家計簿アプリです。Pythonファイル kakeibo.py と templates/、static/ を使います。

## ローカルで起動する

Windowsではリポジトリをダウンロード・展開して、run.bat を実行します。ブラウザーで http://127.0.0.1:5000 を開きます。

手動で起動する場合：

```powershell
python -m pip install -r requirements.txt
python kakeibo.py
```

## 画面・機能

- ホーム：4つの収支サマリー、月選択、カレンダー、カテゴリー別支出、予算残額、ホームカスタマイズ
- 取引履歴：収支の登録・編集・削除・検索・CSV出力
- 支払・予算管理：月全体／カテゴリー別予算、支払予定、貯金目標、カテゴリー・支払方法の管理
- 年間レポート：年間の収入・支出・収支
- バックアップ：SQLiteデータをJSONで出力・復元

## GitHub Pagesについて

GitHub Pagesは静的サイトのホスティングです。サーバー側のPythonやFlaskは実行できません。そのため、https://ayu11039.github.io/kakeibo/ をPython版アプリの実行先にすることはできません。前回追加したブラウザーだけで動く別HTML版は削除し、Python版を正本に戻しています。

## Python版をWeb公開する設定（Render）

リポジトリにはRender用の render.yaml とGunicorn用の wsgi.py を用意しています。

1. Renderにサインインし、GitHubリポジトリ ayu11039/kakeibo からBlueprintを作成します。
2. KAKEIBO_USERNAME にログイン名、KAKEIBO_PASSWORD に長くて推測されにくいパスワードを設定します。
3. Blueprintに表示される料金と内容を確認してから作成・デプロイします。
4. 発行された onrender.com のURLを開き、ブラウザーの認証画面でログインします。

この構成はSQLiteを /var/data/kakeibo.db に置き、Renderの永続ディスクに保存します。Web公開ではBasic認証とCSRF対策を有効にします。Renderの環境変数に秘密鍵を置き、パスワードや秘密鍵をGitHubへコミットしません。

**料金・データ保存の注意：** Renderの無料Webサービスには永続ディスクを付けられません。SQLiteをそのまま置くと再起動・再デプロイでデータが消えるため、この設定はStarterの有料Webサービスと1GB永続ディスクを指定しています。作成前にRenderの最新料金を必ず確認してください。無料のまま実データを保存する用途には使わないでください。

Renderサービスは、アカウントの作成・GitHub接続・料金の承認が必要なため、このリポジトリから自動作成していません。

## データについて

- kakeibo.db とバックアップファイルは .gitignore でGit管理対象外にしています。家計データをリポジトリへ追加しないでください。
- 既存のローカル版データベースをWeb版へ移す場合は、ローカルアプリの「バックアップ」からJSONを出力し、Web版の「バックアップ復元」から読み込んでください。
- Web公開後も定期的にJSONバックアップをPCなど別の場所へ保存してください。
- Web公開用のユーザー名・パスワードは他サービスと使い回さないでください。

## テスト

```powershell
python -m unittest discover -s tests -v
python -m py_compile kakeibo.py wsgi.py
```
