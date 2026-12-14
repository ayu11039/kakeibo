# Web公開（Render）

このアプリはFlask + SQLiteです。RenderではWeb Serviceとして起動し、SQLiteファイルは永続ディスク配下に保存します。

## Render Blueprint

1. Renderにサインインし、New > Blueprintを選択します。
2. GitHubリポジトリ ayu11039/kakeibo を接続します。
3. render.yaml の構成・表示料金を確認します。
4. KAKEIBO_USERNAME と KAKEIBO_PASSWORD に、この家計簿専用の認証情報を設定してデプロイします。
5. KAKEIBO_SECRET_KEY はBlueprintが生成します。GitHubへ秘密情報をコミットしないでください。
6. 発行された onrender.com URLから認証して利用します。

## データ移行

ローカル版の「支払・予算管理」>「データのバックアップ」でJSONを出力し、Web版の同じ画面から復元します。データを確認できるまで元PCのSQLiteとJSONバックアップは保管してください。

## SQLiteと永続化

render.yaml は /var/data/kakeibo.db を指定します。Renderでは永続ディスクを利用できる有料Web Serviceが必要です。永続ディスクを付けないとデプロイや再起動時にローカルファイルが失われるため、Freeプランで実データを保管しないでください。

## 料金の目安

Render公式価格では、0.5 CPU / 512 MB のWeb Serviceは月額7 USD、SSDは1 GBあたり月額0.25 USDです。実際の契約直前に料金ページを再確認してください。

- https://render.com/pricing
- https://render.com/docs/disks
