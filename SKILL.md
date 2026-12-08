---
name: srt
version: 1.19.0
description: >
  影片/音檔一鍵產出校正後的繁體中文字幕（YouTube 下載 → ASR → 預處理 → LLM 校正 → 後處理）。
  當用戶提到「做字幕」「跑字幕」「產字幕」「字幕 xxx」「srt」「這個影片要上字幕」「上字幕」，
  或給了 YouTube 連結、影片/音檔路徑並暗示需要「帶時間軸的字幕」時使用。
  也適用於用戶要求「更新術語」「學習術語」「術語表」時（--learn 模式）。
  不要用於：要「忠於原話的整理短文/文字稿（非字幕、無時間軸）」（用 speech-to-prose）、
  已有 SRT 只想潤稿（用 subtitle-polisher）、翻譯（用 translator 類 skill）。
---

# SRT — 一鍵字幕 Pipeline

將影片或音檔轉成校正後的台灣繁體中文 SRT 字幕。全程自動化，用戶只需提供 YouTube 連結或本地檔案路徑。

## Pipeline 總覽

```
YouTube 連結 或 本地影片/音檔
  ↓ Step 0 (if YouTube): yt-dlp 下載影片
  ↓ Step 0.5: 畫面截圖 OCR（影片必跑）＋投影片檔術語（有給才抽）
本地影片檔
  ↓ Step 1:  subtitle.sh (Breeze ASR)          ← 先跑完這個
  ↓ Step 1': vibevoice_asr.py (VV ASR)         ← 再跑；本地 VV 不可與 Step 1 並行（搶同一個 wav）
                                                  雲端 VV（cloud_asr.sh --vv）可與本地 Breeze 並行
原始 SRT (.srt) + VV JSON
  ↓ Step 1.5: srt_hallucination_fix.py (幻覺偵測+自動修復)
  ↓ Step 2a: srt_preprocess.py → _2a_preprocessed.srt
  ↓ Step 2b: Agent subagent (Sonnet) 逐段校正 + VV 交叉參考
  ↓         srt_merge_segments.py 合併（內建條數/時長 gate，fail 自動重派）→ _2b_corrected.srt
  ↓ Step 2c: 複查 + srt_postprocess.py → _2c_reviewed.srt → _2c_final.srt
  ↓ Step 3: 術語學習
術語表自動成長
  ↓ Step 4 (if 有影片檔): ffmpeg 合併字幕進影片
字幕影片 (_sub.mkv)
```

## 檔案路徑

所有 pipeline 腳本位於：
```
# 路徑可用環境變數覆寫；未設時 fallback 到 $HOME 下的慣例位置。
# 開源使用者：把 SRT_DATA_DIR / SRT_TERMS / SRT_VV_SCRIPT 指到自己的位置即可（見 README）。
SKILL_DIR="${SRT_SKILL_DIR:-$HOME/.claude/skills/srt}"
SUBTITLE_DIR="${SKILL_DIR}/scripts"
CORRECT_DIR="${SUBTITLE_DIR}/srt_correct"
# 私人術語表與媒體產物留在 user workspace（不在 skill repo）
DATA_DIR="${SRT_DATA_DIR:-$HOME/Documents/For_Claude/scripts/subtitle}"
TERMS="${SRT_TERMS:-${DATA_DIR}/srt_correct/terms_austin_v2.txt}"

${SUBTITLE_DIR}/
├── subtitle.sh                          # Step 1: ASR
├── vv_longaudio.py                      # Step 1': VV 長音檔自動切段+合併（含 GPU flock）
├── stage_timer.py                       # 分段計時：run/start/end/summary → ${VIDEO_DIR}/_timing.jsonl
├── seg_watchdog.py                      # Step 2b/2c 平行 subagent 監看：到齊 exit 0、逾時 exit 3 列出卡住的段
├── srt_correct/
│   ├── srt_correct_prompt.txt           # LLM system prompt
│   ├── srt_preprocess.py                # Step 2a: 機械性預處理
│   ├── srt_prepare_segments.py          # Step 2b: 切分 + system prompt 組裝 + VV/caption ref
│   ├── srt_prompt_files.py              # Step 2b/2c: 規則與術語拆檔＋讀取驗證碼＋回條檢查（防 Read 截斷）
│   ├── srt_merge_segments.py            # Step 2b: 合併 + 結構性品質 gate（含回條）+ metrics
│   ├── srt_prepare_review.py            # Step 2c: 抽未變動條目＋組複查 prompt（同樣拆檔＋驗證碼）
│   ├── srt_postprocess.py               # Step 2c: 後處理（強制拆句等，--terms 指向 DATA_DIR）
│   ├── srt_strip_commentary.py          # Step 2c: 清掉複查 subagent 殘留的判斷文字
│   ├── srt_learn_terms.py               # Step 3: 術語學習（diff 統計 + 已收錄判斷）
│   └── terms_austin_v2.txt              # 講者術語表實際位於 ${DATA_DIR}/srt_correct/
```

## GPU 資源互斥表（MLX / Apple Silicon）

| 組合 | 可否並行 |
|------|---------|
| Breeze ASR + VibeVoice | ❌ 不可 — **兩者搶同一個 `<影片檔名>.wav`**（`subtitle.sh` 清理會刪掉它，`vibevoice_asr.py` 抽取同一路徑）。已出事兩次（2026-07-17 技術分析-6月-03：Breeze 只轉出 4.6/51.8 分鐘；2026-08-01 淡定 2026）。**先跑完 Breeze 再啟動 VV**；根治（各自獨立 wav 檔名）未實作。記憶體層面兩者確實不會 OOM（wiki `subtitle-pipeline` 第 313 行），但那不涵蓋這個搶檔 race |
| 本地 Breeze + **雲端** VibeVoice（`cloud_asr.sh --vv`） | ✅ 可 — 雲端版直接讀影片（唯讀），在自己的 `mktemp` 暫存資料夾轉 `.flac`，不碰 `<影片檔名>.wav`；輸出是 `<basename>_vibevoice.*`，與 Breeze 的 `<basename>.srt` 不同名。2026-09-30 10 分鐘演練實測（RunPod）：Breeze 45 秒、雲端 VV 3 分 33 秒同時完成，兩邊產出完整。**長片（≥ 3 小時）預設走這個組合**，VV 簡報與 Q&A 全片都跑，不再因為本地 VV 太久只跑前段 |
| 兩個 VibeVoice instance | ❌ 不可（vv_longaudio.py 內建 flock 鎖強制序列） |
| 兩部影片同時跑 ASR（2×Breeze+2×VV） | ❌ 不可 — 多影片時 ASR 階段逐部排隊，前一部進入 Step 2 後下一部才開始 ASR |
| RapidOCR（Step 0.5，預設）+ 任一 ASR | ✅ 可（RapidOCR 純 CPU，不搶 MLX GPU） |
| VLM caption（Step 0.5，`--engine ollama/mlx`）+ 任一 ASR | ❌ 不可（VLM 走 GPU，須等 ASR 全部完成） |
| Step 2b/2c subagent（雲端）+ 任何本地 GPU 工作 | ✅ 可 |

## 背景啟動 + 等待契約

長時間背景 job 必須用工具層的 `run_in_background:true` 跑純命令，例如 `cd "${VIDEO_DIR}" && python3 ...`。被啟動的命令內任何地方都不得 inner-backgrounding / daemonize：不得 `nohup`、結尾 `&`、`setsid`、spawn-and-exit wrapper。否則 harness 只會追蹤到啟動器，完成通知會提早假觸發。

每個背景 job 啟動前先 `touch "${VIDEO_DIR}/.<stage>.launch"`（或記錄同等啟動時刻）。正常路徑是收到 harness 對真進程的完成通知後，立刻跑 `scripts/check_stage_artifacts.py --marker <marker> <type>:<path> ...` 做 strict 產物驗證，checker 回 `ready` 才往下。通知只是正常觸發訊號，不是硬性 gate；通知可能漏/丟，且「檔存在」不等於有效。本 repo 已有 mlx_whisper 0-byte SRT fail-loud 前例（README fail-loud、`subtitle.sh strict_srt_count`）。沉默或沒通知不得阻塞：主動查進程/log 並跑 checker 回查；checker 已判 `ready` 時即可據此收尾（必需階段）或記 warning 跳過（選用階段），絕不因等不到通知而無限等。status-checker 也會要求預期產物 newer than marker，避免撿到上一輪舊產物。

必需/選用語義：
- Breeze ASR 是必需階段。產物無效，或進程消失且沒有有效 SRT，必須 hard-fail。
- VibeVoice 是必需的交叉參考（2026-10-07 用戶定案：「VV 很重要，不太能不跑」）。進程消失但沒有有效 VV SRT/JSON 時，擷取 log/exit code 查原因、修好重跑；雲端失敗就同時開本地 `vv_longaudio.py` 保底（兩邊輸出檔名要分開，例如本地用 `_vibevoice_local.*`）。**至少一份 VV 通過檢查前不開始 Step 2b**。絕不無限等：沒進度就主動查進程/log 處理，而不是跳過。
- OCR/caption 依 slide-ref 是否為本次必要輸入比照處理；選用 caption 失敗時記 warning 並略過 caption ref。

並行邊界按引擎判斷：**Breeze 與本地 VibeVoice 不可並行**——兩者搶同一個 `<影片檔名>.wav`，見上方互斥表；本地 Breeze 與雲端 VV（`cloud_asr.sh --vv`）可並行（記憶體層面確實不會 OOM，但那不涵蓋搶檔 race）；RapidOCR（純 CPU）可與 ASR 並行；VLM caption（`--engine ollama/mlx` 或顯式 VLM model）必須序列在 GPU ASR 之後，不能籠統宣稱 Step 0.5 可與 ASR 並行。

`ScheduleWakeup` 是 Pro CC（主 session）專屬，用於 quota-wait 或顯式 resume。Codex / 本地 worker 不能呼叫；背景等待只能留下可續產物或 retry marker，然後用手動/status 回查恢復。

## 執行步驟

### 解析用戶意圖

從用戶訊息中判斷輸入類型，三種路徑：

| 輸入 | 判斷方式 | 起始步驟 |
|------|---------|---------|
| YouTube 連結 | 包含 youtube.com 或 youtu.be | Step 0（下載）→ Step 1 → Step 2 |
| 本地影片 | .mp4 / .mkv / .mov / .webm 等 | Step 1（ASR）→ Step 2 |
| 本地音檔 | .mp3 / .wav / .m4a / .flac 等 | Step 1（ASR，subtitle.sh 自動處理音檔格式）→ Step 2 |

