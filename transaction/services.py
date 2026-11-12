"""
transaction 的業務邏輯層(service layer)：給 view、tasks、測試呼叫的同步業務邏輯。

放這裡的東西：跨 model 協調的業務邏輯(撮合、取消訂單)。
不放這裡的東西：
- Celery 進入點 → tasks.py(薄殼，只負責轉呼叫本模組)
- HTTP 層(權限、序列化)→ views.py
- 單一 model 自身的狀態操作 → models.py

全系統統一的鎖順序：TradingPair → Order → Wallet。
任何會 select_for_update 多種資源的函式都必須遵守，
順序不一致就有機會繞環造成 deadlock(見 test_concurrency.py)。
"""

from member.models import WalletModel
from currency.models import TradingPairModel
from monitoring.tasks import celery_evaluate_transaction
from transaction.exceptions import OrderNotCancelable
from .models import OrderModel, TransactionModel
from .constants import OrderType, OrderStatus
from django.db import transaction
from collections import deque


def match_order(order_id, trading_pair_id):
    """
    撮合方法：傳入 taker 訂單的 pk，在單一 transaction 內完成撮合與結算。
    依「價格優先、時間其次」逐筆吃掉對手單，成交價採 maker（先掛者）的價格。
    1. 傳入taker
    2. 找出maker列表
    3. 撮合
    4. 根據成交數量修改狀態
    5. 檢查是否為可疑交易
    """
    with transaction.atomic():
        # 同一trading_pair的撮合一次只准一個流程。必須在鎖任何訂單之前先拿，
        # 否則「先鎖自己的單、再搶對手單」會與反向撮合互鎖成環 → PostgreSQL deadlock。
        TradingPairModel.objects.select_for_update().get(id=trading_pair_id)
        try:
            # 極端情況下，這張單可能在「自己的撮合任務」跑起來之前，就已經被別張單當 maker 吃掉而成FULLY_FILLED。(單元測試 test_cross_fire_buy_sell)
            # 加上 Celery 是 at-least-once、
            # 同一任務可能重送 → 不擋的話會把已成交的單再撮一次 → 超賣（凍結變負被 CHECK 擋下）。
            taker = OrderModel.objects.select_for_update().get(id=order_id, status__in=[OrderStatus.PENDING, OrderStatus.PARTIALLY_FILLED])
        except OrderModel.DoesNotExist:
            return

        maker_orders = deque(
            OrderModel.objects.select_for_update().get_waiting_match_orders(taker)
        )
        if not maker_orders:
            return

        # 用「剩餘待成交量」而非 taker.quantity：這張單若先前已被當 maker 部分成交，
        # 用總量會把已成交的部分再撮一次
        taker_remaining = taker.waiting_transaction_quantity()

        check_suspicious_transactions = []
        while taker_remaining > 0 and maker_orders:
            maker = maker_orders.popleft()
            maker_remaining = maker.waiting_transaction_quantity()
            if maker_remaining <= 0:
                continue

            matched = min(taker_remaining, maker_remaining)
            if taker.order_type == OrderType.BUY:
                buy_order, sell_order = taker, maker
            else:
                buy_order, sell_order = maker, taker

            new_transaction = TransactionModel.objects.create(
                buy_order=buy_order,
                sell_order=sell_order,
                quantity=matched,
                price=maker.price,
            )
            WalletModel.objects.transfer_asset(new_transaction)

            taker_remaining -= matched
            maker.mark_maker_status(matched, maker_remaining)
            WalletModel.objects.release_frozen(maker)

            check_suspicious_transactions.append(new_transaction.id)

        taker.mark_taker_status(taker_remaining)
        WalletModel.objects.release_frozen(taker)

    for tx_id in check_suspicious_transactions:
        try:
            celery_evaluate_transaction.delay(tx_id)
        except Exception:
            pass
    return

def cancel_order(order_id, user):
    """
    1. 先鎖幣對，再鎖單
    2. 把單子改成已取消後，處理多餘的凍結餘額
    """
    with transaction.atomic():

        order = OrderModel.objects.get(id=order_id, user=user)
        trading_pair_id = order.trading_pair_id
        TradingPairModel.objects.select_for_update().get(id=trading_pair_id)


        order = OrderModel.objects.select_for_update().get(id=order_id, user=user)
        if order.status in [OrderStatus.FULLY_FILLED, OrderStatus.CANCELED]:
            raise OrderNotCancelable(order)

        order.status = OrderStatus.CANCELED
        order.save()

        WalletModel.objects.release_frozen(order)
    return