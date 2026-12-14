# 家計簿アプリ Ver.15（Python + Flask）

**同じPythonアプリ本体を、VS Code開発・Windowsデスクトップ版・Web公開で共通利用します。**  
画面は元のFlask/JinjaテンプレートとCSSを使用します。ブラウザーだけで動く別HTML版には置き換えません。

## 1. VS Codeで開発・実行

### 最初の準備
1. Python 3.10以上とVS Codeをインストールします。
2. GitHubからこのリポジトリをクローンするか、ZIPでダウンロードします。
3. Windowsでは setup_vscode.bat を実行します（.venv と必要ライブラリを準備）。
4. VS Codeでプロジェクトフォルダーを開きます。
5. Python interpreterに .venv を選択します。

### 実行・デバッグ
- ターミナルから：`.venv\Scripts\python.exe kakeibo.py`
- VS Codeの実行とデバッグ：**家計簿 Flask（ローカル）**
- ブラウザー：http://127.0.0.1:5000
- テスト：`.venv\Scripts\python.exe -m unittest discover -s tests -v`

ローカルのSQLiteはプロジェクト直下の kakeibo.db に保存されます。Gitには追加されません。

## 2. Windowsデスクトップアプリ（EXE）

### ビルド
Windowsで build_windows.bat を実行します。PyInstallerが依存ライブラリとテンプレート・CSSをまとめ、dist/Kakeibo/Kakeibo.exe を生成します。

### 利用
1. dist/Kakeibo フォルダーを開き、Kakeibo.exe をダブルクリックします。
2. ブラウザーが自動で起動します。
3. 終了するときは起動した黒いウィンドウで Ctrl+C を押します。

**Kakeibo.exeと_internalフォルダーはセットで必要です。**

EXE版のSQLiteは Windows の %LOCALAPPDATA%\Kakeibo\kakeibo.db に保存します。アプリ本体の更新・再ビルドでデータベースが消えないようにしています。ローカル版（VS Code）とは保存先が異なります。必要に応じてJSONバックアップを介してデータを移行してください。

GitHub ActionsはWindows環境でEXEをビルドしてZIPをArtifactsとして出力します。

## 3. Web公開（Render）

GitHub Pagesは静的サイト用で、Python/Flaskサーバーを実行できません。Python版を公開するにはRenderなどのPython対応Web Serviceが必要です。

このリポジトリには次のファイルがあります：
- render.yaml：Render Blueprint（Web Service・SQLite永続ディスク・環境変数）
- wsgi.py：Gunicornエントリーポイント
- requirements-render.txt：Webサーバー依存
- README-DEPLOY-WEB.md：Web公開とデータ移行の手順

### 公開手順
1. Renderにサインインし、GitHubの ayu11039/kakeibo を接続してBlueprintを作成します。
2. Blueprintに表示されるサービス・ディスク料金を確認します。
3. KAKEIBO_USERNAME と KAKEIBO_PASSWORD に、この家計簿専用の強固な認証情報を入力します。
4. デプロイし、発行された onrender.com のURLからログインします。
5. ローカル版の「支払・予算管理」>「データのバックアップ」でJSONを出力し、Web版で復元します。

Web版ではBasic認証とCSRF対策を有効にし、SQLiteを /var/data/kakeibo.db に保存します。Renderの永続ディスクは有料Web Serviceでのみ利用できます。ディスクなしのFree Web Serviceはファイルが再起動・デプロイで消えるため、実データ保管には使わないでください。料金の目安は Render公式価格で0.5 CPU / 512 MBのWeb Serviceが月額7 USD、1GB SSDが月額0.25 USDです。契約前に必ず公式料金を確認してください。

サービスの作成、GitHub連携、認証情報の登録、料金承認はアカウント所有者による操作が必要です。このリポジトリにはデプロイ設定を準備していますが、Renderサービス自体はまだ作成していません。

## データ保護・移行

- ローカル開発版：プロジェクト直下の kakeibo.db
- Windows EXE版：%LOCALAPPDATA%\Kakeibo\kakeibo.db
- Web版：Render永続ディスクの /var/data/kakeibo.db
- それぞれの間で自動同期はしません。アプリ内のJSONバックアップ／復元で移行してください。
- 既存の kakeibo.db を削除・上書きしないでください。
- 定期的にJSONバックアップを別の場所にも保存してください。
- 家計データ、秘密鍵、パスワードをGitHubへコミットしないでください。

## テスト

```powershell
python -m py_compile kakeibo.py launcher.py wsgi.py
python -m unittest discover -s tests -v
```