其他參數：
- **ASR 模式**：預設 Breeze（`--breeze`）。用戶提到 whisper / 英文內容 / 非中文 → 用 Whisper（不加 `--breeze`）
- **ASR 引擎**：**預設 `mlx`（本地 Apple Silicon）**。用戶提到「跑雲端」「上雲」「M1 Max 不在」→ `--engine=cloud`（**Vast 優先、RunPod 備援**，2026-09-30 用戶定案）；明確說「用 vast」「上 vast.ai」→ `--engine=vast`、明確說「用 runpod」→ `--engine=runpod`，**明確指定就只用那一家、不自動換**（Vast.ai 段見下）
  （也可用 `SRT_ASR_ENGINE` 環境變數）。
  **換家規則**：`cloud` 先跑 Vast，只有 Vast 以結束碼 **75**（沒有可用機器：搜不到報價、開機失敗、SSH 就緒次數用完、CUDA 不可用，且開過的機器都已確認刪除）結束時才改跑 RunPod。辨識開始後的錯誤、或 Vast 機器刪不掉（可能還在計費）都**不換家**。Vast 單台 SSH publickey 被拒改為換下一台（帳號金鑰已確認正確，2026-09-30 維吉尼亞主機被拒、台灣主機一次通過）。
  雲端接 `--breeze` 與不帶旗標的 large-v3（1.10.1 起 subtitle.sh 會送 `--largev3`；
  之前沒送旗標才被拒，不是雲端不支援）；`--turbo` 雲端仍直接報錯。
  large-v3 雲端跑的是 faster-whisper CT2 FP16，正常語音段與本地位元組級相同（n=1 clip，見 CHANGELOG 1.10.0）。
  ⚠️ **雲端輸出與本地不等價**：Breeze 跨側文字差 2.07%（兩邊各自跑兩次都逐位元組相同）、
  VibeVoice 跨側 **10.6%**、雲端自噪 1.8%（皆為兩側都 `s2twp` 後的口徑）。
  差異是穩定的實質差異不是雜訊，且**不知道哪邊比較對**。要用雲端請先確認用戶知道這件事。
  一支 50 分鐘的影片約 US$0.05-0.15。設定見 `docs/CLOUD-ASR-SETUP.md`。
  **Vast.ai**（2026-09-03 起）：用戶說「用 vast」「上 vast.ai」→ 加 `CLOUD_ASR_PROVIDER=vast`。先搜報價再開
  （預設 RTX 5090、每小時上限 0.6 美元、依「GPU 時數＋流量」預估總費用排序、只挑固定 IP 主機 `static_ip=true`、排除 CN/VN 與 137.175./207.246.98./144.202.115. 這些「IP 在美國、
  機器在中國、拉不到 Docker Hub」的網段），映像用 Vast 自家 py312 版。起不來（死狀態、拉映像 5 分鐘沒進度）
  就當直連沒生成換下一台，受 `MAX_POD_ATTEMPTS` 限制。憑證 `VAST_API_KEY` 或 `~/.config/vastai/vast_api_key`，
  需要 `vastai` CLI 且帳號已掛 SSH 公鑰。收屍：`bash scripts/vast_reap.sh`（只列出）／`--kill-older-than 30`／`--kill-all`。
  `hallucination_fallback.sh` 與 `srt_hallucination_fix.py` 同樣認 `SRT_ASR_ENGINE=vast`。
  **社群雲**：用戶說「use community runpod」「用社群雲」→ 加 `RUNPOD_CLOUD_TYPE=COMMUNITY`（4090 0.34 美元／小時，
  安全雲 0.74）。開機走 `runpodctl --public-ip`（需本機裝 runpodctl）。回 `graphql error: no longer any instances`
  就加 `RUNPOD_GPU_TYPE_ID="NVIDIA GeForce RTX 5090"` 重試一次，再沒有就退回安全雲。
- **術語表**：預設 `terms_austin_v2.txt`。用戶指定其他講者 → 尋找對應術語表
- **投影片文字**：用戶提供投影片檔（.txt 純文字、.pptx/.ppt PowerPoint，或 .pdf）→ 啟用 Step 0.5 抽取本集術語
- **特殊要求**：`--learn`（術語學習）、`--bilingual`（雙語輸出）
- **韓文字幕**：用戶說「翻成韓文」「韓文字幕」→ 拿校正完的 `_2c_final.srt` 跑
  `scripts/srt_translate_ko.py run <srt> --out-dir <dir>/ko --glossary "$SRT_KO_TERMS"`，再 `assemble` 組回。
  走 `claude -p`（訂閱額度）、每批 80 條帶前後文 6 條、4 批並行，1541 條約 10 分鐘。時間軸不動，
  模型可在相鄰條之間搬內容（韓文動詞在句尾）。`assemble` 同時產出 `<名稱>_中韓對照.txt`（每條：時間 HH:MM:SS／中文／韓文，條間空一行；2026-10-09 起內建，之前是手做、技術分析-9月-01 漏給被用戶抓到），交付時韓文字幕與對照檔一起給。完成後回報 `.qc.txt` 五項計數，並提醒沒有韓文母語者把關。手修韓文字幕時，要連 `ko/batch_*.json` 一起改，否則重跑 `assemble` 會把修正蓋回去。
  術語表 `SRT_KO_TERMS`（中<TAB>韓<TAB>備註）因人而異不進 repo；Austin 的在 For_Claude `scripts/subtitle/srt_correct/terms_austin_ko.txt`。
- **LLM 模式**：預設 Sonnet subagent（雲端）。用戶提到 `--local` / 「用本地」/ 「離線」→ 用 Ollama gemma4:26b。需要 Ollama 已啟動且 gemma4:26b 已拉取

### quota gate（雲端 LLM 自動前置）

用戶不需要另外說 `agent-orch`。只要走預設 Sonnet subagent 路徑，在 Step 2b/2c 發起 Claude subagent batch 前先執行：

```bash
/Users/fredchu/bin/agent-orch quota check --provider claude --threshold 85 --on-error fail-open --json
```

- exit 0 / `decision=="allow"`：照原 pipeline 發起 subagent。
- exit 2 / `decision=="wait"`：Pro CC（主 session）呼叫 `ScheduleWakeup` 到 JSON 的 `resume_at`，wake prompt 要寫明從 `${VIDEO_DIR}` 既有 `_seg_*`、`_seg_*_corrected.srt`、`_2b_corrected.srt` 等產物 resume；醒來先重跑 quota check，再只補未完成段。Codex / 本地 worker 不呼叫 `ScheduleWakeup`，只留下可續產物或 retry marker。
- `decision=="probe_failed"`：按 `retry_at` 或 `retry_after_seconds` 短延遲重試一次，不把它當成 5h reset。
- `extra_usage.state` 為 `disabled`/`exhausted`：降低雲端 batch concurrency，或改用 `--local` 路徑；不要等不存在的 reset。
- `--local` / Ollama 路徑不需要 Claude quota gate。

### 工作目錄設定（每部影片必做）

所有產出檔案放進 `media/<簡短名稱>/`，不要散落在根目錄。

1. 從影片標題取一個簡短資料夾名：去掉 YouTube ID、去掉副檔名、截斷過長標題
   - 例：`20260311-驚不驚喜 [CkzcQfVr5ow].mkv` → `20260311-驚不驚喜`
   - 例：`投資組合-2月-03 [DZ5LgiWOPZ8].mkv` → `投資組合-2月-03`
   - 例：YouTube 標題 `用Claude Code自动做Skill的万能配方` → `用Claude-Code自动做Skill`
2. 建立目錄：

```bash
VIDEO_DIR="${DATA_DIR}/media/<簡短名稱>"
mkdir -p "${VIDEO_DIR}"
```

3. 後續所有步驟的 `<工作目錄>` 都用 `${VIDEO_DIR}`

### 分段計時（每部影片必做，2026-09-29 起）

每個階段都要記進 `${VIDEO_DIR}/_timing.jsonl`，完成後回報印出總表。目的是之後逐段找瓶頸、改良加速（2026-09-29 回頭查耗時，只能靠檔案 mtime 拼湊，唯一有計時的 Breeze log 還被清理刪掉）。

```bash
# 每次都寫完整指令，不要存成 TIMER="python3 ..." 變數再 ${TIMER} 呼叫：
# harness 的 shell 是 zsh，不做字詞切分，會把整串當指令名 → no such file（2026-09-30 演練實測）
# 能包成單一指令的階段：把原指令整個接在 -- 後面，結束碼原樣傳回，背景跑也適用
python3 "${SUBTITLE_DIR}/stage_timer.py" run --workdir "${VIDEO_DIR}" breeze -- ./subtitle.sh "${VIDEO_DIR}/<影片>" --breeze
# 包不成單一指令的階段（Agent subagent 批次、主 session 的查證判斷）：前後各記一筆
python3 "${SUBTITLE_DIR}/stage_timer.py" start --workdir "${VIDEO_DIR}" correct_2b
python3 "${SUBTITLE_DIR}/stage_timer.py" end   --workdir "${VIDEO_DIR}" correct_2b   # 失敗加 --status failed
python3 "${SUBTITLE_DIR}/stage_timer.py" summary --workdir "${VIDEO_DIR}"             # 完成後回報用
```

- 原本是 `cd X && python3 ...` 的，寫成 `cd X && python3 "${SUBTITLE_DIR}/stage_timer.py" run --workdir ... <stage> -- python3 ...`；`run` 是前景阻塞，不違反「背景啟動＋等待契約」
- 階段名固定用這組，跨影片才能比：`download`、`ocr`（重跑記 `ocr_rerun`）、`breeze`、`vv`、`hallucination_fix`、`preprocess`、`prepare_segments`、`correct_2b`（派出到全部回來）、`merge`（重派另記 `correct_2b_retry`）、`review_2c`（派出到全部回來）、`postprocess`、`noun_check_2d`、`mux`、`learn_terms`
- 在等某階段時空轉（例如 VV 跑完還在等 OCR 重跑），不另記；總表上兩段的起訖時間自然看得出來

### Step 0 (YouTube only): 下載影片

只有輸入是 YouTube 連結時才執行這步。本地檔案直接跳到 Step 1。

```bash
yt-dlp -f "bestvideo[height<=1080]+bestaudio/best" \
  --merge-output-format mkv \
  --output "${VIDEO_DIR}/%(title)s [%(id)s].%(ext)s" \
  "<YouTube URL>"
```

本地檔案的處理：把影片/音檔複製進 `${VIDEO_DIR}`（如果已經在裡面就不用；用 cp 不用 mv，不動用戶原檔）：
```bash
cp "<原始路徑>" "${VIDEO_DIR}/"
```

> **影片還在 YouTube 端轉檔時（`We're processing this video. Check back later.`）一律架 watchdog 輪詢，不要停下來問用戶**。
> 先拿一支已知可下載的影片跑同一條指令做對照，確認是影片端而非 yt-dlp 端的問題；
> 然後用 Bash `run_in_background` 的 `until` 迴圈（等單一條件成立＝單次通知，不要用 Monitor）
> 每 2 分鐘探一次 metadata、上限約 60 分鐘。判定條件驗**輸出內容含影片 ID**，不要只驗 exit code；
> 成功與耗盡都要有明確訊號，沉默不得代表任何狀態。**每輪狀態落盤**——CC 的半小時 reap 波次
> （約 :06/:36）會 SIGTERM 背景進程樹，被砍時靠狀態檔判斷跑到哪、直接續開。
> 抓到後自動接完整 pipeline，不要再問一次。同時告知用戶：有原始檔的話給路徑可跳過下載。

