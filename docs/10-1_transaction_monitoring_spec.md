# 細部規格 — 交易監控 / 可疑交易（transaction monitoring）〔範圍一〕

> 上層文件：`00_overall_spec.md`　相關：`08-1_kyc_spec.md`（KYC 等級 `kyc_tier`）、`09-1_permission_spec.md`（合規角色）、`05-1_settlement_spec.md`（成交結算）
>
> 本檔涵蓋範圍一（純內部帳本、不碰鏈、無外部名單／IP／姓名檢核）能做的部分。真實可疑交易情境表大多需外部能力或屬範圍二，列為預留（見開發方規格 §7）。本輪只實作**框架 + 一個情境 S22**（其下含 T1、T2 兩條子規則）。
>
> **資料結構決策**：情境（S，如 S22）與子規則（T，如 T1／T2）**分兩張表**。一個情境含多條子規則，情境與子規則**都能各自啟用／停用、各自設門檻**。案件命中時 FK 記到「命中哪條子規則」，方便按規則做統計與審核。

---

## 一、需求方規格

### 1. 目的

持續監控交易、辨識可疑交易並在必要時通報，是反洗錢／打擊資恐（AML/CFT）的法定義務，一般稱交易監控（KYT，認識你的交易）與可疑交易申報（STR/SAR）。它與身分驗證（KYC）互補：KYC 認「人」，交易監控認「交易行為」。監控是**旁路**——只辨識與記錄，不阻斷正常交易。

### 2. 運作方式（三步）

1. **維護一張可疑樣態表**：每個「情境」描述一類可疑行為，其下可含多條「子規則」，各自描述『什麼樣的交易行為算可疑』、含門檻參數與是否啟用，由合規／管理人員維護。門檻**依客戶風險等級分級**（風險越高、門檻越低、越容易被標記；等級見 KYC 的分級）。
2. **成交時比對**：每筆成交產生後，系統就拿它去比對「啟用中的情境底下、啟用中的子規則」。
3. **命中就產生待審案件**：命中任一子規則，寫一筆**可疑案件**進待審清單（記下命中哪條子規則），而**交易本身照常完成、不擋**。合規人員再逐案審核結案，並決定是否通報（疑似洗錢／資恐則提報 STR/SAR）。

### 3. 樣態的維護

- 情境與子規則皆可**啟用／停用**：可以整個情境關掉，也可以只關掉其中一條子規則（例如 S22 只留 T1、暫停 T2）。
- 每條子規則的門檻參數可獨立調整。
- 監控型別分「系統」（自動比對）與「人工」（合規人員自行認定建案）；人工型情境沒有自動子規則。
- 樣態的監控邏輯與門檻**不對外公開**，避免客戶得知後規避。

### 4. 本輪實作的情境：S22 — 新戶或靜止戶突然大量交易

情境描述：『新註冊或一定期間無交易之帳號突然有大量交易，且與其身分顯不相當或無合理原因者。』其下兩條子規則各自獨立、參數不同、可各自啟停：

- **T1 新戶突增**：客戶註冊後短期內（如 3 天）累計交易額達門檻。
- **T2 靜止戶突增**：客戶長期（如 6 個月）無交易後，短時間內（如 24 小時）累計交易額達門檻。

達門檻即命中（產生系統告警），交易照常，轉合規人工審核判斷是否「與身分顯不相當或無合理原因」。交易額以參考法幣估值（把各幣別成交金額換算成同一法幣後累計，換算基礎同出金額度）。

### 5. 命中後的處理與審核

- 命中只**記錄待審**（並記下命中哪條子規則），交易照常（本輪不暫停交易）。
- **合規角色**檢視待審清單、逐案審核**結案**，並標記**是否通報**（誤報則不通報；疑似則通報 STR/SAR），並留審核理由與審核者。
- 其他角色不得檢視或處理案件。

### 6. 驗收條件

