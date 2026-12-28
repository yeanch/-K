# 裸K交易系統 v2.1 PWA + TradingView 盤後自動選股工具

結合既有「裸K交易系統 v2.1 PWA」與「TradingView 盤後自動選股」的輕量整合工具，支援：
- **Windows 本機完整版**：FastAPI + `uvicorn` 直接託管 `index.html`，支援即時盤後選股、批次更新自選收盤價。
- **手機 / Netlify 靜態版（搭配 GitHub Actions）**：每天自動產出 `data/screener_*.json`，手機免開電腦也能瀏覽當日盤後候選名單、套用條件過濾並一鍵帶入檢核。

## 快速啟動（Windows 本機）
1. 雙擊桌面捷徑 **`裸K交易系統 v2.1`**，或雙擊本資料夾的 `start_v21_app.bat`。
2. 伺服器就緒後會自動開啟 `http://127.0.0.1:8000`（關閉黑色終端機即停止）。

## 如何啟用 GitHub Actions + Netlify 手機版自動每日選股
1. 在 GitHub 建立一個新 Repository（公開或私人皆可），將本資料夾檔案推上去（含 `index.html`、`server.py`、`requirements.txt`、`scripts/generate_daily_json.py`、`.github/workflows/daily_screener.yml`、`data/`）。
   > **安全提醒**：你的 Gemini API Key 僅存在個人瀏覽器 `localStorage`，不會也不應放進任何程式碼或 Git 檔案。
2. 到 GitHub Repository 的 **Actions** 分頁，點選 `Daily Post-Market Screener JSON` → 點 **Run workflow** 立即測試產出一次；之後每個平日台股盤後（15:00）與美股盤後（06:30）都會自動更新 `data/*.json`。
3. 到 **Netlify** → `Add new site` → `Import an existing project` → 連結該 GitHub Repository：
   - Build command：留空
   - Publish directory：`.`（根目錄）
4. 部署完成後，用手機打開 Netlify 網址並加到主畫面，即可在「選股」分頁直接讀取每日自動產出的盤後候選名單並即時套用預設篩選條件！
