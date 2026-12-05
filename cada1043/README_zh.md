# cada1043 — ICCAD 2026 競賽題目 A（中文說明）
## LLM 輔助的網表探索與轉換（LLM-Assisted Netlist Exploration and Transformation）

本文件用中文說明：(一) 題目在做什麼、(二) 我們的系統架構、(三) 怎麼使用整個流程。
英文版完整文件請見 `README.md`。

---

## 一、題目介紹（用白話講）

**情境**：傳統 EDA 工具很強，但指令多、語意複雜、流程又長，非專家很難用。
這題要我們做一個「**用自然語言操作 EDA 的代理人 (agent)**」：使用者用一句話描述想做的事，
系統自己把它翻成一連串 EDA 操作，在一個**閘級 (gate-level) Verilog 網表**上執行，
再把分析結果或修改後的網表回給使用者。

**系統必須包含兩塊**（題目明說可自由實作）：
1. **EDA 後端**：自己定義並實作一組網表分析／轉換的操作（我們完全自建）。
2. **AI 代理人前端**：用 LLM 把自然語言翻成上面那組操作。
   - 評測時只能用 **gpt-4o-mini** 或 **claude-haiku-4-5**（Q4），且只能透過 API（不能微調）。

**輸入／輸出協定（很重要，做錯就 0 分）**：
- 自然語言請求從 **stdin** 進來，**一行一個請求**。
- 每個回答要印到 **stdout**，並用標籤包起來：
  ```
  #RESPONSE <id>
  ...回答內容...
  #END <id>
  ```
  `<id>` 從 1 開始遞增；評測環境**看到 `#END <id>` 才會送下一行**。
- 每個 testcase 的所有回答還要**另存一份**到 `<case_name>.log`。
- 開頭會有一行「This is the beginning of a new testcase. The case name is testNN.」
  這行就是 response 1，要用它決定 log 檔名。
- 執行檔命名規則：`cada<隊號>_<階段>`，我們的是 **`cada1043_alpha`**，
  呼叫方式：`./cada1043_alpha -config <設定檔路徑>`。
- 每個基本操作限時 **60 秒**，其他請求 **300 秒**（Q18）；只能**單執行緒**（Q21）。

**網表長相**（題目 3.2 + Q&A）：
- 只有一個 module、扁平、無階層。
- 基本閘：`and/or/nand/nor/xor/xnor`（2 輸入 1 輸出）、`not/buf`（1 輸入 1 輸出）。
- 正反器：`dff(.RN,.SN,.CK,.D,.Q)`，RN/SN 為**低態有效**（Q12）。
- 可有 bus（如 `input [31:0] a;`）、常數 `1'b0/1'b1`、可能有浮接埠（Q5.6）。
- 閘寫法是「**輸出在前、輸入在後**」：例如 `xnor g0(n3[23], n874, n1028);`。

**三大題型（Section 4）**：
1. **基本操作**：讀檔、寫檔。
2. **分析題**：路徑性質、錐 (cone)、深度、fanout、布林等價…等（要回答正確值）。
3. **轉換／最佳化題**：改網表並驗證限制（如「最大 fanout ≤ 4」「只用 NAND+NOT」）。
   - **硬性條件違反 → 該 testcase 0 分**；最重要的是「**功能不能改變**」(combinational equivalence)。
   - 最佳化題用 `cost_min / cost` 排名（cost 在 prompt 內定義，例如「最大邏輯深度，越小越好」）。

**評分**：每題 1 分；分析題答對才得分；轉換題所有硬條件都滿足才算；最佳化題比 cost。
評測用 **LLM-as-a-judge 看語意是否正確**（Q14），不是逐字比對；還會有**隱藏題**（Q6.2/Q20）。

---

## 二、我們的系統架構（為什麼這樣設計能拿分）

評測模型很小、又不是 temperature=0（不穩定）。所以我們的核心原則是：

> **LLM 只負責「聽懂要做什麼」，所有「計算」都由我們自建、保證正確的引擎完成。**

分三層：

| 層級 | 檔案 | 角色 |
|------|------|------|
| **規則路由器** | `router.py` | 主力。用正規表示式把每句話對應到一個工具。**公開 40 題 459 行全部命中 (100%)**。 |
| **LLM** | `llm_client.py` | 後備。只有路由器不認得（例如隱藏題的新講法）時才呼叫，用 function-calling 選工具。 |
| **EDA 引擎** | `analysis/funceq/transforms/optimize` | 真正做事。**永遠不靠 LLM 算答案**，所以答案精確可重現。 |

**轉換為什麼安全？** 每個轉換都是「**數學上等價的局部改寫**」：
De Morgan 換底、XOR/XNOR 標準展開、常數傳播、雙反相器消除、不影響輸出的死碼清除、
重複閘合併（用多組亂數模擬簽章 + 拓樸順序選代表，保證不產生迴路）。
所以「功能不變」這個最重要的硬條件**天生成立**；流程跑完還會再用模擬對照原始網表確認一次。

**完全離線可跑**：引擎只用 Python 標準函式庫，不需 `pip install`（Q5.2/Q6.1b）；
LLM 的 HTTP 呼叫用內建 `urllib`。沒有 API key 時自動切換成 `router_only`（純規則、純離線）。

---

## 三、檔案總覽