- 情境可建立、可啟用／停用；子規則可建立、可各自啟用／停用。
- S22 的 T1／T2 各依自己的門檻與時間窗命中即產生待審案件（記下命中的子規則）；未達門檻不產生；情境或該子規則停用則不評估、不產生。
- 門檻依客戶等級不同；T1 與 T2 門檻互相獨立。
- 命中**不影響**成交與結算（交易照常完成）。
- 合規角色可列待審、審核結案（並標記是否通報）；非合規角色被拒。

### 7. 範圍一做得到 / 做不到（誠實邊界）

**做得到（用內部成交資料）**：交易類「金額／筆數 × 時間窗」樣態（如累計交易額、新戶／靜止戶突增）、以及合規人工建案。

**做不到、列為預留（需外部能力或屬範圍二）**：IP 地理位置、姓名檢核／制裁名單、鏈上分析／混幣器／轉出外部錢包（範圍二）、同業拒絕名單、證件影像辨識、法人實質受益人等。各情境所需能力見開發方規格 §7。

---

## 二、開發方規格

> 新增 app：`monitoring`。依賴方向：`monitoring` 向下依賴 `transaction`（讀成交）、`member`（讀 `kyc_tier`）、`currency`（`fiat_rate` 估值）；它在依賴鏈最上層，被成交路徑呼叫、不被下層 import，故不造成循環。契約見 `monitoring/tests/test_monitoring.py`。

### 1. 資料模型（三張表）

#### 1.1 `SuspiciousScenarioModel`（可疑情境設定表，S）

| 欄位 | 型別 | 說明 |
|---|---|---|
| `code` | `CharField(10)`, unique | 情境代碼，如 `S22` |
| `description` | `CharField` | 說明／名稱 |
| `monitor_type` | `choices`（`SYSTEM` / `MANUAL`）| 系統自動比對 / 人工建案 |
| `enable` | `BooleanField(default=False)` | 情境是否啟用（適用）|

多個情境可同時啟用（與 `LegalTenderModel` 的「最多啟用一筆」不同，這裡沒有互斥）。情境層不放門檻參數——參數全在子規則層。

#### 1.2 `SuspiciousRuleModel`（可疑子規則設定表，T）

| 欄位 | 型別 | 說明 |
|---|---|---|
| `scenario` | `FK → SuspiciousScenarioModel`, `related_name="rules"` | 所屬情境 |
| `code` | `CharField(10)` | 子規則代碼，如 `T1`／`T2`（同一情境內唯一）|
| `description` | `CharField` | 說明／名稱 |
| `enable` | `BooleanField(default=False)` | 子規則是否啟用 |
| `params` | `JSONField(default=dict)` | 該子規則的門檻與時間窗（依 tier 門檻）。S22 T1／T2 的格式見 §3 |

約束：`UniqueConstraint(fields=['scenario', 'code'])`——`code` 只在同一情境內唯一（每個情境都可以有自己的 `T1`）。

#### 1.3 `SuspiciousCaseModel`（可疑案件 / 待審清單）

| 欄位 | 型別 | 說明 |
|---|---|---|
| `case_number` | `CharField(32)`, unique, `default=generate_hex_uuid` | 案件編號（比照 `order_number`／`transaction_number`，`from common.func import generate_hex_uuid`）|
| `user` | `FK → User` | 被標記的客戶 |
| `scenario` | `FK → SuspiciousScenarioModel` | 命中哪個情境 |
| `rule` | `FK → SuspiciousRuleModel (null=True, SET_NULL)` | 命中哪條子規則（人工建案可為 null）|
| `status` | `choices`（`PENDING` / `CLOSED`），預設 `PENDING` | 審核生命週期：待審 / 結案 |
| `reported` | `BooleanField(null=True, default=None)` | 是否需通報(STR/SAR)。`None`＝未決（待審時）、`True`＝需通報、`False`＝不需通報（`True`/`False` 皆為審核時的決定）。與 `status` 正交 |
| `detail` | `JSONField(default=dict)` | 命中細節（執行結果）：時間窗、當時套用的門檻、累計金額，**以及湊到門檻的成交快照**（`transactions`，供審核查證）。命中哪條子規則看 `rule` FK、不重複存。結構見 §3 |
| `ref_type` / `ref_id` | `CharField`（軟參照）| 觸發來源（不 FK）。`ref_type`＝來源 model 的 `__class__.__name__`（類別名，如 `TransactionModel`）、`ref_id`＝`str(來源.id)`。人工建案無交易來源時 `ref_type="manual"`、`ref_id=""`（與 `ledger` 同一慣例）|
| `reviewer` | `FK → User (null=True, SET_NULL)` | 審核者（合規）|
| `review_note` | `TextField(blank, default="")` | 審核理由 |
| `created_at` / `reviewed_at` | | 建立 / 審核時間（`reviewed_at` 審核時才填）|