說明：
- 直接下載到 `${VIDEO_DIR}`，不使用暫存目錄（避免 cwd 被刪除導致背景任務崩潰）
- 檔名格式：`影片標題 [影片ID].mkv`
- 下載完成後，用 `${VIDEO_DIR}` 內的 mkv 檔案路徑繼續 Step 1
- 影片檔在 pipeline 結束後保留，不要刪除

### Step 0.5: 畫面 Caption 擷取（依引擎決定並行）

從影片畫面自動擷取帶時間戳的 caption，供 Step 2b 校正時作為視覺語境參考。

**執行時機**：RapidOCR / Apple Vision 是 CPU 或平台 OCR，可與 Step 1（ASR）和 Step 1'（VV）並行。`--engine ollama` / `--engine mlx` 或顯式 VLM model 會吃 GPU，必須等 Step 1 和 Step 1' 完成後、Step 2a 之前或之後再跑。

**輸入是影片時，畫面自動擷取一律要跑，有沒有給投影片檔都一樣**（2026-10-09 用戶定案）。投影片檔只給全局術語、對不到時間點；畫面擷取才有逐段的 `_slide_captions.json`，講者臨時切去看盤的個股代號也只在畫面上。兩者並用。音檔輸入才沒有畫面可擷取。

**如果用戶提供了投影片檔**，另外把它抽成全局術語表：

> **精簡版術語自動沿用（2026-10-09 起）**：一份投影片常跨好幾集（技術分析 9 月＝9月-01、02…）。第一集做完後若人工整理過精簡版，
> 存成 `${DATA_DIR}/srt_correct/slide_terms_curated/<投影片 sha256 前 12 碼>_<名稱>.txt`（`shasum -a 256 <投影片> | cut -c1-12`）。
> 之後再給同一份投影片，`--curated-dir` 會按內容指紋命中、直接輸出精簡版、不重抽（stderr 印「使用精簡版術語」）。
> 檔名改了、搬了位置照樣認得；投影片內容一改指紋就變，不會誤用舊的。完成回報時要講這次用的是精簡版還是現抽。

**用戶沒給投影片檔時，先用影片標題找精簡版**（2026-10-09 起；用戶問「我忘記傳投影片怎麼辦」）。檔名 `_` 後面是系列名，
比對時忽略所有空白（含全形空白）；系列名是影片標題的開頭、且下一個字是 `-` 或剛好結束才算命中（`技術分析-1月` 不會配到 `技術分析-10月-01`）：

```bash
CURATED=$(python3 "${SUBTITLE_DIR}/srt_extract_slides.py" --lookup-title "<影片標題>" \
    --curated-dir "${DATA_DIR}/srt_correct/slide_terms_curated") && \
    cp "$CURATED" "${VIDEO_DIR}/<檔名>_slide_terms.txt"
```

- 命中（exit 0）：照常把它當 `--slide-terms` 用，完成回報第一行就講「這次沒給投影片，沿用了 `<系列名>` 的精簡版術語」
- 沒命中（exit 1）：照常跑完（畫面截圖本來就一定跑），完成回報要提醒「這集沒有投影片術語，有的話給我，可以補跑校正」。
  標題看起來是 Austin 課程（技術分析／投資組合／家教班系列）卻沒命中時，提醒要更明顯——那多半是新的一份投影片還沒給
- `.txt`（純文字）→ 直接當術語表用
- `.pptx` / `.ppt`（PowerPoint）→ 用 `srt_extract_slides.py` 抽**兩層**：OOXML 文字（遞迴 group/table/text_frame + 備註，去重）＋內嵌圖片的 RapidOCR 文字。跳過 ffmpeg/幀去重/VLM：
  ```bash
  python3 "${SUBTITLE_DIR}/srt_extract_slides.py" "<投影片.pptx>" -o "${VIDEO_DIR}/<檔名>_slide_terms.txt" \
      --curated-dir "${DATA_DIR}/srt_correct/slide_terms_curated"
  ```
  輸出含 `# 螢幕 OCR 文字（原始）` 區塊（僅在有圖且 OCR 成功時）。**圖片層不可省**：K 線／看盤截圖裡的 ticker 與指標名在 XML 完全不存在（2026-07-15 實測 `67月.pptx`：8 圖補回 152 行，PLTR／MA300DIST／CME_MINI／NASDAQ／NQ／EURUSD 只在像素層）。頁碼與純數字行（圖表的價格／日期刻度，如 `162.50`、`2024`）兩層都自動濾掉，與 PDF 同一個過濾器（2026-10-09 起；9 月投影片 618→375 行，濾掉的 243 行全是刻度與頁碼）。RapidOCR 未安裝或 OCR 失敗只印 warning、照常輸出 XML 文字（OCR 是加分不是必需）。成本約 1 秒/圖。
- `.pdf`（Google 簡報匯出、財經M平方等講義）→ 同一支腳本，同樣兩層：`pdftotext` 文字層＋`pdftoppm` 每頁渲染後的 RapidOCR 文字（圖表標題、指標名只在像素層）。頁碼與純數字行（如 `55.4`）自動濾掉。需要 Poppler（`brew install poppler`）；缺 `pdftoppm` 或 OCR 失敗只印 warning、照常輸出文字層。2026-09-23 實測群益 59 頁：文字層 124 行＋OCR 1143 行，約 1.5 秒/頁：
  ```bash
  python3 "${SUBTITLE_DIR}/srt_extract_slides.py" "<投影片.pdf>" -o "${VIDEO_DIR}/<檔名>_slide_terms.txt" \
      --curated-dir "${DATA_DIR}/srt_correct/slide_terms_curated"
  ```
  PDF 和 pptx 都沒有時間戳，所以影片照樣要跑下面的自動擷取拿 `_slide_captions.json`（逐段畫面參考），兩者並用。

**自動擷取**（輸入是影片就跑；有投影片檔時 `--output` 要換名字，例如 `<檔名>_video_slide_terms.txt`，別蓋掉投影片抽出的 `_slide_terms.txt`）：

```bash
cd "${VIDEO_DIR}" && python3 "${SUBTITLE_DIR}/srt_extract_slides.py" \
    "${VIDEO_DIR}/<影片或音檔名>" \
    --caption --interval 60 \
    --output "${VIDEO_DIR}/<檔名>_slide_terms.txt"
```

產出：
- `<檔名>_slide_captions.json`：帶時間戳的 caption 陣列，格式 `[{time_s, caption, terms}, ...]`
- `<檔名>_slide_terms.txt`：全局術語表（向下相容）

腳本內部流程：ffmpeg 每 60 秒截一幀 → imagehash 去重 → OCR/VLM 抽術語 → 輸出。

> **去重門檻（hard rule，三次實測後 2026-09-18 入典）**：`--threshold` 預設 8 只適合「換頁時整個版面都變」的投影片。
> **畫面骨架固定的素材一律 `--interval 20-30 --threshold 2-3`**——看盤軟體切個股（TradingView／Tiger Trade）、
> 實務操作教學、講者全程停在同一份 PowerPoint 這三種都算：外框不動、只有中間圖表和數字在變，hash 距離落在門檻內就整批被判重複。
> 三次實例：07-31 行情看法分享 84→13 幀（改後 169→126）；08-27 投資組合-4月-03 88→12 幀（改後 176→43）；
> 09-18 重要實務操作補充 `--threshold 5` 183→64 幀、06:00–20:40 整段空白（改 `--threshold 2` 後 125 幀、最長空檔 160 秒）。
> 跑完看 `Captions:` 數量與時間分布，去重後不到抽幀數三成、或連續 3 分鐘沒 caption 就重跑。
> **講者在 PowerPoint 編輯畫面講課（Austin 家教班「投資組合」系列）門檻 2 也不夠，直接 `--interval 20 --threshold 0`**（每幀都留）。
> 兩次實例：09-24 投資組合-7月-01 146→34 幀；同日投資組合-7月-02 `--threshold 2` 145→41 幀、中間 9 分鐘空白，7月-03 169→74 幀、最長空檔 220 秒；三集改 0 後全留、最長空檔 20 秒。
> 用戶說「OCR 要做完整一點」＝直接用 `--interval 20 --threshold 2`。
> 判準是「畫面上會變的區域佔多少比例」，不是有沒有投影片、不是片長。詳見 wiki `SRT Slide OCR Extraction`。

**引擎（`--engine`，預設 `auto`）**：
- `auto`（推薦）：全平台預設 **RapidOCR v3**（純 CPU、跨 macOS/Windows/Linux 含 VM/Docker；用 default PP-OCRv5 `ch` 模型，繁中+英文混合一起讀——實測勝專用 `chinese_cht` v3 模型）。安裝 `pip install "rapidocr>=3.9,<4" onnxruntime`。RapidOCR 不可用且在 macOS → 退回 Apple Vision（零安裝）。
- `--engine apple-vision`：macOS 原生 OCR（零安裝，僅 macOS）。
- `--engine ollama` / `--engine mlx` 或顯式 `--model`：走 VLM caption（Gemma4:26b Ollama / Qwen3-VL-8B mlx-vlm）—— 會多產散文式畫面描述，但較慢（~10s/幀 vs OCR ~0.5s/幀）。
> Migration（2026-06-28）：`auto` 從「VLM caption 預設」改為「RapidOCR 預設」。實證 OCR 字面文字對字幕校正品質不輸甚至更好且更省資源（見 wiki `SRT Slide OCR Extraction`）。要舊 VLM 行為請顯式 `--engine ollama` 或給 `--model`。

在 Step 2b 組裝 prompt 時：
- `_slide_terms.txt` 加在術語表後面（全局，與舊行為相同）。**投影片術語只能追加，不能取代講者術語表**（2026-10-09 用戶定案）：講者術語表是跨集累積的誤聽對照，投影片只有本集用詞，兩者缺一不可。第一輪校正（Step 2b）和複查（Step 2c）都要同時帶兩份
- `_slide_captions.json` 按時間戳分配給對應的 segment，寫入 `_caption_ref_<N>.txt`

### Step 1': VibeVoice 輔助 ASR（**序列跑在 Step 1 之後**）

VibeVoice 做輔助 ASR，產出供 Step 2b 交叉參考。

> ⚠️ **本地 VV 不要與 Step 1 並行**（雲端 VV 不受此限，見下節與互斥表）：兩者都把音檔抽到 VIDEO_DIR 內同一個 `<影片檔名>.wav`，`subtitle.sh` 清理時會刪掉它，`vibevoice_asr.py` 抽取的是同一路徑。並行時 Breeze 可能讀到被覆寫中的截斷 wav（2026-07-17：只轉出 4.6/51.8 分鐘，條數檢查放行、靠尾端時間戳才抓到），或 VV 因檔案被刪 FileNotFoundError。**等 Breeze 完成再啟動 VV**。根治是各自獨立 wav 檔名，未實作。

#### VibeVoice 也可以走雲端（v1.9.0 起）

