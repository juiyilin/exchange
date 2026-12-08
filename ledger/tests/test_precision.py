"""
金額精度契約（範圍二前置，見 docs/01-2_currency_spec.md §2）。

現況：全系統金額欄位為 Decimal(20,2)，只有 2 位小數 → 1 satoshi(0.00000001) 會被
截成 0.00，直接弄丟用戶資產。本輪採「方案一」：把所有「鏈上金額」欄位改成
Decimal(max_digits=36, decimal_places=18)，這些 round-trip 測試才會綠。

這些測試現在是紅的（會被截斷），實作改完精度後轉綠——就是「不丟錢」的守門契約。
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from currency.models import CurrencyModel, TradingPairModel
from ledger.constants import (
    BalanceFieldType,
    DepositWithdrawStatus,
    DepositWithdrawType,
    ReasonType,
)
from ledger.models import DepositWithdrawModel, LedgerEntryModel
from member.models import WalletModel
from member.serializers.wallet import WithdrawSerializer
from transaction.constants import OrderType
from transaction.models import OrderModel, TransactionModel

SAT = Decimal("0.00000001")             # BTC 最小單位（8 位小數）
WEI = Decimal("0.000000000000000001")   # 18 位小數（ETH 類），驗 decimal_places 足夠


class AmountPrecisionTest(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="precision_user")
        self.btc = CurrencyModel.objects.create(code="BTC", name="Bitcoin")
        self.usdt = CurrencyModel.objects.create(code="USDT", name="Tether")
        self.pair = TradingPairModel.objects.create(base_currency=self.btc, quote_currency=self.usdt)

    def test_wallet_balance_keeps_smallest_unit(self):
        w = WalletModel.objects.create(
            user=self.user, asset_type=self.btc, available_balance=SAT, frozen_balance=WEI)
        w.refresh_from_db()
        self.assertEqual(w.available_balance, SAT)
        self.assertEqual(w.frozen_balance, WEI)

    def test_order_quantity_price_keep_precision(self):
        o = OrderModel.objects.create(
            user=self.user, trading_pair=self.pair, quantity=SAT, price=WEI, order_type=OrderType.BUY)
        o.refresh_from_db()
        self.assertEqual(o.quantity, SAT)
        self.assertEqual(o.price, WEI)

    def test_transaction_quantity_price_keep_precision(self):
        buy = OrderModel.objects.create(
            user=self.user, trading_pair=self.pair, quantity=SAT, price=SAT, order_type=OrderType.BUY)
        sell = OrderModel.objects.create(
            user=self.user, trading_pair=self.pair, quantity=SAT, price=SAT, order_type=OrderType.SELL)
        tx = TransactionModel.objects.create(buy_order=buy, sell_order=sell, quantity=SAT, price=WEI)
        tx.refresh_from_db()
        self.assertEqual(tx.quantity, SAT)
        self.assertEqual(tx.price, WEI)

    def test_ledger_entry_keeps_precision(self):
        e = LedgerEntryModel.objects.create(
            user=self.user, asset_type=self.btc, reason=ReasonType.DEPOSIT,
            balance_field=BalanceFieldType.AVAILABLE, delta=SAT, balance_after=WEI,
            ref_type="manual", ref_id="")
        e.refresh_from_db()
        self.assertEqual(e.delta, SAT)
        self.assertEqual(e.balance_after, WEI)

    def test_deposit_withdraw_amount_keeps_precision(self):
        dw = DepositWithdrawModel.objects.create(
            user=self.user, asset_type=self.btc, amount=SAT,
            direction=DepositWithdrawType.WITHDRAW, status=DepositWithdrawStatus.DONE)
        dw.refresh_from_db()
        self.assertEqual(dw.amount, SAT)


class WithdrawSerializerPrecisionTest(TestCase):
    def test_accepts_satoshi_quantity(self):
        """手寫的 WithdrawSerializer.quantity 也要放寬精度，否則 satoshi 出金會被截成 0 而被拒。"""
        s = WithdrawSerializer(data={"asset_type_id": 1, "quantity": "0.00000001"})
        self.assertTrue(s.is_valid(), s.errors)
        self.assertEqual(s.validated_data["quantity"], SAT)