狀態機：`status` 只有 `PENDING → CLOSED`（審核時結案）、`CLOSED` 為終態不再變；是否需通報記在獨立的 `reported`：建案時 `None`（未決），審核時決定 `False`（不需通報）或 `True`（需通報），與結案正交。`status`／`reported` 會更新（非 append-only）。同時保留 `scenario` 與 `rule` 兩個 FK：系統案件兩者都有（`rule` 由 `rule.scenario` 也推得出，`scenario` 為方便查詢的去正規化欄位）；人工案件（`monitor_type=MANUAL`）只有 `scenario`、`rule` 為 null。

**每命中一列、不寫入聚合**（走法一）：一筆成交每命中一條子規則就存一列；同一人多次不同成交命中就是多列，審核時再依人聚合顯示、批次處置（見 §4）。為擋 Celery 重送造成同一次命中重複建列，`Meta.constraints` 加部分唯一約束：

```python
models.UniqueConstraint(fields=['user', 'rule', 'ref_id'],
                        condition=models.Q(rule__isnull=False),
                        name='uniq_case_per_hit')
```

同一筆成交（`ref_id`）對同一子規則（`rule`）只會有一列；人工案件（`rule` 為 null）不受此約束、可多列。

### 2. 成交時的評估 hook

- 監控走 **Celery 背景任務**（監控本質是旁路的背景工作），分層同 `match_order`／`send_to_match_market`：
  - `monitoring/services.py` 的 `evaluate_transaction(transaction)` 是**純函式**（收 transaction、做評估與建案），對成交的**買方與賣方各評估一次**（一筆成交是雙方各自的交易行為）。單元測試直接呼叫它、不碰 Celery。
  - `monitoring/tasks.py` 的 `celery_evaluate_transaction(transaction_id)` 是 `@shared_task` **薄殼**：重抓 `TransactionModel` 後呼叫 `evaluate_transaction(tx)`（以 `from monitoring.services import evaluate_transaction` 引入；測試 patch `monitoring.tasks.evaluate_transaction`），並 **try/except 吞例外記 log**（旁路，不得外傳）。
- 位置與派發：`transaction/services.py` 的 `match_order` 在 atomic 內每建一筆 `TransactionModel` 就把其 **id** 收進清單，**離開 `with transaction.atomic():` 區塊（已 commit）後**再逐筆派任務、傳 id 不傳物件：

```python
new_transaction_ids = []
with transaction.atomic():
    ...
    new_transaction_ids.append(new_transaction.id)
    ...
for tx_id in new_transaction_ids:
    try:
        celery_evaluate_transaction.delay(tx_id)
    except Exception:
        logger.exception(...)
```

- **前提：`match_order` 的 atomic 必須是最外層**。離開 `with` 等於 commit 只在最外層成立；若日後被包在另一個 atomic 內呼叫，任務會在真正 commit 前送出（同 M5 競態），屆時應改用 `transaction.on_commit(...)`。
- **收 id 不收物件**：Celery 以 JSON 序列化參數，傳 model 物件在正式環境會序列化失敗（eager 測試不序列化，測不出來）。
- **每筆成交都要派送**：一張 taker 吃多個 maker → 多筆成交 → 每個 id 各派一次。
- **派送失敗不得外拋**：broker 連不上等錯誤以 try/except 接住並記 log；此時交易已 commit，不受影響。