沒有 Apple Silicon、或機器記憶體不足時用。**8 GB 的機器跑不動 VibeVoice**——
實測 Metal 工作集上限 5.33 GiB、VV 權重 5.32 GiB，超過是直接報 buffer 錯不是變慢。

```bash
bash "${SUBTITLE_DIR}/cloud_asr.sh" "<影片或音檔>" "${VIDEO_DIR}" "<basename>" zh \
    --vv --json --terms "${TERMS}" --terms-max 50
```

產出 `<basename>_vibevoice.json`（Step 2b 吃這個）與 `_vibevoice.srt`。

- **輸入可以直接餵影片**，不用先抽 wav——腳本會自己正規化成 16 kHz 單聲道，
  而且**是在開機器之前**做（避免 GPU 空轉計費）
- **超過 60 分鐘會自動切段**（模型單次上限 60 分鐘），109 分鐘實測切 3 片、
  時間軸單調遞增、切點無重疊、涵蓋完整
- 輸出**無條件轉繁體**（`s2twp`）。VV 的字形不穩定，帶不帶 prompt 都可能出簡體
- 109 分鐘實測：1 台機器、443 段、1035 秒、**US$0.21**、RTF 0.122
- 預算緊時用 `MAX_POD_ATTEMPTS=1`（壞機器就停，不換）
- 預設不設 `CLOUD_ASR_PROVIDER` 即為 `auto`＝**Vast 優先、RunPod 備援**（規則同上方「換家規則」）。只要某一家就設 `CLOUD_ASR_PROVIDER=vast` 或 `runpod`
- Vast 5090 約 0.35–0.55 美元／小時；上一台起不來會自動換，吃 `MAX_POD_ATTEMPTS`

**短音檔（≤ 55 分鐘）— 直接跑：**

```bash
cd "${VIDEO_DIR}" && python3 "${SRT_VV_SCRIPT:-$HOME/dev/vibevoice-poc/vibevoice_asr.py}" \
    "${VIDEO_DIR}/<影片或音檔名>" \
    --terms "${TERMS}" \
    --terms-max 50 \
    --json \
    --output "${VIDEO_DIR}/<檔名>_vibevoice.srt"
```

> ⚠️ **不要自動把 raw `_slide_terms.txt` 傳給 VV 的 `--slide-terms`**：2026-07-11 e2e 實測，`srt_extract_slides.py` 原始 OCR 輸出含噪音（亂碼/UI 文字/通用中文詞），餵進 VV context 會**拉低**英文專有名詞辨識（F1 0.45→0.41），比手工乾淨術語（+0.11）反向。`vibevoice_asr.py --slide-terms` CLI 能力保留供未來「sanitized + 全片排名術語表」使用；在有淨化層＋多影片 ablation 證明 ≥ baseline 前，pipeline 不自動注入。詳 wiki `asr-model-evaluation`。

**長音檔（> 55 分鐘）— 用 `vv_longaudio.py` 自動切段：**

`mlx_audio` 套件硬限制 59 分鐘（`MAX_DURATION_SECONDS = 59 * 60`），超過會自動 trim 截斷。`vv_longaudio.py` 自動完成：ffprobe 時長偵測 → silencedetect 選切點（每段 ≤ 50 分鐘）→ 切 wav → 序列跑 VV（內建 flock GPU 鎖，防兩個 VV 同跑）→ JSON 時間戳偏移合併 → 清理 part 暫存檔：

```bash
cd "${VIDEO_DIR}" && python3 "${SUBTITLE_DIR}/vv_longaudio.py" \
    "${VIDEO_DIR}/<影片或音檔名>" \
    --terms "${TERMS}" --terms-max 50 \
    --output-json "${VIDEO_DIR}/<檔名>_vibevoice.json" \
    --output-srt "${VIDEO_DIR}/<檔名>_vibevoice.srt"
```

先加 `--dry-run` 可只看切段計畫（JSON 印出 parts 與切點）不執行推理。

> **32 GB 機器加 `--max-part-sec 1250`（每段約 20 分鐘）**。預設 3000 秒會把 61 分鐘切成兩段各 30 分鐘；
> 2026-09-18 實測第二段解碼跑飛，進程吃到 24 GB＋6 GB 壓縮、每 10 秒換出 2 GB、25 分鐘零輸出，
> 砍掉改三段 20 分鐘後 15 分鐘全部跑完。判「跑飛」看 `vm_stat` Swapouts 兩次相減與 `ps` CPU，不看 log 有沒有輸出。
> ⚠️ 跑飛真因（KV cache 撐到 max_tokens）未驗證，詳見 wiki `VibeVoice`。

產出：
- `<檔名>_vibevoice.srt` — VV 的 SRT（備用）
- `<檔名>_vibevoice.json` — VV 的 segments JSON（Step 2b 用），欄位可能是 `Start`/`End`/`Content` 或小寫 `start`/`end`/`text`（兩種都要支援，下游腳本已處理）

注意：
- 如果 VV 執行失敗，查原因修好重跑（雲端失敗改本地或兩邊同時跑），不要跳過 VV 參考直接校正
- 用 `--breeze` 時才啟用 Step 1'（Whisper 模式不用 VV，因為 VV 底層也是 Whisper 架構）
- `mlx_audio` 套件硬限制 59 分鐘（`MAX_DURATION_SECONDS = 59 * 60`），超過會靜默 trim — 必須在 pipeline 端切段，不能依賴 VV 自己處理
- `vibevoice_asr.py` 的 `max_tokens` 已改為 32768（原 8192 對 > 30 分鐘音檔不夠，會導致 0 segments）
- `generate()` 其他可調參數：`repetition_penalty`（預設 1.2）、`prefill_step_size`（預設 2048，長音檔可提高以降低記憶體峰值）
- **不要同時跑兩個 VV instance** — 會搶 Apple Silicon GPU 記憶體互相 thrash，必須序列執行

### Step 1: ASR 語音辨識

```bash
cd ${SUBTITLE_DIR}
./subtitle.sh "${VIDEO_DIR}/<影片或音檔名>" --breeze
```

如果用戶要求 Whisper：
```bash
./subtitle.sh "${VIDEO_DIR}/<影片或音檔名>"
```

產出：`${VIDEO_DIR}/<檔名>.srt`（Breeze）或 `${VIDEO_DIR}/<檔名>_zh-TW.srt`（Whisper + OpenCC）

`subtitle.sh` 內部還會自動執行 Step 4.5（`postprocess_srt.py --no-punctuation`）：只做 `terminology_rules.py` 術語校正，不做標點恢復。ASR 輸出是無標點的純文字，標點由 Step 2b 的 LLM 在校正時一併加上（LLM 有完整語境，標點品質優於 sherpa-onnx 的局部標點模型）。

這一步耗時最長（約影片長度的 0.05-0.1x），跑完後告知用戶 ASR 完成並繼續。

### Step 1.5: ASR 幻覺偵測 + 自動修復

ASR 完成後，自動掃描 SRT 找兩種異常：
1. **重複型幻覺**：同一字/詞在單條字幕中重複 ≥ 10 次（如 Whisper 把「漲漲漲」幻覺成 100 個「漲」）
2. **時間軸空白**：相鄰字幕間隔 > 10 秒（ASR 跳過整段語音）

偵測到就自動截取該段音檔、用 Breeze ASR 重跑、patch 回 SRT。

```bash
CORRECT_DIR="${SRT_SKILL_DIR:-$HOME/.claude/skills/srt}/scripts/srt_correct"
TERMS="${SRT_TERMS:-$HOME/Documents/For_Claude/scripts/subtitle/srt_correct/terms_austin_v2.txt}"
python3 "${CORRECT_DIR}/srt_hallucination_fix.py" "<ASR 產出的 SRT>" "${VIDEO_DIR}/<影片或音檔名>" --breeze
```

如果是 Whisper ASR，不加 `--breeze`。

腳本會自動處理，無需人工介入。如果二次 ASR 仍是幻覺，會印 WARNING 跳過。

**從腳本輸出記下每個「已修復」區段的起止時間**——這些 Breeze 自動修復區與 Whisper fallback 區同屬 ASR 補丁區，完成後回報要逐段列出提醒用戶人工抽查（見「完成後回報」）。

**Fallback：本機優先 Cohere Transcribe 2**。檢查 srt_hallucination_fix.py 的輸出，如果有「多次重試仍失敗」的 WARNING，不要跳過 — 用 `scripts/hallucination_fallback.sh` 換模型重跑。本機 `mlx` 路線以環境變數設定獨立環境：

```bash
export SRT_COHERE_PYTHON="/path/to/cohere-venv/bin/python"
export SRT_COHERE_MODEL="/path/to/cohere-transcribe-2.0-8bit"
```

需在**獨立 venv** 安裝支援 Cohere Transcribe 2 的 mlx-audio（目前需 GitHub 版），並事先下載 `mlx-community/cohere-transcribe-2.0-8bit` 模型到指定目錄。不要升級既有 system/conda 的 mlx-audio。未設定、路徑錯誤、缺模型權重、import 或推論失敗時會說明原因並自動退回本機 mlx Whisper large-v3。Cohere 不支援 initial prompt；提示詞僅供 Whisper 退路使用。`runpod|vast|cloud` 繼續用雲端 faster-whisper large-v3，不讀取 Cohere 設定。本機兩種模型輸出均經 OpenCC `s2twp` 轉繁中（需 `opencc` CLI）。

對每個 WARNING 跳過的幻覺段：
1. 從 SRT 定位幻覺條目的起止時間軸（前後各留 2 秒 buffer）
2. 取幻覺前 2-3 條字幕文字作為 initial prompt
3. 執行 fallback 腳本：

```bash
SKILL_DIR="$(dirname "$(readlink -f "$0")")"  # 或直接用 skill 路徑
"${SKILL_DIR}/scripts/hallucination_fallback.sh" \
  "<SRT檔路徑>" "<影片或音檔路徑>" "<起始時間>" "<結束時間>" "<initial prompt>"
```

腳本會自動完成：截取音檔 → ASR 重跑 → 時間偏移 → patch 回 SRT → 清理暫存。Cohere 逐字時間會先合成有標點的句段，保留對齊漏掉的原文，局部大小寫／空白失配不會退化成整段大長條。短詞只在鄰近間隔不超過 800ms 且合併後不超過 8 秒時併句，否則最多向音訊／分段邊界內借 300ms；無法保留完整內容與有效時間時明確退回 Whisper，不靜默丟字。本機會先檢查 OpenCC 可用性，失敗不跑模型；失敗也會清理本輪暫存。補回後仍沿用排序、clamp 重疊並刪除過短條目的既有規則。如果結果為空或仍全是重複幻覺，會印 WARNING 跳過（該段可能真的是靜音/音樂）。

**每次 fallback 補丁都要記下起止時間區間**，pipeline 完成後回報時列出並提醒用戶人工抽查（見「完成後回報」）。補丁區是獨立 ASR 跑分＋偏移計算＋邊界縫合，時間軸漂移與邊界重複只有人工看片抓得到（2026-07-17 技術分析-6月-03 27:19-27:53 實例：段級時間戳整體提早 2.5-4 秒、尾端與 Breeze 殘留重複，自動驗證全數通過仍漏接）。

