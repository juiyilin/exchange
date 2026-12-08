"""
monitoring app 契約測試 — 交易監控 / 可疑交易（範圍一：框架 + S22）。

規格：docs/10-1_transaction_monitoring_spec.md

資料結構：情境（S）與子規則（T）分兩張表；案件 FK 到命中的子規則。
本測試定義三層契約，實作以它為準：
  1. 三個 model：SuspiciousScenarioModel（情境）、SuspiciousRuleModel（子規則）、SuspiciousCaseModel（案件）。
  2. 成交時的評估 service：monitoring.services.evaluate_transaction(transaction)。
  3. 合規審核端點 /api/monitoring/case/。

=== evaluate_transaction 的時間契約（實作務必照這個，測試才成立）===
  now := transaction.created_at（「成交時間」就是這筆成交列的建立時間）。
  對成交的「買方」與「賣方」各評估一次。
  只評估「情境 enable=True 且 monitor_type=SYSTEM」→「子規則 enable=True」；
  依 (scenario.code, rule.code) 找對應 evaluator。

=== S22 子規則 evaluator（params 見 T1_PARAMS / T2_PARAMS）===
  threshold = rule.params["tier_threshold"][str(user.kyc_tier)]；為 None → 跳過該用戶。
  法幣估值：用戶在窗內作為買方或賣方的每筆成交，quantity × price × quote_currency.fiat_rate 加總。
  T1 新戶突增：now - user.date_joined ≤ window_days 天，且 [date_joined, now] 內累計 ≥ threshold。
  T2 靜止戶突增：用戶在 window_start(=now - window_hours) 之前曾有活動、且最近一筆已距今 ≥ dormant_months，
                且 [window_start, now] 內累計 ≥ threshold（x 小時內「含」）。
  命中 → 每次建一列 SuspiciousCaseModel（scenario + rule），不聚合（走法一）。
  只防重送：get_or_create 以 (user, rule, ref_id) 為鍵，讓 Celery 重跑同一筆成交不重複建列；
  不同成交多次命中 → 多列，審核時再依人聚合＋批次處置（見端點測試）。

為避免耦合到「月」的實作細節，時間點都刻意遠離門檻邊界（靜止 240 天、非靜止 90 天；新戶 1 天、老戶 800 天）。

=== 旁路契約 ===
  監控是旁路：evaluate_transaction 例外絕不可讓成交/結算 rollback。
  celery_evaluate_transaction 任務內呼叫 evaluate_transaction 並 try/except 吞例外；
  測試 patch monitoring.tasks.evaluate_transaction（任務模組內實際被呼叫的名稱）驗證掛掉時交易照常。
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, User
from django.db import IntegrityError, transaction as db_transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from currency.models import CurrencyModel, TradingPairModel
from member.constants import KycStatus, KycTierLevel, Role
from member.models import UserProfileModel, WalletModel
from transaction.constants import OrderType
from transaction.models import OrderModel, TransactionModel

from monitoring.constants import CaseStatus, MonitorType
from monitoring.models import (
    SuspiciousCaseModel,
    SuspiciousRuleModel,
    SuspiciousScenarioModel,
)
from monitoring.services import evaluate_transaction


def D(x):
    return Decimal(str(x))


# S22 子規則的範圍一契約參數（門檻依 kyc_tier 分級；tier2=None 不監控）
T1_PARAMS = {"window_days": 3, "tier_threshold": {"0": 10000000, "1": 30000000, "2": None}}
T2_PARAMS = {"dormant_months": 6, "window_hours": 24, "tier_threshold": {"0": 1000000, "1": 3000000, "2": None}}

ORDER_URL = "/api/transaction/order/"
CASE_URL = "/api/monitoring/case/"


def make_s22(enable=True, t1_enable=True, t2_enable=True):
    """建 S22 情境 + T1/T2 兩條子規則，回 (scenario, t1, t2)。"""
    scenario = SuspiciousScenarioModel.objects.create(
        code="S22", description="新戶/靜止戶突增", monitor_type=MonitorType.SYSTEM, enable=enable
    )
    t1 = SuspiciousRuleModel.objects.create(
        scenario=scenario, code="T1", description="新戶突增", enable=t1_enable, params=T1_PARAMS
    )
    t2 = SuspiciousRuleModel.objects.create(
        scenario=scenario, code="T2", description="靜止戶突增", enable=t2_enable, params=T2_PARAMS
    )
    return scenario, t1, t2


# ======================================================================
# 一、Model 契約
# ======================================================================
class ScenarioModelTest(TestCase):
    def test_code_unique(self):
        SuspiciousScenarioModel.objects.create(code="S22", description="a", monitor_type=MonitorType.SYSTEM)
        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                SuspiciousScenarioModel.objects.create(code="S22", description="b", monitor_type=MonitorType.SYSTEM)

    def test_scenario_default_disabled(self):
        s = SuspiciousScenarioModel.objects.create(code="S22", description="a", monitor_type=MonitorType.SYSTEM)
        s.refresh_from_db()
        self.assertFalse(s.enable)


class RuleModelTest(TestCase):
    def setUp(self):
        self.scenario = SuspiciousScenarioModel.objects.create(
            code="S22", description="a", monitor_type=MonitorType.SYSTEM
        )

    def test_rule_code_unique_within_scenario(self):
        """(scenario, code) 唯一：同情境不可有兩條 T1。"""
        SuspiciousRuleModel.objects.create(scenario=self.scenario, code="T1", description="x")
        with self.assertRaises(IntegrityError):
            with db_transaction.atomic():
                SuspiciousRuleModel.objects.create(scenario=self.scenario, code="T1", description="y")

    def test_same_rule_code_allowed_across_scenarios(self):
        """不同情境可各有自己的 T1（code 只在情境內唯一）。"""
        other = SuspiciousScenarioModel.objects.create(code="S21", description="b", monitor_type=MonitorType.SYSTEM)
        SuspiciousRuleModel.objects.create(scenario=self.scenario, code="T1", description="x")
        SuspiciousRuleModel.objects.create(scenario=other, code="T1", description="y")  # 不應報錯
        self.assertEqual(SuspiciousRuleModel.objects.filter(code="T1").count(), 2)

    def test_rule_defaults_and_params_roundtrip(self):
        r = SuspiciousRuleModel.objects.create(scenario=self.scenario, code="T1", description="x", params=T1_PARAMS)
        r.refresh_from_db()
        self.assertFalse(r.enable)  # 子規則預設停用
        self.assertEqual(r.params["tier_threshold"]["0"], 10000000)
        self.assertIsNone(r.params["tier_threshold"]["2"])

    def test_related_name_rules(self):
        SuspiciousRuleModel.objects.create(scenario=self.scenario, code="T1", description="x")
        SuspiciousRuleModel.objects.create(scenario=self.scenario, code="T2", description="y")
        self.assertEqual(self.scenario.rules.count(), 2)


class CaseModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="u")
        self.scenario, self.t1, self.t2 = make_s22()

    def test_default_status_pending(self):
        c = SuspiciousCaseModel.objects.create(user=self.user, scenario=self.scenario, rule=self.t1)
        c.refresh_from_db()
        self.assertEqual(c.status, CaseStatus.PENDING)
        self.assertIsNone(c.reported)  # 未決（不是 False；False 專指「不需通報」的決定）
        self.assertIsNone(c.reviewed_at)

    def test_case_number_autogenerated_and_unique(self):
        """每筆案件自動產生唯一 case_number（比照 order_number/transaction_number）。"""
        c1 = SuspiciousCaseModel.objects.create(user=self.user, scenario=self.scenario, rule=self.t1)
        c2 = SuspiciousCaseModel.objects.create(user=self.user, scenario=self.scenario, rule=self.t2)
        self.assertTrue(c1.case_number)
        self.assertNotEqual(c1.case_number, c2.case_number)

    def test_rule_nullable_for_manual(self):
        """人工案件可不帶子規則（rule=null）。"""
        c = SuspiciousCaseModel.objects.create(user=self.user, scenario=self.scenario, rule=None)
        c.refresh_from_db()
        self.assertIsNone(c.rule)

    def test_status_updatable(self):
        c = SuspiciousCaseModel.objects.create(user=self.user, scenario=self.scenario, rule=self.t1)
        c.status = CaseStatus.CLOSED
        c.save()
        c.refresh_from_db()
        self.assertEqual(c.status, CaseStatus.CLOSED)


# ======================================================================
# 二、S22 evaluator 契約（直接呼叫 evaluate_transaction）
# ======================================================================
class S22EvaluatorBase(TestCase):
    def setUp(self):
        self.base = timezone.now()
        self.usdt = CurrencyModel.objects.create(code="USDT", name="Tether", fiat_rate=D(1))
        self.btc = CurrencyModel.objects.create(code="BTC", name="Bitcoin", fiat_rate=D(0))
        self.pair = TradingPairModel.objects.create(base_currency=self.btc, quote_currency=self.usdt)
        self.scenario, self.t1, self.t2 = make_s22()
        # 良性對手方：老帳號 + tier2（門檻 None）→ 永不命中，隔離「只觀察 subject」
        self.counter = self._user("counter", KycTierLevel.LOW, joined=self.base - timedelta(days=800))

    def _user(self, username, tier, joined=None, kyc=KycStatus.APPROVED):
        u = User.objects.create(username=username)
        UserProfileModel.objects.create(user=u, kyc_tier=tier, latest_kyc_status=kyc)
        if joined is not None:
            User.objects.filter(pk=u.pk).update(date_joined=joined)
            u.refresh_from_db()
        return u

    def _tx(self, subject, qty, price, when, pair=None, subject_is_buyer=True):
        pair = pair or self.pair
        buyer, seller = (subject, self.counter) if subject_is_buyer else (self.counter, subject)
        buy = OrderModel.objects.create(
            user=buyer, trading_pair=pair, quantity=D(qty), price=D(price), order_type=OrderType.BUY
        )
        sell = OrderModel.objects.create(
            user=seller, trading_pair=pair, quantity=D(qty), price=D(price), order_type=OrderType.SELL
        )
        tx = TransactionModel.objects.create(
            buy_order=buy, sell_order=sell, quantity=D(qty), price=D(price)
        )
        TransactionModel.objects.filter(pk=tx.pk).update(created_at=when)  # 繞過 auto_now_add 塞歷史時間
        tx.refresh_from_db()
        return tx

    def _cases(self, user, rule=None):
        qs = SuspiciousCaseModel.objects.filter(user=user)
        return qs.filter(rule=rule) if rule is not None else qs


class S22T1NewAccountTest(S22EvaluatorBase):
    def test_new_account_burst_hits_T1_only(self):
        """新戶(1 天) tier0，單筆 12,000,000 ≥ T1 門檻 10,000,000 → 只命中 T1（無先前活動故不觸 T2）。"""
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        tx = self._tx(u, 1, 12000000, self.base)
        evaluate_transaction(tx)
        self.assertEqual(self._cases(u, rule=self.t1).count(), 1)
        self.assertEqual(self._cases(u, rule=self.t2).count(), 0)
        case = self._cases(u, rule=self.t1).get()
        self.assertEqual(case.status, CaseStatus.PENDING)
        self.assertEqual(case.scenario, self.scenario)
        # 軟參照指回觸發交易：ref_type=來源 model 類別名(__class__.__name__)、ref_id=來源 id
        self.assertEqual(case.ref_type, tx.__class__.__name__)
        self.assertEqual(case.ref_id, str(tx.id))
        # detail 要快照湊到門檻的那些成交（供審核查證），含這筆觸發交易
        snapshot_ids = [str(t["id"]) for t in case.detail["transactions"]]
        self.assertIn(str(tx.id), snapshot_ids)

    def test_new_account_below_T1_threshold_no_case(self):
        """9,000,000 < T1 門檻 10,000,000 → 不命中。"""
        u = self._user("newbie2", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, 1, 9000000, self.base))
        self.assertEqual(self._cases(u).count(), 0)

    def test_counterparty_tier2_never_flagged(self):
        u = self._user("newbie3", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, 1, 12000000, self.base))
        self.assertEqual(self._cases(self.counter).count(), 0)

    def test_disabled_T1_rule_not_evaluated(self):
        """只停用 T1 子規則（情境仍啟用）→ 符合 T1 條件也不建案。"""
        self.t1.enable = False
        self.t1.save()
        u = self._user("newbie4", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, 1, 12000000, self.base))
        self.assertEqual(self._cases(u).count(), 0)


class S22TierThresholdTest(S22EvaluatorBase):
    def test_tier_changes_T1_threshold(self):
        """同樣 20,000,000：tier0(門檻10M)命中、tier1(門檻30M)不命中——門檻依等級分級。"""
        high = self._user("high", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        med = self._user("med", KycTierLevel.MEDIUM, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(high, 1, 20000000, self.base))
        evaluate_transaction(self._tx(med, 1, 20000000, self.base))
        self.assertEqual(self._cases(high, rule=self.t1).count(), 1)
        self.assertEqual(self._cases(med).count(), 0)

    def test_tier2_null_threshold_never_hits(self):
        low = self._user("low", KycTierLevel.LOW, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(low, 1, 99000000, self.base))
        self.assertEqual(self._cases(low).count(), 0)


class S22ScenarioToggleTest(S22EvaluatorBase):
    def test_disabled_scenario_not_evaluated(self):
        """整個情境停用 → 底下子規則都不評估。"""
        self.scenario.enable = False
        self.scenario.save()
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, 1, 12000000, self.base))
        self.assertEqual(self._cases(u).count(), 0)


class S22ValuationTest(S22EvaluatorBase):
    def test_fiat_rate_applied_in_valuation(self):
        """計價幣 fiat_rate=2：名目 6,000,000 但法幣估值 12,000,000 ≥ T1 門檻 → 命中。"""
        ref_coin = CurrencyModel.objects.create(code="XREF", name="RefCoin", fiat_rate=D(2))
        pair2 = TradingPairModel.objects.create(base_currency=self.btc, quote_currency=ref_coin)
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, 1, 6000000, self.base, pair=pair2))
        self.assertEqual(self._cases(u, rule=self.t1).count(), 1)


class S22DetailAmountFormatTest(S22EvaluatorBase):
    """
    detail 內金額字串的格式契約（規格 10-1 §3 detail 範例）。

    金額欄位精度為 Decimal(36,18)，相乘後小數位數會累加（quantity 18 + price 18 + fiat_rate 2 = 38 位），
    直接 str() 會帶一長串尾零。detail 存的是給審核人員看的快照，金額字串須為「一般十進位寫法」：
      - 去掉小數尾零（整數不留小數點）；
      - 不得出現科學記號（如 "1.2E+7"）；
      - 有效小數位不得被四捨五入掉。
    """

    def test_T1_detail_amounts_have_no_trailing_zeros(self):
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        tx = self._tx(u, "0.5", 24000000, self.base)  # 0.5 × 24,000,000 × 1 = 12,000,000
        evaluate_transaction(tx)
        detail = self._cases(u, rule=self.t1).get().detail
        self.assertEqual(detail["amount"], "12000000")
        snap = next(t for t in detail["transactions"] if str(t["id"]) == str(tx.id))
        self.assertEqual(snap["quantity"], "0.5")
        self.assertEqual(snap["price"], "24000000")
        self.assertEqual(snap["fiat_value"], "12000000")

    def test_T1_detail_amount_keeps_significant_decimals(self):
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, "0.5", 24000001, self.base))  # = 12,000,000.5
        detail = self._cases(u, rule=self.t1).get().detail
        self.assertEqual(detail["amount"], "12000000.5")

    def test_T2_detail_amount_has_no_trailing_zeros(self):
        u = self._user("dormant", KycTierLevel.HIGH, joined=self.base - timedelta(days=800))
        self._tx(u, 1, 100, self.base - timedelta(days=240))
        trigger = self._tx(u, "1.5", 800000, self.base - timedelta(hours=2))  # 1.5 × 800,000 = 1,200,000
        evaluate_transaction(trigger)
        detail = self._cases(u, rule=self.t2).get().detail
        self.assertEqual(detail["amount"], "1200000")
        snap = next(t for t in detail["transactions"] if str(t["id"]) == str(trigger.id))
        self.assertEqual(snap["quantity"], "1.5")
        self.assertEqual(snap["price"], "800000")
        self.assertEqual(snap["fiat_value"], "1200000")


class S22MultiplicityAndRetryTest(S22EvaluatorBase):
    def test_distinct_transactions_create_separate_cases(self):
        """不同成交各自命中同一子規則 → 各建一列（走法一：不聚合）。"""
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        evaluate_transaction(self._tx(u, 1, 12000000, self.base))
        evaluate_transaction(self._tx(u, 1, 15000000, self.base))  # 另一筆成交，ref_id 不同
        self.assertEqual(self._cases(u, rule=self.t1).count(), 2)

    def test_same_transaction_evaluated_twice_not_duplicated(self):
        """同一筆成交的評估被重跑（Celery at-least-once）→ 不重複建列（防重送）。"""
        u = self._user("newbie", KycTierLevel.HIGH, joined=self.base - timedelta(days=1))
        tx = self._tx(u, 1, 12000000, self.base)
        evaluate_transaction(tx)
        evaluate_transaction(tx)  # 同一筆重送
        self.assertEqual(self._cases(u, rule=self.t1).count(), 1)


class S22T2DormantTest(S22EvaluatorBase):
    def test_dormant_account_burst_hits_T2_only(self):
        """老帳號(不觸 T1)，240 天前活動後靜止，最近 24h 內突增 1,200,000 ≥ T2 門檻 → 只命中 T2。"""
        u = self._user("dormant", KycTierLevel.HIGH, joined=self.base - timedelta(days=800))
        self._tx(u, 1, 100, self.base - timedelta(days=240))  # 舊活動（證明曾活動後靜止）
        trigger = self._tx(u, 1, 1200000, self.base - timedelta(hours=2))  # 24h 內突增
        evaluate_transaction(trigger)
        self.assertEqual(self._cases(u, rule=self.t2).count(), 1)
        self.assertEqual(self._cases(u, rule=self.t1).count(), 0)

    def test_recently_active_not_dormant_no_case(self):
        """90 天前才活動（未達 6 個月靜止）→ 非靜止戶 → 不命中 T2；老帳號 → 不命中 T1。"""
        u = self._user("active", KycTierLevel.HIGH, joined=self.base - timedelta(days=800))
        self._tx(u, 1, 100, self.base - timedelta(days=90))
        trigger = self._tx(u, 1, 1200000, self.base - timedelta(hours=2))
        evaluate_transaction(trigger)
        self.assertEqual(self._cases(u).count(), 0)

    def test_dormant_below_T2_threshold_no_case(self):
        """靜止戶但突增額 900,000 < T2 門檻 1,000,000 → 不命中。"""
        u = self._user("dormant2", KycTierLevel.HIGH, joined=self.base - timedelta(days=800))
        self._tx(u, 1, 100, self.base - timedelta(days=240))
        trigger = self._tx(u, 1, 900000, self.base - timedelta(hours=2))
        evaluate_transaction(trigger)
        self.assertEqual(self._cases(u).count(), 0)

    def test_T2_window_anchored_on_transaction_time(self):
        """評估延遲（成交在 30 小時前、評估現在才跑）仍以成交時間為錨點：
        [成交時間 - 24h, 成交時間] 內 1,200,000 ≥ 門檻 → 命中 T2。若以 timezone.now() 為錨點會漏判。"""
        u = self._user("dormant_late", KycTierLevel.HIGH, joined=self.base - timedelta(days=800))
        self._tx(u, 1, 100, self.base - timedelta(days=240))
        trigger = self._tx(u, 1, 1200000, self.base - timedelta(hours=30))
        evaluate_transaction(trigger)
        self.assertEqual(self._cases(u, rule=self.t2).count(), 1)

    def test_T2_window_excludes_later_transactions(self):
        """時間窗有上限＝成交時間：觸發成交 900,000（未達門檻）之後的 500,000 不可算進來
        （若算進來會變 1,400,000 而誤判命中）。"""
        u = self._user("dormant_upper", KycTierLevel.HIGH, joined=self.base - timedelta(days=800))
        self._tx(u, 1, 100, self.base - timedelta(days=240))
        trigger = self._tx(u, 1, 900000, self.base - timedelta(hours=30))
        self._tx(u, 1, 500000, self.base - timedelta(hours=2))  # 觸發成交之後才發生
        evaluate_transaction(trigger)
        self.assertEqual(self._cases(u, rule=self.t2).count(), 0)


# ======================================================================
# 三、合規審核端點契約
# ======================================================================
class CaseReviewEndpointTest(APITestCase):
    """審核以人為單位、批次處置（走法一）：clear/report 是集合層動作，
    把某 user（可再限 rule）所有 PENDING 命中一次結案。"""

    def setUp(self):
        self.scenario, self.t1, self.t2 = make_s22()
        # subject：3 筆未結命中（T1×2、T2×1，ref_id 各異）
        self.subject = User.objects.create(username="subject")
        self.c1 = SuspiciousCaseModel.objects.create(user=self.subject, scenario=self.scenario, rule=self.t1, ref_id="tx1")
        self.c2 = SuspiciousCaseModel.objects.create(user=self.subject, scenario=self.scenario, rule=self.t1, ref_id="tx2")
        self.c3 = SuspiciousCaseModel.objects.create(user=self.subject, scenario=self.scenario, rule=self.t2, ref_id="tx3")
        # 另一個人的未結命中，批次處置時不該被動到
        self.other = User.objects.create(username="other")
        self.c_other = SuspiciousCaseModel.objects.create(user=self.other, scenario=self.scenario, rule=self.t1, ref_id="tx9")
        # 合規 / 一般交易者
        self.officer = User.objects.create(username="officer")
        self.officer.groups.add(Group.objects.get(name=Role.COMPLIANCE))
        self.trader = User.objects.create(username="trader")

    def _post(self, action, as_user, target, note="x", rule_id=None):
        self.client.force_authenticate(user=as_user)
        body = {"user_id": target.id, "note": note}
        if rule_id is not None:
            body["rule_id"] = rule_id
        return self.client.post(f"{CASE_URL}{action}/", body, format="json")

    # ---- 列表權限 ----
    def test_list_requires_auth(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(CASE_URL).status_code, 401)

    def test_trader_forbidden_to_list(self):
        self.client.force_authenticate(user=self.trader)
        self.assertEqual(self.client.get(CASE_URL).status_code, 403)

    def test_compliance_can_list(self):
        self.client.force_authenticate(user=self.officer)
        self.assertEqual(self.client.get(CASE_URL).status_code, 200)

    # ---- 批次結案 ----
    def test_bulk_clear_closes_all_user_pending(self):
        """對 subject 批次結案‧不需通報：他 3 筆全 CLOSED/reported=False，別人不動。"""
        resp = self._post("clear", self.officer, self.subject, note="批次誤報")
        self.assertEqual(resp.status_code, 200, resp.content)
        for c in (self.c1, self.c2, self.c3):
            c.refresh_from_db()
            self.assertEqual(c.status, CaseStatus.CLOSED)
            self.assertIs(c.reported, False)
            self.assertEqual(c.reviewer, self.officer)
            self.assertEqual(c.review_note, "批次誤報")
            self.assertIsNotNone(c.reviewed_at)
        self.c_other.refresh_from_db()
        self.assertEqual(self.c_other.status, CaseStatus.PENDING)  # 別人不被波及

    def test_bulk_report_sets_reported_true(self):
        resp = self._post("report", self.officer, self.subject, note="疑似")
        self.assertEqual(resp.status_code, 200, resp.content)
        for c in (self.c1, self.c2, self.c3):
            c.refresh_from_db()
            self.assertEqual(c.status, CaseStatus.CLOSED)
            self.assertIs(c.reported, True)

    def test_clear_can_scope_by_rule(self):
        """帶 rule_id 只結該子規則：T1 兩筆結案、T2 仍待審。"""
        resp = self._post("clear", self.officer, self.subject, note="只結T1", rule_id=self.t1.id)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.c1.refresh_from_db(); self.c2.refresh_from_db(); self.c3.refresh_from_db()
        self.assertEqual(self.c1.status, CaseStatus.CLOSED)
        self.assertEqual(self.c2.status, CaseStatus.CLOSED)
        self.assertEqual(self.c3.status, CaseStatus.PENDING)  # T2 不動

    def test_already_closed_not_retouched(self):
        """已結的列不被批次覆寫（只動 PENDING）。"""
        self.c1.status = CaseStatus.CLOSED
        self.c1.reported = True
        self.c1.save()
        self._post("clear", self.officer, self.subject, note="批次誤報")
        self.c1.refresh_from_db()
        self.assertIs(self.c1.reported, True)  # 維持原本已通報，未被 clear 改成 False

    def test_clear_returns_updated_count(self):
        resp = self._post("clear", self.officer, self.subject)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["updated"], 3)

    def test_clear_nothing_pending_returns_404(self):
        """對沒有待審案件的人批次結案 → 404，且不影響任何列。"""
        resp = self._post("clear", self.officer, self.trader)
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(SuspiciousCaseModel.objects.filter(status=CaseStatus.PENDING).count(), 4)

    def test_report_scoped_rule_all_closed_returns_404(self):
        """限定子規則但該規則已無待審（例如連點兩次）→ 404。"""
        self.assertEqual(self._post("report", self.officer, self.subject, rule_id=self.t2.id).status_code, 200)
        self.assertEqual(self._post("report", self.officer, self.subject, rule_id=self.t2.id).status_code, 404)

    def test_case_endpoint_is_read_only(self):
        """案件只能由系統建立、只能經 clear/report 結案：create/update/delete 一律 405。"""
        self.client.force_authenticate(user=self.officer)
        detail = f"{CASE_URL}{self.c1.id}/"
        self.assertEqual(self.client.post(CASE_URL, {"user": self.subject.id}, format="json").status_code, 405)
        self.assertEqual(self.client.put(detail, {"status": CaseStatus.CLOSED}, format="json").status_code, 405)
        self.assertEqual(self.client.patch(detail, {"status": CaseStatus.CLOSED}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(detail).status_code, 405)
        self.c1.refresh_from_db()
        self.assertEqual(self.c1.status, CaseStatus.PENDING)

    def test_trader_cannot_bulk_clear(self):
        resp = self._post("clear", self.trader, self.subject)
        self.assertEqual(resp.status_code, 403)
        self.c1.refresh_from_db()
        self.assertEqual(self.c1.status, CaseStatus.PENDING)

    # ---- 以人聚合的清單視圖 ----
    def test_summary_requires_compliance(self):
        """summary 權限同 list：未登入 401、非合規 403。"""
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(f"{CASE_URL}summary/").status_code, 401)
        self.client.force_authenticate(user=self.trader)
        self.assertEqual(self.client.get(f"{CASE_URL}summary/").status_code, 403)

    def test_summary_aggregates_pending_by_user(self):
        """依 user 聚合 PENDING：subject 3 筆(T1x2+T2x1)、other 1 筆；rule_codes 去重。"""
        self.client.force_authenticate(user=self.officer)
        resp = self.client.get(f"{CASE_URL}summary/")
        self.assertEqual(resp.status_code, 200)
        by_user = {row["user_id"]: row for row in resp.json()}
        self.assertEqual(by_user[self.subject.id]["pending_count"], 3)
        self.assertCountEqual(by_user[self.subject.id]["rule_codes"], ["S22 T1", "S22 T2"])
        self.assertEqual(by_user[self.other.id]["pending_count"], 1)

    def test_summary_excludes_closed(self):
        """已結案不計入佇列：結掉 subject 的 T2 那筆後，剩 2 筆、rule_codes 只剩 T1。"""
        self.c3.status = CaseStatus.CLOSED
        self.c3.save()
        self.client.force_authenticate(user=self.officer)
        by_user = {row["user_id"]: row for row in self.client.get(f"{CASE_URL}summary/").json()}
        self.assertEqual(by_user[self.subject.id]["pending_count"], 2)
        self.assertCountEqual(by_user[self.subject.id]["rule_codes"], ["S22 T1"])

    # ---- drill-down：點進某人看逐案 ----
    @staticmethod
    def _rows(resp):
        data = resp.json()
        return data["results"] if isinstance(data, dict) and "results" in data else data

    def test_list_drilldown_filters_by_user_and_exposes_detail(self):
        """?user= 只回該人的案件，且每列含 detail（供審核展開看命中的成交）。"""
        self.client.force_authenticate(user=self.officer)
        resp = self.client.get(f"{CASE_URL}?user={self.subject.id}")
        self.assertEqual(resp.status_code, 200)
        rows = self._rows(resp)
        self.assertEqual(len(rows), 3)          # subject 3 筆；沒帶過濾會是 4 筆（含 other）
        self.assertIn("detail", rows[0])        # 每列帶命中證據

    def test_list_drilldown_filters_by_status(self):
        """?status=PENDING 只回未結：結掉 subject 的 T2 後，drill-down 剩 2 筆。"""
        self.c3.status = CaseStatus.CLOSED
        self.c3.save()
        self.client.force_authenticate(user=self.officer)
        resp = self.client.get(f"{CASE_URL}?user={self.subject.id}&status=PENDING")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(self._rows(resp)), 2)


# ======================================================================
# 四、端到端：撮合成交觸發監控（S22 一條到底）＋ 旁路不擋交易
# ======================================================================
@override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True)
class MatchOrderTriggersMonitoringTest(APITestCase):
    def setUp(self):
        self.base = timezone.now()
        # 賣方：老帳號 + tier2（門檻 None）→ 不被標記
        self.seller = User.objects.create(username="seller")
        UserProfileModel.objects.create(
            user=self.seller, latest_kyc_status=KycStatus.APPROVED, kyc_tier=KycTierLevel.LOW
        )
        User.objects.filter(pk=self.seller.pk).update(date_joined=self.base - timedelta(days=800))
        # 買方：新戶 + tier0（T1 門檻 10M）→ 大額成交應被標記為 T1
        self.buyer = User.objects.create(username="buyer")
        UserProfileModel.objects.create(
            user=self.buyer, latest_kyc_status=KycStatus.APPROVED, kyc_tier=KycTierLevel.HIGH
        )
        self.usdt = CurrencyModel.objects.create(code="USDT", name="Tether", fiat_rate=D(1))
        self.btc = CurrencyModel.objects.create(code="BTC", name="Bitcoin", fiat_rate=D(0))
        self.pair = TradingPairModel.objects.create(base_currency=self.btc, quote_currency=self.usdt)
        make_s22()
        WalletModel.objects.create(user=self.seller, asset_type=self.btc, available_balance=D(2))
        WalletModel.objects.create(user=self.buyer, asset_type=self.usdt, available_balance=D(15000000))

    def _order(self, order_type, qty, price):
        return {"trading_pair": self.pair.id, "quantity": str(qty), "price": str(price), "order_type": order_type}

    def _cross_big_trade(self):
        """賣 1@12,000,000（maker）→ 買 1@12,000,000（taker）交叉成交，法幣 12M ≥ T1 門檻 10M。

        監控用 `transaction.on_commit(lambda: celery_evaluate_transaction.delay(tx.id))` 派任務，
        而 TestCase 的交易永不真正 commit，on_commit 預設不觸發；用 captureOnCommitCallbacks(execute=True)
        強制在下單段結束後執行回呼（搭配 CELERY_TASK_ALWAYS_EAGER 讓任務同步跑），案件才會被建。
        """
        with self.captureOnCommitCallbacks(execute=True):
            self.client.force_authenticate(user=self.seller)
            s = self.client.post(ORDER_URL, self._order(OrderType.SELL, 1, 12000000), format="json")
            self.client.force_authenticate(user=self.buyer)
            b = self.client.post(ORDER_URL, self._order(OrderType.BUY, 1, 12000000), format="json")
        return s, b

    def test_big_trade_creates_case_and_settles(self):
        s, b = self._cross_big_trade()
        self.assertEqual(s.status_code, 201)
        self.assertEqual(b.status_code, 201)
        # 交易照常成立、結算正確
        self.assertEqual(TransactionModel.objects.count(), 1)
        self.assertEqual(WalletModel.objects.get(user=self.buyer, asset_type=self.btc).available_balance, D(1))
        # 買方（新戶 tier0）被標記為 T1，賣方（tier2）不被標記
        buyer_case = SuspiciousCaseModel.objects.filter(user=self.buyer)
        self.assertEqual(buyer_case.count(), 1)
        self.assertEqual(buyer_case.get().rule.code, "T1")
        self.assertFalse(SuspiciousCaseModel.objects.filter(user=self.seller).exists())

    def test_evaluate_failure_does_not_break_trade(self):
        """旁路：evaluate 掛掉，成交與結算仍完成。

        celery_evaluate_transaction 任務內須 try/except 吞例外——否則在 EAGER_PROPAGATES 下
        例外會一路拋出、本測試即失敗。（成交在派送前早已 commit，故無論如何交易都成立。）
        patch 的是 monitoring.tasks 內的名稱，並斷言確實被呼叫，確保真的走到「評估拋錯」這條路。
        """
        with mock.patch("monitoring.tasks.evaluate_transaction", side_effect=RuntimeError("boom")) as evaluate:
            s, b = self._cross_big_trade()
        evaluate.assert_called_once()  # patch 有生效、評估確實拋錯
        self.assertFalse(SuspiciousCaseModel.objects.exists())
        self.assertEqual(s.status_code, 201)
        self.assertEqual(b.status_code, 201)
        self.assertEqual(TransactionModel.objects.count(), 1)
        self.assertEqual(WalletModel.objects.get(user=self.buyer, asset_type=self.btc).available_balance, D(1))

    def test_each_matched_transaction_is_evaluated(self):
        """一張 taker 吃兩個 maker → 兩筆成交，兩個 id 都要各派一次評估任務
        且送的是 id（不是 model 物件）。"""
        with mock.patch("transaction.services.celery_evaluate_transaction") as task:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.force_authenticate(user=self.seller)
                self.client.post(ORDER_URL, self._order(OrderType.SELL, 1, 6000000), format="json")
                self.client.post(ORDER_URL, self._order(OrderType.SELL, 1, 6000000), format="json")
                self.client.force_authenticate(user=self.buyer)
                b = self.client.post(ORDER_URL, self._order(OrderType.BUY, 2, 6000000), format="json")
        self.assertEqual(b.status_code, 201)
        tx_ids = set(TransactionModel.objects.values_list("id", flat=True))
        self.assertEqual(len(tx_ids), 2)
        dispatched = [c.args[0] if c.args else c.kwargs.get("transaction_id") for c in task.delay.call_args_list]
        self.assertCountEqual(dispatched, tx_ids)

    def test_dispatch_failure_does_not_break_trade(self):
        """旁路：派送評估任務失敗（如 broker 連不上，錯誤發生在 commit 當下）→ 成交與結算照常完成、
        例外不外拋（派送處需 try/except）。"""
        with mock.patch("transaction.services.celery_evaluate_transaction") as task:
            task.delay.side_effect = ConnectionError("broker down")
            s, b = self._cross_big_trade()
        self.assertEqual(s.status_code, 201)
        self.assertEqual(b.status_code, 201)
        self.assertEqual(TransactionModel.objects.count(), 1)
        self.assertEqual(WalletModel.objects.get(user=self.buyer, asset_type=self.btc).available_balance, D(1))