- **為何 commit 後才派送 + 傳 id**：`.delay()` 只是把訊息丟 broker，與 DB commit 無關；若在 atomic 內直接 `.delay(tx.id)`，worker 可能在撮合交易 commit 前就撈到任務 → `get(id)` 抓不到（同 M5 的競態）。commit 後才派送，任務用**自己的 transaction** 跑，因此監控失敗結構上就不會 rollback 交易——旁路自動成立。
- **旁路的例外處理**：任務內呼叫 `evaluate_transaction(...)` 並 try/except 吞掉（測試 patch `monitoring.tasks.evaluate_transaction` 驗證）；即使評估拋錯，交易早已成立。
- 評估流程（巢狀）：

```
對 user in (買方, 賣方):
  對 scenario in 啟用中(enable=True) 且 monitor_type=SYSTEM 的情境:
    對 rule in scenario.rules 中 enable=True 的子規則:
      evaluator = RULE_EVALUATORS.get((scenario.code, rule.code))   # 沒有對應 evaluator 就跳過
      hit = evaluator(user, transaction, rule.params)               # 回傳命中細節 dict 或 None
      若 hit → SuspiciousCaseModel.objects.get_or_create(
                   user=user, rule=rule, ref_id=str(transaction.id),
                   defaults={scenario, ref_type=transaction.__class__.__name__, detail=hit, status=PENDING})
```

- **evaluator registry**：`{(scenario_code, rule_code): evaluator_fn}`，如 `{("S22","T1"): ..., ("S22","T2"): ...}`。子規則的 `code` 只在情境內唯一，故 registry 以 `(情境碼, 子規則碼)` 為鍵。
- **每命中一列、不聚合**：每次命中就存一列。同一筆成交同時命中 T1、T2 → 兩列（不同 `rule`）；同一人不同成交多次命中 → 多列（審核時再依人聚合顯示、批次處置，見 §4）。
- **只防重送、不做業務去重**：用 `get_or_create` 以 `(user, rule, ref_id)` 為鍵（`ref_id`＝觸發成交 id），確保 Celery at-least-once 重跑同一筆成交時不重複建列；DB 端有 §1.3 的部分唯一約束當後盾（`get_or_create` 撞約束會接住 `IntegrityError` 改回讀）。這與「同一人多次**不同**成交命中」（`ref_id` 不同、要各留一列）是兩回事。

### 3. S22 子規則 evaluator

兩條子規則各有一份 `params`（範圍一契約值，測試會據此設定）。門檻 `tier_threshold` 依 `kyc_tier`（0＝高風險→門檻低、2＝低風險→`null` 不監控）；門檻單位為參考法幣。JSON 物件的 key 必為字串，故查表要 `str(user.kyc_tier)`。

**T1（新戶突增）params：**

```json
{ "window_days": 3,
  "tier_threshold": {"0": 10000000, "1": 30000000, "2": null} }
```

`evaluate_s22_t1(user, tx, params)`，令 `now = tx.created_at`：
1. `threshold = params["tier_threshold"][str(user.kyc_tier)]`；為 `null` → 回 `None`（此等級不監控）。
2. 若 `now - user.date_joined ≤ window_days` 天（新戶），計算 U 在 `[date_joined, now]` 內累計成交額（法幣）；`≥ threshold` → 回命中細節 `{"rule":"T1","window":[...],"amount":...}`，否則 `None`。

**T2（靜止戶突增）params：**

```json
{ "dormant_months": 6, "window_hours": 24,
  "tier_threshold": {"0": 1000000, "1": 3000000, "2": null} }
```

`evaluate_s22_t2(user, tx, params)`，令 `now = tx.created_at`、`window_start = now - window_hours 小時`：
1. `threshold = ...[str(kyc_tier)]`；為 `null` → 回 `None`。
2. 取 U 在 `window_start` **之前**最近一筆成交 `prior`（`created_at < window_start` 的最新一筆）。
   - 無 `prior` → 回 `None`（沒有先前活動＝不是「靜止後回來」，屬 T1 的範疇）。
   - `now - prior.created_at < dormant_months` 個月（近期還活躍）→ 回 `None`。