完成後如果已有字幕影片（`_sub.mkv`），刪掉舊的並用 ffmpeg 重新合併。

### Step 2: LLM 校正（三階段）

**重要：不要跑 `srt_correct.sh`！** 它內部用 `claude -p`，在 Claude Code 裡會被環境變數阻擋。改用以下三階段流程。

#### Step 2a: 預處理

```bash
CORRECT_DIR="${SRT_SKILL_DIR:-$HOME/.claude/skills/srt}/scripts/srt_correct"
python3 "${CORRECT_DIR}/srt_preprocess.py" "<ASR 產出的 SRT>" "<輸出路徑>_2a_preprocessed.srt" --stats --breeze
```

（如果是 Whisper ASR，不加 `--breeze`）

#### Step 2b: 分段 + Agent 校正

> **Context 節約原則**：主 agent 不讀 SRT 內容到自己的 context。切分、prompt 組裝全部在 disk 上用腳本完成，subagent 自己讀檔案。

1. **跑 `srt_prepare_segments.py` 完成切分 + prompt 組裝**（不要用 Read 工具讀 SRT 檔案）：

   ```bash
   python3 "${CORRECT_DIR}/srt_prepare_segments.py" "<preprocessed SRT 路徑>" \
       --workdir "${VIDEO_DIR}" \
       --prompt-template "${CORRECT_DIR}/srt_correct_prompt.txt" \
       --terms "${TERMS}" \
       --slide-terms "<pptx/pdf 抽出的 _slide_terms.txt，沒有就省略>" \
       --vv-json "<VV JSON 路徑，沒跑 VV 才省略>" \
       --captions-json "<caption JSON 路徑，沒有就省略此參數>"
   ```

   > ⚠️ **`--vv-json` 漏掉會靜默失去 VV 交叉參考**（2026-08-01 記錄、2026-08-13 確認 SKILL 範例仍漏）。
   > 症狀只有 summary 裡的 `vv_segments: 0`：不報錯、subagent 全讀到 `NO_VV_REFERENCE` 照常跑完、成品看起來正常。
   > **VV JSON 檔名是從「輸入檔 stem」衍生，不是 `--output` 指定的名字** —— 影片叫 `X [id].mkv` 時
   > JSON 是 `X [id]_vibevoice.json`，而 SRT 可能是 `X_vibevoice.srt`，兩者不同名，別憑 SRT 檔名推 JSON 路徑。
   > 跑完務必檢查 summary 的 `vv_segments` 與 `captions` 都不是 0。

   stdout 會印 JSON summary：`{"strategy": "dynamic", "tokenizer": "tiktoken", "total_blocks": N, "segments": [...], "segment_tokens": [...], "vv_segments": N, "captions": N}`。

   > **切分策略：動態 token 預估（預設，2026-06-26 上線）**。不帶 `--seg-size` 時走**雙約束**動態切分：每塊估算 output token，當「累積 token > `--max-tokens`（預設 8000）」**或**「條數 > `--max-entries`（預設 200）」任一觸發就切。預設值不用帶。
   >
   > **為什麼要切分**：校正 subagent 逐條保留輸出整段 SRT，段太大時 Write 會報 `response exceeded the 32000 output token maximum`，該段靜默失敗（合併 gate 會 fail 並自動重派，但已浪費一輪）。
   >
   > **失敗率曲線（2026-06-27 實測，跨 6 部影片真實 Sonnet subagent）**：
   > | 每段條數 | 32K 失敗率 | 樣本 |
   > |---|---|---|
   > | 150 | 14% | 1/7 |
   > | 200 | **18%** | 2/11 |
   > | 250 | 44% | 4/9 |
   > | 275 | 80% | 4/5 |
   > | 300 | 71% | 10/14 |
   >
   > **拐點在 200→250 之間**：200 是平原末端，250 起內容敏感性引爆（難影片——美股展望/英文密——在 250 條系統性全爆；200 條時連難影片都還 PASS，18% 是隨機底噪）。所以 `--max-entries 200` 是**「內容敏感性引爆前的最大安全 cap」**，有曲線佐證，非拍腦袋。失敗對內容高度敏感，cap 須按 worst-case 難影片定。18% 殘餘失敗由合併 gate 自動重派兜底。
   >
   > **為什麼是雙約束而非單一 token 閾值**：用 cl100k_base 實測，校正後 SRT 文字只有 **~35 token/條**，300 條 raw 才 ~10.5K，遠不到 32K。真正撞上限的是**看不到的** Sonnet reasoning/thinking token + Write JSON 序列化開銷（cl100k 量不到，且 raw token 完全不能預測失敗——實測 PASS 樣本 token 範圍涵蓋並高於 FAIL）。所以**不能**只用 raw token 閾值切（文字短時 12K token 會對應到 ~340 條，比已崩的 300 還大）。`--max-entries 200` 是 thinking-token 的代理硬上限，`--max-tokens 8000` 負責密集段提前切。實測 718 條 → **4 段 [200,200,200,118]**（比固定 150 的 5 段少 1 段，省一次 ~10.5K 的 system prompt 重發）。
   >
   > **逃生艙**：顯式帶 `--seg-size N` 會切回舊的固定條數模式（向後相容）。heuristic fallback（tiktoken 不可用時用 `len(text)`）只對「含時間軸的完整 SRT block」保守安全，非通用中文 tokenizer，勿挪作他用。
   >
   > 教訓與實證來源：2026-06-26-27 投資組合-5月-03（codex 實證 review + 多輪對抗改善循環 + 跨 6 影片失敗率曲線實測收斂）。

   這個腳本產出：
   - `_system_prompt.txt`：**只放規則**（含 VV 交叉參考規則 + 畫面描述規則，如有），開頭是「讀取須知」，列出全部要讀的檔
   - `_terms_1.txt` ~ `_terms_K.txt`：講者術語表＋本集投影片術語，切成每份 ≤ `--prompt-max-tokens`（預設 12000）
   - `_read_codes.json`：每個提示檔最後一行的讀取驗證碼；合併關卡拿它比對回條
   - summary 多兩欄 `prompt_files`／`prompt_tokens`，派工前看一眼有沒有單檔超過上限（腳本超過 1.5 倍會印 WARNING）

   > **為什麼拆檔（2026-10-09 技術分析-9月-01 實錘）**：Read 工具單次約回 25K token（cl100k 估），超過**靜默截斷**。
   > 當時規則＋Austin 術語表＋投影片術語約 32K，4 段校正 subagent 全部只讀到第 1190/1588 行，
   > 排在術語表後面的禁止事項、輸出格式、VV 與畫面規則全丟，成品照樣過合併 gate——只因一個 subagent 自己講出來才發現。
   > 光是規則＋術語表就約 22K，術語表再長一點連沒投影片的影片都會被截。所以：規則留主檔、術語拆檔、
   > 每檔末尾放驗證碼、subagent 抄回條、合併前比對，缺碼＝沒讀完＝gate fail 重派。
   - `_seg_0.srt` ~ `_seg_N.srt`：每段 SRT
   - `_ctx_1.txt` ~ `_ctx_N.txt`：每段的上文參考（第一段沒有）
   - `_vv_ref_0.txt` ~ `_vv_ref_N.txt`：每段的 VV 參考文字（如有 VV JSON）
   - `_caption_ref_0.txt` ~ `_caption_ref_N.txt`：每段的畫面描述（如有 Caption JSON）

2. **平行發起所有 subagent**：用單一訊息同時發起所有 Agent tool 呼叫：

   ```
   Agent tool 參數：
   - model: "sonnet"
   - mode: "bypassPermissions"
   - prompt: 見下方
   ```

   每段 prompt 格式（subagent 自己讀檔案，主 agent 不 inline 內容）：
   ```
   你是字幕校正 subagent。請完成以下步驟：

   1. 用 Read 工具讀取 system prompt：<工作目錄>/_system_prompt.txt，再照它開頭「讀取須知」列出的每個檔逐一讀完
      （_terms_1.txt …）。任何一次讀取顯示被截斷，就用 offset/limit 分段讀到看見該檔最後一行的驗證碼。
      全部讀完後，把每個檔的驗證碼依序一行一個，用 Write 寫進 <工作目錄>/_seg_<N>_receipt.txt
   2. 用 Read 工具讀取待校正字幕：<工作目錄>/_seg_<N>.srt
   3. [如果 N > 0] 用 Read 工具讀取上文參考：<工作目錄>/_ctx_<N>.txt
   4. [如果檔案存在] 用 Read 工具讀取 VibeVoice 參考：<工作目錄>/_vv_ref_<N>.txt
      - 如果內容是 NO_VV_REFERENCE 則跳過
      - 否則交叉參考 VibeVoice 結果，特別注意英文名詞和財經術語
   5. [如果檔案存在] 用 Read 工具讀取畫面描述：<工作目錄>/_caption_ref_<N>.txt
      - 如果內容是 NO_CAPTIONS 則跳過
      - 否則參考畫面描述中的術語和語境進行校正，畫面上的英文拼法是 ground truth
   6. 依照 system prompt 的規則校正字幕
   7. 用 Write 工具把校正結果寫入：<工作目錄>/_seg_<N>_corrected.srt
   8. 校正過程中若發現「專有名詞（公司/ticker/人名/術語）與上下文明顯矛盾、但你不確定正解」：
      字幕照 ASR 原樣輸出（不要瞎改），另外把可疑名詞寫進 sidecar：
      - 先用 Bash 對剛寫完的檔案取 hash：`shasum -a 256 <工作目錄>/_seg_<N>_corrected.srt`
      - 再用 Write 寫 <工作目錄>/_seg_<N>_uncertain.json，格式（單一 JSON 物件）：
        {"seg": <N>, "overflow": false, "corrected_sha256": "<上面的 hash>",
         "items": [{"term": "<原詞>", "ts": "<該條字幕起始時間 HH:MM:SS>",
                    "context": "<該條字幕文字>", "guess": "<你的猜測，可省略>"}]}
      - items 上限 10 條，超過取矛盾最明顯前 10 並把 overflow 設 true
      - 沒有可疑名詞就**不要**寫這個檔案

   重要：
   - **保持逐條對應：輸出條數必須 ≥ 原始條數的 90%。禁止把多條字幕合併成一條長字幕**。只有「整條只有單一語氣詞」（如「然後」「所以」「這個」）的條目才可刪除或併入相鄰條目
   - 上文參考僅供理解語境，不要輸出這些內容
   - VibeVoice 參考僅供交叉比對，不要直接複製其語氣詞
   - 畫面描述中的英文術語是 ground truth，優先信任
   - 輸出必須是完整的 SRT 格式（含序號、時間軸、字幕文字）；**sidecar 內容絕不寫進 corrected.srt**
   - 完成後回報修改了多少條；回報中提及任何具體條目（疑點、代表性修正）時**必須附該條時間軸（HH:MM:SS），不得只給條目編號**（編號經 merge 會重編，主 agent 無法還原）
   ```

   **重要**：所有 Agent 呼叫必須在**同一個訊息**中發出，才能真正平行執行。

   **派出後同一個訊息再開背景監看**（2026-09-30 起；起因 2026-07-03 7 小時片有一段 subagent 卡死 10 分鐘沒人發現）。派出前先 `touch "${VIDEO_DIR}/.correct.launch"`，監看用工具層 `run_in_background:true`：

   ```bash
   python3 "${SUBTITLE_DIR}/seg_watchdog.py" --workdir "${VIDEO_DIR}" \
       --pattern '_seg_{n}_corrected.srt' --segments 0-<N-1> \
       --since "${VIDEO_DIR}/.correct.launch" --timeout 420 --interval 30
   ```

   - exit 0＝全部到齊（檔案非空、含 `-->`、比 launch marker 新），進合併
   - exit 3＝逾時，stdout JSON 的 `missing` 就是卡住的段：先看磁碟確認真的沒寫，再對該段重派同一份 prompt，並對 `missing` 那幾段重開一次監看（重派前另 touch 一個新 marker）
   - 狀態每輪寫 `_watchdog_status.json`，被 reap 波次砍掉時從這裡看進度；它與 Step 5 其他 `_` 開頭中間檔一起清
   - subagent 完成通知照常收；監看只是「通知沒來也不會空等」的保底

   **驗證**：subagent 完成後不需逐檔人工抽查 — 第 3 步的合併腳本內建結構性品質 gate（條數比例 + 超長時長），會自動擋下過度合併。檔案不存在或無時間軸格式時 gate 也會以 ratio=0 觸發。

