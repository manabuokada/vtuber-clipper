# 問題発生時の通報先・障害対応ランブック

切り抜きチャンネルの定常運用における「外部からの削除・修正要請」および「内部システムの異常検知」に関する設定・対応手順です。

---

## 1. 外部向け通報窓口（専用 Google フォーム）の整備

個人メールアドレスを露出させず、元配信者様・権利者様・視聴者様から安全に連絡を受け取るため、**専用の Google フォーム**を窓口として運用します。

### フォーム作成時の推奨項目
1. **対象動画の URL またはタイトル**（必須・記述式）
2. **ご依頼種別**（必須・ラジオボタン）
   - 動画の削除依頼
   - タイトル／概要欄／クレジット表記の修正依頼
   - ガイドライン変更・切り抜き許可取り消しのご連絡
   - その他のお問い合わせ
3. **依頼者様の区分**（必須・ラジオボタン）
   - 元配信者様ご本人 / 運営・権利者様 / 視聴者様
4. **詳細内容**（任意・段落）
5. **返信が必要な場合の連絡先**（任意・記述式。フォーム自体のメールアドレス自動収集は OFF 推奨）

### ローカル設定への反映
フォーム作成後、公開用 URL をローカル専用の `config/settings.yaml`（`.gitignore` 対象）へ記入します（テンプレートは `examples/settings.example.yaml` 参照）。

```yaml
contact:
  url: "https://docs.google.com/forms/d/e/<YOUR_FORM_ID>/viewform"
  notice_template: |
    ※元配信者様・権利者様からの削除・修正のご依頼はこちら
    {contact_url}
  require_on_upload: true
```

- `upload_youtube.py` は `contact.url` が未設定の場合、誤投稿防止のためエラー停止します。
- 設定済みの場合、概要欄へ未記載であれば自動的に定型文が末尾へ追記されます。
- あわせて YouTube チャンネル本体の「概要」タブにも同一のフォーム URL を掲載してください。

### フォーム回答 → Discord Webhook 即時通知（GAS サンプル）
Google フォームのメニュー「スクリプト エディタ（Apps Script）」へ以下を貼り付け、トリガーに **「フォーム送信時（`onFormSubmit`）」** を設定すると、受信を見逃さずに即時把握できます。

```javascript
function onFormSubmit(e) {
  const webhookUrl = PropertiesService.getScriptProperties().getProperty("DISCORD_ALERT_WEBHOOK_URL");
  if (!webhookUrl) return;

  const responses = e.response.getItemResponses();
  const lines = responses.map(function (r) {
    return "**" + r.getItem().getTitle() + "**: " + String(r.getResponse() || "(未入力)");
  });

  const payload = {
    embeds: [
      {
        title: "[要確認] 削除・修正依頼フォームに新規回答がありました",
        description: lines.join("\n").slice(0, 3800),
        color: 15548997 // Red
      }
    ]
  };

  UrlFetchApp.fetch(webhookUrl, {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(payload)
  });
}
```

> ※ Webhook URL はコードへ直書きせず、Apps Script の「プロジェクトの設定 → スクリプト プロパティ」に `DISCORD_ALERT_WEBHOOK_URL` として保存してください。

---

## 2. 削除・修正要請を受信した際の対応フロー

1. **最優先で初動対応（非公開化または削除）**
   - 元配信者様・権利者様からの削除要請を確認した場合、**まずは即座に対象動画を YouTube Studio から非公開または削除**します。
2. **許諾証跡・ガイドラインの再確認**
   - `work/evidence/<channel_id>/` に保存されている取得当時のガイドライン証跡および最新のチャンネル／動画概要欄を確認し、規約変更や解釈相違の有無を特定します。
3. **対象チャンネルのステータス見直し**
   - 切り抜き許可の取り消しや条件変更があった場合は、ローカルの `config/channels.yaml` から対象チャンネルを除外・停止し、今後の自動探索でも再追加されないよう必要に応じて `config/settings.yaml` の `discovery.extra_exclude_keywords` へ追記します。
4. **再発防止・連絡**
   - 返信先が記載されている場合は対応完了を丁寧に返信し、原因がテンプレートや抽出ルールにある場合はリポジトリ側を修正します。

---

## 3. 内部向け異常アラート先と障害復旧手順

### 通知先設定（`config/settings.yaml`）
```yaml
notifications:
  notify_webhook_url: "https://discord.com/api/webhooks/..."  # 通常のアップロード完了通知
  alert_webhook_url: ""  # 未設定時は notify_webhook_url へ自動フォールバック
```

定例バッチや外部スクリプトから手動・自動でアラートを送る場合：
```bash
./.venv/bin/python scripts/publish/notify_alert.py \
  --title "定例実行エラー" \
  --message "エラー詳細を記載" \
  --action "復旧手順を記載"
```

### 平時の疎通監視（サイレント疎通チェック＆週次ハートビート）
障害発生時に初めて「Webhook や Google フォームが死んでいた」と気付くサイレント障害を防ぐため、以下の 2 段階チェックを定期運用に組み込みます。

1. **毎回サイレント疎通チェック（メッセージ非送信・ノイズゼロ）**:
   ```bash
   ./.venv/bin/python scripts/publish/notify_alert.py --check
   ```
   - Discord Webhook へ `GET` リクエストを送り（チャンネル投稿なし）、HTTP 200 で有効か検証します。
   - あわせて `contact.url`（専用 Google フォーム URL）が HTTP 200 で公開中か検証します。
2. **週 1 回の生存確認レポート（ハートビート送信）**:
   ```bash
   ./.venv/bin/python scripts/publish/notify_alert.py --heartbeat
   ```
   - 毎週日曜など週 1 回だけ `--check` 結果と `yt-dlp` バージョンを 1 通の `INFO`（異常時は `WARNING`）通知として送信し、「通知自体が届いていること」を確認します。

### 主な異常と復旧手順
| 異常種別 | 典型的なエラー | 復旧手順 |
|---|---|---|
| **OAuth 7 日間失効** | `invalid_grant` / `RefreshError` | ローカルで `./.venv/bin/python scripts/publish/upload_youtube.py --auth-and-lock` を実行して再認証する。テスト公開状態が続く場合は Google Cloud Console でアプリ公開ステータス見直しも検討する。 |
| **YouTube API クォータ超過** | `HttpError 403 quotaExceeded` | 太平洋時間 0:00（日本時間 16:00/17:00）のリセットまでアップロードを停止し、翌回に再実行する。 |
| **通報先未設定エラー** | `外部向け通報先（contact.url）が未設定` | `config/settings.yaml` の `contact.url` に専用 Google フォーム URL を設定して再実行する。 |
| **yt-dlp 取得失敗** | フォーマット欠損・抽出エラー | `yt-dlp` のバージョン更新状況を確認し、再現ログを添えて対応する。 |