3. 計算 U 在 `[window_start, now]` 內累計成交額（法幣；「x 小時內（含）」，兩端皆含）；`≥ threshold` → 回命中細節，否則 `None`。

**累計成交額（法幣）**：該用戶在窗內作為買方或賣方的所有 `TransactionModel`，每筆 `quantity × price × trading_pair.quote_currency.fiat_rate` 加總（`quote_currency` 為計價幣，其 `fiat_rate` 見 `08-1` §6.1）。`fiat_rate <= 0`（未設）該筆以 0 計、不貢獻累計。

> **來源是 `TransactionModel`（成交），不是 `ledger`。** S22 衡量的是「交易量」，天然來源就是成交列（一筆一列、直接算法幣、剛好當 `detail.transactions` 快照）。這與 B2 出金額度查 `LedgerEntryModel(reason=WITHDRAW)` 不衝突——B2 衡量的是「出金額」，出金不是成交、沒有 `TransactionModel`，故查 ledger。衡量的東西不同、來源表就不同。（用 ledger 算成交量反而不適合：一筆成交有 4 筆 SETTLE 分錄，要挑腿、去重、再反查回 transaction 才拿得到成交，繞遠且易重複計。）查詢：`TransactionModel.objects.filter(Q(buy_order__user=u) | Q(sell_order__user=u), created_at__range=(start, now))`，同一迴圈內一邊加總、一邊收集快照。

**命中細節 `detail` 要快照「湊到門檻的那些成交」**（審核人員要能查證，不能只給總額）：evaluator 算累計時本來就會走訪窗內成交，順手把它們收進 `detail`。建議結構：

```json
{
  "window": ["2026-07-28T09:00:00Z", "2026-07-30T09:00:00Z"],
  "threshold": 10000000,
  "amount": "12000000",
  "transactions": [
    {"id": 501, "quantity": "0.5", "price": "12000000", "fiat_value": "6000000", "at": "2026-07-29T10:00:00Z"},
    {"id": 507, "quantity": "0.5", "price": "12000000", "fiat_value": "6000000", "at": "2026-07-30T08:30:00Z"}
  ]
}
```

**金額字串格式**：`detail` 內的 `amount` 及 `transactions[]` 的 `quantity`、`price`、`fiat_value` 一律為一般十進位寫法——去掉小數尾零（整數不留小數點）、不得使用科學記號、有效小數位不得被捨入（例：`"12000000"`、`"0.5"`、`"12000000.5"`）。驗收見 `monitoring/tests/test_monitoring.py` 的 `S22DetailAmountFormatTest`。

`detail` 只存「命中當下會變動的執行結果」；**「命中哪條子規則」不放這裡**——那是穩定身分，已由 `case.rule` FK 記錄（讀 `case.rule.code`），不重複存。但 `threshold` 要快照：`rule.params` 之後可能調整，凍結當時套用的門檻，事後才對得上「當初為何命中」。`transactions` 是命中證據——即使日後重算，審核人員仍看得到當時是哪幾筆、各多少、何時成交湊出來的；`ref_id` 只是最後壓過門檻的那一筆（線索），完整清單在 `detail.transactions`。（若擔心筆數過多、`detail` 太大，可只存 `id` 清單、審核時再依 id 撈明細；範圍一先存精簡快照即可。）

> 「月」的實作可用 `dateutil.relativedelta` 或以 30 天近似；測試取遠離邊界的時間點（靜止 240 天、非靜止 90 天）以免耦合到此細節。

### 4. 合規審核端點

`monitoring/urls.py` 掛 `/api/monitoring/case/`（建議 `GenericViewSet`）：

審核**以人為單位**：每命中一列，清單依 `user` 聚合顯示，處置對「那個人當下所有未結命中」批次進行。