#### Step 2b 替代路徑：本地 LLM（--local 模式）

用戶指定 `--local` 時，用 `ollama_llm.py` 取代 Sonnet subagent。逐段序列執行（Ollama 單 GPU 不支援平行）。

```bash
OLLAMA_LLM="${CORRECT_DIR}/ollama_llm.py"
# 本地模型沒有 Read 截斷問題，把規則與術語檔接回一份（檔名照 _read_codes.json 的順序）
python3 -c "import json,sys; d='${WORK_DIR}'; print(''.join(open(f'{d}/{n}',encoding='utf-8').read() for n in json.load(open(f'{d}/_read_codes.json'))['files']))" > "${WORK_DIR}/_system_prompt_local.txt"

for seg_file in "${WORK_DIR}"/_seg_*.srt; do
    N=$(echo "$seg_file" | grep -oP '_seg_\K\d+')

    # 組裝 user input：上文參考 + VV 參考 + SRT 段落
    USER_INPUT=""
    if [ -f "${WORK_DIR}/_ctx_${N}.txt" ]; then
        USER_INPUT="【上文參考】\n$(cat "${WORK_DIR}/_ctx_${N}.txt")\n\n"
    fi
    if [ -f "${WORK_DIR}/_vv_ref_${N}.txt" ] && ! grep -q "NO_VV_REFERENCE" "${WORK_DIR}/_vv_ref_${N}.txt"; then
        USER_INPUT="${USER_INPUT}【VibeVoice 參考】\n$(cat "${WORK_DIR}/_vv_ref_${N}.txt")\n\n"
    fi
    USER_INPUT="${USER_INPUT}$(cat "$seg_file")"
    echo -e "$USER_INPUT" > "${WORK_DIR}/_user_${N}.txt"

    python3 "$OLLAMA_LLM" \
        --system "${WORK_DIR}/_system_prompt_local.txt" \
        --user "${WORK_DIR}/_user_${N}.txt" \
        --output "${WORK_DIR}/_seg_${N}_corrected.srt" \
        --max-tokens 16384

    echo "Segment $N corrected"
done
```

**注意事項**：
- 本地模式不做 SRT 拆句（26B 測試顯示不具備此能力），依賴 Step 2c 的 `srt_postprocess.py` 自動拆句
- 速度：每 300 blocks 約 30-60 秒（vs Sonnet 平行 ~10 秒），總時間較長但免費
- 如果 Ollama 回傳 error，印 WARNING 並 fallback 到 Sonnet subagent（該段）

3. **跑 `srt_merge_segments.py` 合併（內建結構性品質 gate）**：

   ```bash
   python3 "${CORRECT_DIR}/srt_merge_segments.py" \
       --workdir "${VIDEO_DIR}" \
       --preprocessed "<preprocessed SRT 路徑>" \
       --output "<最終合併路徑>_2b_corrected.srt"
   ```

   腳本行為：
   - **品質 gate**（合併前逐段檢查）：`ratio = 校正後條數 / 原始條數`
     - `ratio < 0.55` → FAIL（過度合併，如 300→110 事故）
     - `ratio < 0.80` 且該段有條目時長 > 15 秒 → FAIL（合併症狀）
     - `0.55 ≤ ratio < 0.80` 且無時長症狀 → 合併照常，記入 `warn_segments`（破碎句密集區的合法合併）
     - 相鄰兩條校正字幕以起始時間對回原文，去空白、全／半形標點並轉小寫後，兩條皆至少 4 字、校正文字相似度 ≥ 0.8、原文相似度 < 0.8，且其中一條和自己原文的相似度 < 0.45 → FAIL（reason `neighbor_swap`，`swap_examples` 最多 5 筆起始時間＋校正文字；無對應原文則跳過）。2026-11-07 86 支舊片實測：這個判準抓到的幾乎都是真吃字，已知誤擋 1 對（投資組合-6月-01「默默地加倉／建倉」）。重派後同一對仍被擋，主 session 看過原文確認合法，才加 `--skip-neighbor-swap` 合併
     - 工作目錄有 `_read_codes.json` 時，`_seg_<N>_receipt.txt` 缺任何驗證碼 → FAIL（reason `receipt`，`receipt_missing`＝缺幾個）。本地模式不寫回條，跑合併前先 `rm -f _read_codes.json`
   - gate 全過 → 嚴格 block 驗證、雙行重複修復、時間排序、end-time clamp、coverage check（>15s gap 用 preprocessed 補洞）、重新編號
   - 成功：stdout 印 JSON metrics（entries / patched / per_segment ratio / max_dur_sec / over_12s_count），exit 0
   - gate FAIL：不寫輸出，stdout 印 `{"gate": "fail", "failed_segments": [...]}`，**exit 2**

   **exit 2 時的處理**：對每個 failed segment 按 `reasons` 組裝提示後重派校正 subagent（同一段、同樣的 prompt）。含 `ratio` 時，在 prompt「重要」清單最前面追加：「**上一輪輸出只有 <output> 條（原始 <input> 條），嚴重過度合併。這次必須逐條校正，輸出條數 ≥ <input×0.9> 條**」；含 `zero_duration` 時追加：「**上一輪輸出含捏造/零時長時間軸（例：<zero_dur_examples>），這次必須沿用原始每條時間軸，禁止細分或位移**」；含 `dup_text` 時追加：「**上一輪把其他位置的內容複製進本段造成重複（例：<dup_examples>），這次嚴禁輸出原始 <input> 條以外的任何內容**」；含 `neighbor_swap` 時追加：「**上一輪把某條換成相鄰條目的句子（例：<swap_examples>），這次每條只校正該條自己的原文，不可重複前後句**」；含 `receipt` 時追加：「**上一輪沒有讀完全部提示檔（缺 <receipt_missing> 個驗證碼），這次每個檔都要讀到最後一行的驗證碼，再寫回條**」——這一段的校正結果是在規則不完整下做的，整段重做，不要只補回條。**重派前先刪該段舊 sidecar 與回條：`rm -f <工作目錄>/_seg_<N>_uncertain.json <工作目錄>/_seg_<N>_receipt.txt`**（防上一輪殘留的可疑名詞清單被 Step 2d 誤採；hash 綁定是第二道保險）。重派完成後重跑合併腳本。

#### Step 2c: 複查 pass + 後處理

> **同樣遵守 Context 節約原則**：提取未變動條目、組裝複查 prompt 全部用 Python 腳本在 disk 上完成。

1. **跑 `srt_prepare_review.py` 提取未變動條目 + 組裝複查 prompt**（2026-10-09 起取代原本的 inline python，提示文字一字未改；術語同 Step 2b 拆檔＋驗證碼）：

   ```bash
   python3 "${CORRECT_DIR}/srt_prepare_review.py" --workdir "${VIDEO_DIR}" \
       --preprocessed "<preprocessed SRT 路徑>" --corrected "<_2b_corrected.srt 路徑>" \
       --terms "${TERMS}" \
       --slide-terms "<與 Step 2b --slide-terms 同一個檔，沒有就省略>"
   ```

   產出 `_review_prompt.txt`（規則＋第一輪修正範例，開頭是讀取須知）、`_review_terms_1.txt` ~ `_review_terms_K.txt`、
   `_review_read_codes.json`、`_review_seg_0.srt` ~ `_review_seg_N.srt`（每段 300 條）。
   stdout JSON：`unchanged`／`review_segments`／`examples`／`prompt_files`／`prompt_tokens`。
   投影片術語只能追加、不能取代講者術語表（腳本已照這個順序組）。

2. **平行發起複查 subagent**：

   每段 prompt 格式：
   ```
   你是字幕複查 subagent。請完成以下步驟：

   1. 用 Read 工具讀取複查 prompt：<工作目錄>/_review_prompt.txt，再照它開頭「讀取須知」列出的每個檔逐一讀完
      （_review_terms_1.txt …）。被截斷就用 offset/limit 分段讀到看見驗證碼。
      全部讀完後，把每個檔的驗證碼依序一行一個，用 Write 寫進 <工作目錄>/_review_seg_<N>_receipt.txt
   2. 用 Read 工具讀取待複查字幕：<工作目錄>/_review_seg_<N>.srt
   3. 依照 prompt 規則逐條檢查
   4. 用 Write 工具把需要修改的條目寫入：<工作目錄>/_review_seg_<N>_fixes.txt
      格式：每個修正一個 block，時間軸 + 校正後文字，block 間空行分隔
      如果全部沒問題，寫入 "NO_FIXES"

   完成後回報修改了多少條。回報中提及任何具體條目（疑點、保留未改項）時必須附該條時間軸（HH:MM:SS），不得只給條目編號。
   ```

   複查同樣派出後開監看：`--pattern '_review_seg_{n}_fixes.txt'`（寫 `NO_FIXES` 也算到齊），marker 用另一個 `.review.launch`。

   到齊後、套用修正之前**先驗回條**（缺碼的段＝沒讀完全部提示，`NO_FIXES` 也不可信）：

   ```bash
   python3 "${CORRECT_DIR}/srt_prompt_files.py" check --workdir "${VIDEO_DIR}" \
       --codes _review_read_codes.json --pattern '_review_seg_{n}_receipt.txt' --segments 0-<N-1>
   ```

   exit 0 才往下；exit 3 時 `missing` 列出的段先 `rm -f` 該段 `_fixes.txt` 與 `_receipt.txt`，在 prompt 最前面追加「上一輪沒有讀完全部提示檔，這次每個檔都要讀到最後一行的驗證碼」後重派，再驗一次。