```
cada1043/
├── cada1043_alpha          # 進入點包裝腳本：./cada1043_alpha -config <cfg>
├── build.sh                # 用 PyInstaller 打包成單一執行檔 dist/cada1043_alpha
├── run.sh                  # 用「跟評測一樣的方式」跑單一 testcase
├── config.yaml             # LLM 設定（Section 6.2 / Figure 6 格式）
├── src/
│   ├── main.py             # stdin/stdout 協定（#RESPONSE/#END + 寫 <case>.log）
│   ├── agent.py            # router-first 協調器
│   ├── router.py           # 自然語言→工具 的規則路由（公開題 100% 命中）
│   ├── llm_client.py       # OpenAI + Anthropic function-calling（urllib、重試）
│   ├── config.py           # YAML 讀取（內建 mini parser，離線可用）
│   ├── tools.py            # 工具註冊表 + 分派 + 回答格式化 + Context（狀態）
│   ├── netlist.py          # Design / Gate 資料模型（位元級網路、DFF 模型）
│   ├── verilog_reader.py   # 強健的閘級 Verilog 解析器
│   ├── verilog_writer.py   # 網表輸出（功能等價即可，Q25）
│   ├── analysis.py         # 錐、深度、fanout、路徑、cut、暫存器路徑、埠…
│   ├── funceq.py           # 模擬 + 窮舉/SAT 等價、常數、對稱、布林式…
│   ├── transforms.py       # 清除、合併、改名、緩衝器、換底、XOR 展開…
│   └── optimize.py         # 等價保證的深度/面積最佳化（可選 ABC 後端）
└── tests/
    ├── smoke_test.py       # 快速單元測試
    └── run_all_offline.py  # 40 題回歸測試 + 等價驗證
```

---

## 四、整個流程（一個請求的旅程）

```
 stdin（一行一個自然語言請求）
        │
        ▼
   main.py 主迴圈 ── 配 response id、寫 log
        │
        ▼
   router.route()  ──命中──►  (工具, 參數)
        │ 沒命中
        ▼
   llm_client（gpt-4o-mini / haiku-4.5）──function call──► (工具, 參數)
        │
        ▼
   tools.dispatch ── 在 Design 上跑「確定性引擎」(分析/轉換/最佳化)
        │
        ▼
   #RESPONSE <id> … 答案 … #END <id>   →  stdout（並 flush）
                                       →  <case>.log
```

- 巨量結果（例如「列出全部 19,682 個 NAND」「列出 289,366 條路徑」）會**寫到檔案、回傳路徑**（Q16/Q21.3）。

---

## 五、怎麼使用（最常用的三種方式）

### 方式 A：跑單一題（開發用）
```bash
cd cada1043
./run.sh ../testcases/cases/test32 config.yaml
```
會在 `../testcases/cases/` 產生 `test32.log` 與 `test32_out.v`。

### 方式 B：完全模擬評測環境
```bash
cd ../testcases/cases          # 工作目錄要放著各 testcase 資料夾
python ../../cada1043/src/main.py -config ../../cada1043/config.yaml < test32/prompt.txt
```
或用包裝執行檔：
```bash
../../cada1043/cada1043_alpha -config ../../cada1043/config.yaml < test32/prompt.txt
```

### 方式 C：40 題一次跑完並驗證（離線、不用 key）
```bash
cd cada1043
python tests/run_all_offline.py     # 每題：是否乾淨執行 + 輸出網表是否與原始等價
python tests/smoke_test.py          # 引擎單元測試
```

> **Windows 開發**：在 PowerShell 用
> `python src\main.py -config config.yaml < ..\testcases\cases\test32\prompt.txt`，
> 或用 Git-Bash。最終要交的是 Linux（RHEL 8）執行檔，用 `build.sh` 在 Linux 上打包。

### 打包成繳交用的單一執行檔
```bash
cd cada1043
./build.sh alpha        # 產生 dist/cada1043_alpha（之後階段改成 beta / final）
```
把 `dist/cada1043_alpha` 和 `config.yaml` 一起放到評測機，主辦方會用
`./cada1043_alpha -config config.yaml` 來跑。

---

## 六、設定檔 `config.yaml`

格式照題目 6.2。開發時填**自己的** key（Q7/Q24）；評測時主辦方會換成他們的 key（Q41）。
```yaml
provider: "openai"            # 或 "anthropic"
openai:    { api_key: "<你的KEY>", model: "gpt-4o-mini" }
anthropic: { api_key: "<你的KEY>", model: "claude-haiku-4-5" }
generation: { temperature: 0.2, max_output_tokens: 4096 }
agent: { mode: "router_first" }   # router_first（建議）/ llm_first / router_only
```

---

## 七、目前狀態與後續強化方向

- **公開 40 題全數通過**：每題乾淨執行、回答數正確、輸出網表都通過功能等價驗證
  （見 `tests/run_all_offline.py`）。最慢約 8 秒，遠低於 60/300 秒限制。
- **要拚最佳化題的名次**：把一個靜態編譯的 `abc`（Berkeley ABC，Q15 允許）放到
  `cada1043/bin/abc`（或 PATH），`optimize.py` 會自動使用並再次驗證等價，深度/面積會更好。
- **要對超大電路做精確 SAT 等價**：開發時 `pip install python-sat`，`funceq.py` 會自動採用；
  沒有時就用「≤16 變數窮舉 + 大量亂數模擬」當後備（公開題已足夠）。
- **遇到沒命中的新講法（隱藏題）**：在 `router.py` 加一條規則，或交給 LLM 後備；
  對應的工具加在 `tools.py` 的 `_TOOLS`，要讓 LLM 知道就再加進 `TOOL_SCHEMAS`。