| 端點 | 方法 | 說明 | 權限 |
|---|---|---|---|
| `/api/monitoring/case/` | GET | drill-down 逐案清單，支援 `?user=`、`?status=`、`?rule=` 過濾；每列含 `detail`（命中證據，供展開看那幾筆成交）| 合規 |
| `/api/monitoring/case/{id}/` | GET | 單筆命中細節（展開用）| 合規 |
| `/api/monitoring/case/clear/` | POST | **批次**結案‧判定不需通報，body `{user_id, note, rule_id?}` | 合規 |
| `/api/monitoring/case/report/` | POST | **批次**結案‧判定需通報，body `{user_id, note, rule_id?}` | 合規 |

- **案件只能由系統建立、只能經 `clear`／`report` 結案**：不開放 create／update／partial_update／destroy，對 `/api/monitoring/case/`（POST）與 `/api/monitoring/case/{id}/`（PUT／PATCH／DELETE）一律回 405。

- `clear`／`report` 是**集合層動作**（`@action(detail=False)`）：把 `user_id` 這個人（若給 `rule_id` 就再限該子規則）**所有 `status=PENDING` 的列**一次更新為 `CLOSED`、`reviewer=request.user`、`review_note`、`reviewed_at`；差別只在 `reported`（`clear`→`False`、`report`→`True`）。已 `CLOSED` 的列不動、別的 user 的列不動。
- `clear`／`report` 回應：有更新 → 200，body 含 `updated`（本次結案筆數）；符合條件的 `PENDING` 列為 0 筆 → 404。
- **為何批次**：走法一每命中各存一列、審核以人聚合，處置就落到「那個人此刻所有未結命中」這一群。結掉後若又有新命中→新的 `PENDING` 列→下一輪再審（等於新活動、新一輪），不會回頭改已結的列。
- `GET /api/monitoring/case/summary/`（合規）：審核清單「以人聚合顯示」的伺服器端視圖，**依 `user` 聚合 `status=PENDING` 案件**，一列一人：

  ```json
  [{"user_id": 7, "pending_count": 3, "rule_codes": ["S22 T1", "S22 T2"], "latest_at": "..."}]
  ```

  `pending_count`＝該人未結案件數、`rule_codes`＝命中過的「情境碼 子規則碼」（去重，如 `S22 T1`；因子規則碼只在情境內唯一，單寫 `T1` 會跨情境混淆）、`latest_at`＝最新一筆建立時間。只計 `PENDING`（已結案不進佇列）。實作可用 `values('user_id').annotate(pending_count=Count('id'), latest_at=Max('created_at'))`，`rule_codes` 用 PostgreSQL 的 `ArrayAgg(Concat('rule__scenario__code', Value(' '), 'rule__code'), distinct=True)`（非 PG 則改在 Python 收集）。
- **權限**：沿用合規角色。範圍一可先復用 KYC 審核的自訂權限 `member.review_kyc`（合規群組持有，見 `09-1`）；或另立自訂權限 `review_case`。契約以測試為準（`test_monitoring.py` 用合規群組驗）。
- **合規操作流**：`summary`（總覽，哪些人有待審）→ `?user=X&status=PENDING`（drill-down，看該人逐筆命中與 `detail` 證據）→ `clear`／`report`（批次處置）。三個端點缺一不可。

### 5. 依賴與 app 建置

1. `monitoring/constants.py`：`MonitorType`(SYSTEM/MANUAL)、`CaseStatus`(PENDING/CLOSED)。是否通報用案件的 `reported` 布林欄，不進 `CaseStatus`。
2. `monitoring/models.py` 寫三個 model（情境／子規則／案件）；`INSTALLED_APPS` 加 `"monitoring"`；`makemigrations monitoring && migrate`。
3. `monitoring/services.py`：純函式 `evaluate_transaction()` + `RULE_EVALUATORS` registry + `evaluate_s22_t1` / `evaluate_s22_t2`。
4. `monitoring/tasks.py`：`@shared_task celery_evaluate_transaction(transaction_id)` 薄殼（重抓 tx → 呼叫 `services.evaluate_transaction`、try/except 吞例外）。
5. `monitoring/views.py` + `urls.py`：合規審核端點。
6. 在 `transaction/services.py match_order` 的 atomic 內收集新成交 id，離開 atomic 後逐筆 `celery_evaluate_transaction.delay(tx_id)`，派送失敗 try/except 記 log（旁路、commit 後派任務、不擋交易，見 §2）。
7. `00_overall_spec.md` 模組表 + 依賴圖加入 `monitoring`（已同步）。

