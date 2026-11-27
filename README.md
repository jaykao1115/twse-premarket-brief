# 台股盤前分析簡報（twse-premarket-brief）

每日週一至週五 **07:00（台灣時間 UTC+8）** 透過 GitHub Actions 自動執行，彙整跨市場夜盤／美股數據、前一交易日盤後檢討與共用策略表單，產出：
1. 完整分析報告：`reports/YYYY-MM-DD/台股盤前簡報_YYYY-MM-DD.md`
2. 單頁直式 9:16 手機版 PDF：`reports/YYYY-MM-DD/台股盤前簡報_YYYY-MM-DD_手機版.pdf`（經機械檢查、文字層檢查與轉圖目視尺寸檢查）
3. 標準觀察股清單：`reports/YYYY-MM-DD/watchlist_YYYY-MM-DD.json`
4. **Telegram 自動推播**：發送重點摘要並夾帶 9:16 手機版 PDF。

## 排程時間
- GitHub Actions Cron：`0 0 * * 1-5`（UTC 00:00 = **台灣時間 08:00**，週一至週五）
- 亦支援於 GitHub Actions 頁面手動點擊 **Run workflow** 立即執行或進行 `dry_run` / `sample_mode` 測試。

## GitHub Secrets 設定（Settings → Secrets and variables → Actions）

### Secrets（必填）
| 名稱 | 說明 |
| --- | --- |
| `GEMINI_API_KEY` | Google Gemini API 金鑰（可於 Google AI Studio 取得） |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot Token（向 `@BotFather` 申請） |
| `TELEGRAM_CHAT_ID` | 接收簡報的 Telegram Chat ID 或群組 ID |

### Secrets（選填：Google 試算表與雲端硬碟連動）
| 名稱 | 說明 |
| --- | --- |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google Service Account 金鑰 JSON 內容（並將該 Service Account Email 共用給你的試算表與 Drive 資料夾） |
| `GDRIVE_FOLDER_ID` | 欲自動備份 Markdown 與 PDF 的 Google Drive 資料夾 ID |

### Variables（選填）
| 名稱 | 預設值 | 說明 |
| --- | --- | --- |
| `GEMINI_MODEL` | `gemini-2.5-pro` | 使用之 Gemini 模型名稱 |
| `POSTMARKET_ARCHIVE_BASE_URL` | *(空)* | 指向盤後檢討專案的 Raw URL（如 `https://raw.githubusercontent.com/<帳號>/twse-postmarket-brief/main/reports`），讓盤前自動回溯前一日檢討 |
| `ENABLE_AI_DISCUSSION_APPEND` | `false` | 設為 `true` 時允許自動追加非重複回覆列至「AI討論」工作表 |

## 本機快速測試
```bash
pip install -r requirements.txt
playwright install chromium

# 免金鑰測試完整 9:16 PDF 排版與嚴格驗證流程
python3 -m src.main --sample --dry-run
```

> 內容僅供研究參考，投資人應自行評估風險