#### Step 2c 替代路徑：本地 LLM（--local 模式）

```bash
python3 -c "import json; d='${WORK_DIR}'; print(''.join(open(f'{d}/{n}',encoding='utf-8').read() for n in json.load(open(f'{d}/_review_read_codes.json'))['files']))" > "${WORK_DIR}/_review_prompt_local.txt"
for review_file in "${WORK_DIR}"/_review_seg_*.srt; do
    N=$(echo "$review_file" | grep -oP '_review_seg_\K\d+')
    python3 "$OLLAMA_LLM" \
        --system "${WORK_DIR}/_review_prompt_local.txt" \
        --user "$review_file" \
        --output "${WORK_DIR}/_review_seg_${N}_fixes.txt" \
        --max-tokens 4096
done
```

3. **合併複查結果 + 後處理**：

   ```bash
   # 用 Python 腳本把複查修正覆蓋回 corrected_raw，然後跑後處理
   python3 -c "
   import re, glob

   WORK_DIR = '<工作目錄>'
   CORRECTED_RAW = '<_2b_corrected.srt 路徑>'

   # 收集所有複查修正
   fixes = {}
   for fpath in glob.glob(f'{WORK_DIR}/_review_seg_*_fixes.txt'):
       content = open(fpath).read().strip()
       if content == 'NO_FIXES':
           continue
       blocks = re.split(r'\n\n+', content)
       for b in blocks:
           lines = [l for l in b.strip().split('\n') if l.strip()]
           # 容忍前置序號行：subagent 偶爾在時間軸前多寫一行序號（如 \"833\"）。
           # 找含 '-->' 的那行當時間軸，不要假設它是 lines[0]，否則該修正會被靜默漏套。
           tc_idx = next((i for i, l in enumerate(lines) if '-->' in l), None)
           if tc_idx is None:
               continue
           tc = lines[tc_idx].strip()
           text = '\n'.join(lines[tc_idx + 1:]).strip()
           if text:
               fixes[tc] = text

   # 套用修正到 corrected_raw
   raw_blocks = re.split(r'\n\n+', open(CORRECTED_RAW).read().strip())
   result = []
   applied = 0
   for b in raw_blocks:
       lines = b.strip().split('\n')
       if len(lines) >= 2 and '-->' in lines[1]:
           tc = lines[1].strip()
           if tc in fixes:
               lines = [lines[0], lines[1]] + fixes[tc].split('\n')
               applied += 1
       result.append('\n'.join(lines))

   output = CORRECTED_RAW.replace('_2b_corrected.srt', '_2c_reviewed.srt')
   with open(output, 'w') as f:
       f.write('\n\n'.join(result) + '\n')
   print(f'Applied {applied} review fixes, saved to {output}')
   " && \
   # Strip commentary 殘留（複查 subagent 偶爾會把判斷文字當字幕寫入，必須在 postprocess force-split 之前清掉，
   # 否則 split 後 commentary 會被切成多塊 chunk 污染數倍 block）
   python3 "${CORRECT_DIR}/srt_strip_commentary.py" "<_2c_reviewed.srt>" && \
   # --ref 只在雲端模式使用（還原被 Sonnet 捏造的時間軸）
   # 本地模式不加 --ref（local LLM 保留原始時間軸，加 --ref 反而會破壞）
   if [ "$LOCAL_MODE" = "true" ]; then
       python3 "${CORRECT_DIR}/srt_postprocess.py" "<_2c_reviewed.srt>" "<最終輸出路徑>_2c_final.srt" --stats --terms "${TERMS}"
   else
       python3 "${CORRECT_DIR}/srt_postprocess.py" "<_2c_reviewed.srt>" "<最終輸出路徑>_2c_final.srt" --stats --ref "<preprocessed SRT 路徑>" --terms "${TERMS}"
   fi && \
   # 第二層保險：postprocess 後再掃一次（含 Type B/C 啟發法，處理 split 殘留）
   python3 "${CORRECT_DIR}/srt_strip_commentary.py" "<最終輸出路徑>_2c_final.srt"
   ```

### Step 2d: 名詞查證 pass（主 session；sidecar 全缺時自動 no-op）

校正 subagent 只標記不查證（它們刻意離線）。本步在 `_2c_final.srt` 產出後、Step 4 壓字幕**之前**執行——聚合 sidecar、查證、修 final srt：

1. **聚合＋新鮮度檢查（deterministic）**：
   **先確認所有段落都已完成**——比對 `_seg_*_corrected.srt` 的數量與 `srt_prepare_segments.py` 回報的段數是否相等，不等就等到相等再聚合。校正 subagent 是先寫 corrected.srt 再寫 sidecar，**在還有段落未完成時聚合會靜默漏掉後到的 sidecar**（2026-08-13 技術分析-8月-02 實例：聚合當下只看到 4 個，seg 8 的第 5 個稍後才落檔，該項未經查證就進了成品）。
   確認完整後收集 `_seg_*_uncertain.json`；逐檔重算對應 `_seg_N_corrected.srt` 的 SHA-256 與 envelope 的 `corrected_sha256` 比對——**corrected 檔不存在、缺 hash 欄位、或 hash 不符 → 丟棄該 sidecar 並警示**（stale 殘留）。通過者以 normalized term 去重聚合。零 sidecar → 本步結束（no-op）。
   **驗證結果必須落盤成 `_sidecar_audit.json`**（每個 sidecar 一筆：檔名、pass/stale、當下重算的 hash、聚合時間）。理由：sidecar 本身刻意保留供事後稽核，但它的 hash 錨點 `_seg_N_corrected.srt` 會被 Step 5 清理，**清理後就永遠無法再驗證這些 sidecar 是否新鮮**（2026-08-13 實測：補驗 seg 8 時 corrected 檔已刪，算不出 hash）。把「當初驗過、結果為何」寫下來，稽核材料才是完整的。`_sidecar_audit.json` 與 sidecar 同樣不清理。
   **「聲稱保留」逐條 grep 確認**：sidecar 與校正/複查 subagent 回報中每一條「存疑但保留原樣」的條目，都要拿**原文**（term＋context）grep final SRT 確認真的還在——grep 不到＝subagent 回報與檔案不符（實際已改），比對 `_seg_N_corrected.srt` 找出實際套用的版本，由主 session 按下方 L3 規則重新判斷採哪一版並列報告，語意反轉項必標出（2026-07-25 技術分析-7月-05 實例：段 9 回報「保留」實已套 VV 反義版「我不能很黏」，靠此 grep 抓到）。
2. **四層查證**（同 speech-to-prose Step 3.5；查不到證據時走 L3 判斷，不是原樣放著）：
   - **L0 全文內部交叉比對（最優先）**：`python3 "$SP_DIR/scripts/noun_xref.py" --term "<詞>" ... <_2c_final.srt> <ASR 原始 srt> <_vibevoice.srt> --json`（`SP_DIR=~/.claude/skills/speech-to-prose`），LLM 判讀候選段落語境是否指向同一實體（實例：KISS 在他處被聽對成 keys）。**雙路 ASR 一致不等於正確**：兩路都寫同一個詞時，只有在「正解與錯字不同音」時才是強證據；**候選高度同音時兩個模型會一起滑向同一個錯字，一致性失去鑑別力**，必須找第三方來源（投影片／畫面 OCR／外部查證）。2026-08-13 同一支影片的兩個對照：「週期架構 vs 週期結構」架 jià／結 jié 不同音，雙路各自一致即可採信；而「動畫 dònghuà vs 鈍化 dùnhuà」上百處、「三足 zú vs 三竹 zhú」兩處，都是雙路一致但雙路皆錯，前者靠投影片術語表判回、後者靠中性 WebSearch 收斂（三竹資訊為台股券商看盤系統主要資訊商）。**「三足系統」那兩處沒有任何 subagent 標記過**——字面通順、無內部矛盾的錯誤不會進 sidecar，只能靠主 session 讀 VV 全文時撞見，所以 Step 2d 不能只處理 sidecar 列出的項目。
   - **xref 必須對「錯詞＋每個 guess 候選」都跑**，不能只搜錯詞：候選在全片他處以雙路一致形式出現即為有效收斂證據（2026-07-25 技術分析-7月-04 實例：「棄牌」xref 無果判 L3，但候選「技法」在同片 00:19:44 已正確出現；「市值關卡」有兩處「市值」雙路一致佐證——證據都在，只因未搜候選側而漏接，最後靠用戶裁決）
   - **L1 本地**：講者 terms 檔、`_slide_terms.txt`（畫面 OCR 是 ground truth）、wiki
   - **L2 中性 WebSearch**：query 只准用上下文關鍵詞、**禁止放入猜測答案**（防確認偏誤）；得候選清單後才驗音近
   - **L3 未收斂 → 主 session 按判斷直接改，但全部列進報告**（2026-09-29 用戶定案：用戶沒時間逐條裁決，要成品先能用、清單留著之後有空再回聽）。判斷依據依序：前後文語意與講者的論證邏輯／講者在全片其他處的用法（例：他處也說「卡掉」→ 視為口頭禪保留）／同片的系統性誤聽型態（例：「債」反覆被聽成「再」「賽」）／兩路 ASR 哪一路讀得通。候選都讀不通、也想不出更好的字 → 保留 ASR 原文。**極性相反**（一路有「不」另一路沒有）照樣要判斷，但沒有第三方證據時偏向保留 ASR 原文，並在報告標出。字幕內一律只放判斷後的文字，**不加任何註記**（字幕是螢幕顯示格式、校正契約嚴禁 commentary 入字幕，與 speech-to-prose 的〔註〕標記刻意不同）；改了什麼、原本是什麼、為什麼這樣選，全部進報告
3. **套用門檻**（其一，且候選必須不靠 guess 發現）：L0 內部證據／L1 權威對應（全同音）／L2 雙重收斂（換 query 措辭結果不變）。未達門檻的項目不是放著不動，而是走 L3 判斷。**不可驗證類**（會員 ID、暱稱、私人人名）永不查。
4. **定位替換**（cue 編號經 merge 已重編，**不得**用 cue 定位）：對每個 mapping，在 final srt 找「起始時間 ∈ sidecar `ts` ± 2s 且文字含 `term`」的條目——命中恰 1 條才改；0 或多條 → 列報告人工確認。L0 發現的額外變體出現處逐處確認語境後才改。**絕不全檔字串替換**。
5. **量上限**：聚合後 ≤30 個獨特名詞進查證（超額按出現段數×重要性取前 30）；WebSearch 短片（≤55min）≤10 次、長片 ≤20 次；溢出必回報統計。
6. **回寫 terms 檔**：確認 mapping 寫入講者 terms 檔——provenance 獨立註解行在前、mapping 行純 `wrong→correct`（行內 `#` 會被 parser 吃進 term，禁止）；寫前 grep 防重複。
7. **報告**：逐 mapping 一行 `原詞 → 新詞 @ HH:MM:SS（證據層級）`＋考慮過的候選與淘汰理由＋溢出統計。L3 判斷改動與 L3 保留項**一律進「完成後回報」的未收斂清單**，不因為已經改了就省略。