### 6. 技術約束 / 注意事項

- **監控是旁路，絕不擋交易**：`celery_evaluate_transaction` 在成交 commit 後才派送、以自己的 transaction 跑；任務內 try/except 吞例外；測試 patch `monitoring.tasks.evaluate_transaction`（任務模組內實際被呼叫的名稱）驗證。
- **`.delay()` 要在 commit 後、傳 id**：直接在 atomic 內 `.delay()` 會早於 commit → worker `get(id)` 抓不到（同 M5 競態）。本專案做法為離開最外層 atomic 後再派送（見 §2）。
- **測試的派送時機**：派送在最外層 atomic 之外直接執行，搭配 `CELERY_TASK_ALWAYS_EAGER=True` 讓任務在測試中同步跑。（測試仍以 `captureOnCommitCallbacks(execute=True)` 包住下單段，日後若改用 `on_commit` 派送也同樣成立。）
- **法幣估值**：同出金額度——`quote_currency.fiat_rate <= 0`（未設）該筆以 0 計；測試以有設 `fiat_rate` 的幣為主。
- **不寫入聚合、只防重送**：每命中一列，審核端依人聚合＋批次處置（§4）；`get_or_create((user,rule,ref_id))`＋部分唯一約束擋 Celery 重送（§1.3／§2）。
- **參數／門檻不對外公開**：情境／子規則表與案件僅合規／管理可讀。

### 7. 其他情境（範圍一預留，說明各需什麼）

> 這些情境同樣以「情境（S）＋子規則（T）」結構落地：多數屬範圍二或需外部能力，故本輪僅 S22 有實作的子規則。人工型情境（如 S2A）為 `monitor_type=MANUAL`、其下沒有自動子規則。

| 代碼 | 情境 | 範圍一 | 所需能力 |
|---|---|---|---|
| S11 | 偽變造證件 | 否 | 證件影像辨識（Sumsub）、內政部串接 |
| S12 / S23 / S28 / S29 | IP 與國籍/註冊地不符、同 IP 多帳號、IP/來源涉高風險國家 | 否 | IP 地理位置、風險國家名單 |
| S13 | 多帳號同一實質受益人 | 否 | 法人／實質受益人資料 |
| S14 | 多客戶留同一地址 | 部分 | 地址欄位比對（可做，但需地址監控與個案判斷）|
| S15 | 頻繁變更客戶資料 / 拒絕提供文件 | 部分 | 客戶資料變更歷史 |
| S16 / S2B | 被他所拒絕 / 多私鑰錢包移轉 | 否 | 同業 VASP 名單 / 鏈上分析（範圍二）|
| S21 | 短期密集大量買賣（累計達門檻）| **是** | 內部成交資料（下一步可比照 S22 加子規則）|
| S22 | 新戶／靜止戶突增 | **是（本輪，T1／T2）** | 內部成交資料 |
| S24 | 分拆小額規避門檻 | 不適用 | 本所全員實名，無臨時交易門檻可規避 |
| S25 / S26 | 買入後迅速轉出/賣出、小額多筆彙整轉出 | 否 | 鏈上轉出（範圍二）|
| S27 | 負面新聞 | 否 | 姓名檢核系統 + 其他情境併立 |
| S2A | 人工認定任何可疑 | **是** | 合規人工建案（框架支援，`monitor_type=MANUAL`、無子規則）|
| S31 / S32 | 資恐 / 資助武擴制裁名單 | 否 | 姓名檢核 + 制裁名單，命中須凍結資產並通報 |