### Step 3: 術語自動學習（每次必跑）

每次 pipeline 完成後自動執行，不需要用戶觸發。用 `srt_learn_terms.py`（可一次帶多部影片的 pairs）：

```bash
python3 "${CORRECT_DIR}/srt_learn_terms.py" \
    --pairs "<2a_preprocessed.srt>:<2c_final.srt>" \
    [--pairs "<另一部 2a>:<另一部 2c_final>" ...] \
    --terms "${TERMS}" \
    --preprocess "${CORRECT_DIR}/srt_preprocess.py" \
    --min-count 2
```

腳本完成：difflib 比對 replace 操作、噪音過濾（標點/大小寫/人稱代詞/超長片段）、出現次數統計、
已收錄判斷（詞級解析 terms 與 preprocess AST，非子字串粗查）、分類建議（preprocess vs terms），
輸出 markdown 候選表（含 already 標記）。

主 agent 接手：
1. 從候選表挑出值得收錄的項目（already 標記非 `-` 的跳過；單一英文字母對、過於語境特定的修正不收）
2. **向用戶展示篩選後清單**（含次數和範例），請用戶確認後寫入對應檔案
3. 沒有候選 → 告知用戶「本次無新術語」即可

### Step 4 (有影片檔時): 合併字幕進影片

只有輸入是影片檔（YouTube 下載的 mkv 或本地影片）時才執行。音檔輸入跳過此步。

```bash
ffmpeg -y -i "${VIDEO_DIR}/<影片檔名>" -i "${VIDEO_DIR}/<_2c_final.srt>" \
  -c copy -c:s srt \
  -metadata:s:s:0 language=chi -metadata:s:s:0 title="繁體中文" \
  "${VIDEO_DIR}/<影片檔名>_sub.mkv"
```

說明：
- `-c copy`：影音串流直接複製，不重新編碼，幾秒內完成
- `-c:s srt`：字幕軌使用 SRT 格式嵌入
- 產出檔名：原影片檔名加 `_sub` 後綴，如 `影片標題 [ID]_sub.mkv`
- 所有產出都在 `${VIDEO_DIR}/` 內
- 原始影片檔和 SRT 檔都保留，不刪除

### Step 5: 清理暫存檔

pipeline 完成後，刪除 `${VIDEO_DIR}` 內的中間產物，只保留成品：

```bash
find "${VIDEO_DIR}" -maxdepth 1 \( \
    -name "_seg_*.srt" -o -name "_ctx_*.txt" \
    -o -name "_vv_ref_*.txt" -o -name "_caption_ref_*.txt" \
    -o -name "_review_seg_*" -o -name "_system_prompt.txt" -o -name "_review_prompt.txt" \
    -o -name "_terms_*.txt" -o -name "_review_terms_*.txt" -o -name "_seg_*_receipt.txt" \
    -o -name "_read_codes.json" -o -name "_review_read_codes.json" -o -name "_*_local.txt" -o -name "_user_*.txt" \
    -o -name "*_vvpart*" \
    -o -name "*_vv_part*" -o -name "*_part*_vibevoice.json" \
    -o -name "*_part[0-9].wav" -o -name "*_benchmark.txt" \
    -o -name "_watchdog_status.json" -o -name ".correct.launch" -o -name ".review.launch" \) -delete
# subtitle.sh 產生的全長 wav（如有）
rm -f "${VIDEO_DIR}/<影片檔名同名>.wav"
```

（用 find 而非裸 glob：zsh 預設 NOMATCH，任一 pattern 沒匹配整批會 abort。
`*_vv_part*` 與 `*_part*_vibevoice.json` 是舊版手動切段流程的檔名慣例 — 刻意保留以清理舊 run 殘檔，非失效引用。）

清理完 `${VIDEO_DIR}` 後，也要檢查 pipeline 過程中是否在其他位置留下暫存檔（如 /tmp 下的 WAV 等），有的話一併刪除。

保留的成品（供除錯與階段比較）：
- 原始影片/音檔
- ASR 原始 SRT（`.srt`）
- VibeVoice SRT + JSON（`_vibevoice.srt`、`_vibevoice.json`，如有）
- 預處理後（`_2a_preprocessed.srt`）— 可比較 ASR→預處理的差異
- LLM 校正後（`_2b_corrected.srt`）— 可比較預處理→LLM 校正的差異
- 複查後（`_2c_reviewed.srt`）— 可比較校正→複查的差異
- 最終成品（`_2c_final.srt`）— 經後處理（時間軸還原+強制拆句）的最終版
- 字幕影片（`_sub.mkv`，如有）
- 投影片術語（`_slide_terms.txt`，如有）
- 分段計時紀錄（`_timing.jsonl`）— **不清理**，跨影片比較耗時的唯一依據
- 名詞查證 sidecar（`_seg_*_uncertain.json`，如有）— **刻意不清理**：它是 Step 2d 未收斂項的唯一稽核材料（原詞／時間／上下文／候選），刪掉就無法回溯「當初為什麼判 L3」。它長得像暫存檔，但不是 — 不要順手加回上面的清理清單。
- 名詞查證稽核紀錄（`_sidecar_audit.json`，如有）— **同樣刻意不清理**：sidecar 的 hash 錨點（`_seg_*_corrected.srt`）在本步被刪除後，這是唯一還能證明「這些 sidecar 當初通過新鮮度檢查」的憑證。

## 完成後回報

執行完畢後，回報：
- 產出檔案路徑（含字幕影片路徑，如有）
- 投影片術語來源：用戶給的檔現抽／指紋命中精簡版／沒給檔但標題命中精簡版／完全沒有（沒有時提醒用戶補給）
- ASR 字幕段數 → 預處理後段數 → 校正後段數
- 名詞查證摘要（Step 2d：查證 N／修正 M／未收斂 L3 數（其中按判斷改 X／保留 Y）／溢出 O／丟棄 stale sidecar 數；有修正時附逐條 mapping＋證據層級、未收斂項附候選與理由；零 sidecar 則「無可疑名詞」）
- **未收斂項一律按時間順序由前到後列出**（2026-08-15 用戶要求）：不要按 sidecar 檔案順序、不要按段號、不要按證據層級分組。用戶是拿這份清單逐條回聽原音裁決的，時間亂跳會讓他在時間軸上來回找。每列一行 `HH:MM:SS ｜ 字幕現況 ｜ 我怎麼判斷（改了：原本→現在＋理由；或沒改＋理由）`，清單標題寫明「已按判斷處理，供之後回聽」，極性相反（一路有「不」另一路沒有）的項目要標出來，那類最容易看走眼。
- **ASR 補丁區（如有）：逐段列出起止時間，明確提醒用戶播放該區段人工確認時間軸與內容銜接**——含 Step 1.5 的 Breeze 自動修復區與 Whisper fallback 區，兩者機制相同（截音檔獨立重跑＋偏移計算 patch 回去），是全片時間軸風險最高處，自動驗證抓不到整體漂移（沒有補丁則不用提）
- 術語學習結果：新增了哪些術語/preprocess 規則，或「無新術語」
- 分段耗時：貼 `stage_timer.py summary` 的輸出表（含 TOTAL），並點出最花時間的一兩段

**給用戶回聽的清單不准直接指向 `_seg_*_uncertain.json`／`_uncertain_all.json`**（2026-10-07 用戶抓到）：那些是 subagent 的原始紀錄，時間是自報的（實測最多差 54 秒，加上 postprocess 拆句後起點會變，用戶拿時間去搜常找不到），也沒有「最後改成什麼」。要另外產 `_uncertain_review.md`：每項拿原文搜 `_2c_reviewed.srt` 定位 → 填實際時間、原始辨識（2a 同時段）、現在字幕（final 同時段）、判斷結果（保留／有校正改成什麼／帳號不查／用戶已確認），按時間排序。

**subagent 回報的時間軸不可信，一律重新 grep**（2026-08-14/15 技術分析-8月-03～05 三集連續實證）：
同一批校正/複查 subagent 反覆出現時間偏移，型態有三種——**整整差一小時**（8月-03 段 9 把
`01:15:56` 之後的條目全報成 `00:16:01`，差 3600 秒）、**段內相對時間混進正常時間軸**
（8月-05 段 3 寫成「00:29:47（09:47附近）」）、**憑印象報錯位置**（8月-05 複查把只出現在
`00:25:02` 的句子報成 `00:09:34`）。三次都靠下面這條規則接住，成品沒有受影響。
檔案本身的時間軸每次都是對的——錯的只有 subagent 自由文字裡的描述，所以不必重跑校正，
只要不採信回報文字即可。

**時間點 hard rule（2026-07-24 技術分析-7月-03 用戶抓到兩處報錯時間後立規）**：報告中出現的
**每一個時間點**（疑點、修正、抽查建議）都必須「拿引用文字 grep final SRT」解出實際時間軸後填入。
**禁止**由條目編號、段落位置或任何比例心算換算時間——subagent 自由文字常回報 cue 編號（如
「415-416 有語意疑點」），cue 編號經 merge/postprocess 已重編且與時間非線性對應，腦補換算
必錯（實例：cue 415 估成 ~26 分，實際 17:26；cue 216 估成 16:12，實際 8:47）。grep 找不到
引用文字時，照原文回報並標註「時間未定位」，不要給估算值。

## 注意事項

- `subtitle.sh` 是前景長時間命令，用 Bash 工具執行時可設定 timeout 600000ms；這只適用前景 `subtitle.sh`，不得套到背景等待器。背景啟動 bad：把 `nohup python3 ... &` 塞進 background Bash。背景啟動 good：`cd "${VIDEO_DIR}" && python3 ...` 搭配工具層 `run_in_background:true`，且命令內無 inner backgrounding。
- **絕對不要用 Bash 跑 `srt_correct.sh`** — 它內部的 `claude -p` 在 Claude Code session 內會被 CLAUDECODE 環境變數阻擋，導致卡住或失敗。必須用 Agent tool + model: "sonnet" 替代
- Agent subagent 自己讀取 system prompt 和段落檔案，主 agent 不要把 SRT 內容 inline 到 Agent prompt 裡（避免撐爆主 context）
- **切分預設走動態 token 預估（雙約束 `--max-tokens 8000` + `--max-entries 200`），不要帶 `--seg-size`**：段太大時 Sonnet subagent 的 Write 會撞 32K output token 上限失敗。真正歸因不是 SRT 文字量（實測 ~35 token/條），而是看不到的 thinking + Write 序列化開銷——所以用「條數硬上限 200」當代理保護，不能只憑 raw token 放大段長。跨 6 影片失敗率曲線實測：150→14%、**200→18%**、250→44%、275→80%、300→71%，拐點在 200→250 間，200 是引爆前的最大安全 cap（殘餘 18% 由合併 gate 自動重派兜底）。`--seg-size N` 仍可切回舊固定模式（逃生艙）。詳見 Step 2b 切分指令下的說明
- 術語表 `terms_austin_v2.txt` 是 Austin 專用。未來有其他講者，建立新的 `terms_<講者>.txt`
