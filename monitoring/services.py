from datetime import timedelta

from django.db import models
from django.db.models import F, Q, Case, Sum, When
from common.func import format_decimal
from monitoring.models import SuspiciousRuleModel, SuspiciousCaseModel
from transaction.models import TransactionModel
from django.utils import timezone


def evaluate_s22_t1(transaction, rule): 
    """
    客戶註冊後n天內有新台幣x萬之交易，（包含法幣兌換虛擬貨幣，或者幣幣交易）
    s22 t1 param = {
        "window_days": 3,
        "tier_threshold": {"0": 10000000, "1": 30000000, "2": None},
    },
    """
    buyer = transaction.buy_order.user
    seller = transaction.sell_order.user
    users = [buyer, seller]
    params = rule.params

    for user in users:
        # get threshold
        kyc_tier = str(user.profile.kyc_tier)
        threshold = params['tier_threshold'][kyc_tier]
        if threshold is None:
            continue

        if transaction.created_at <= user.date_joined + timedelta(days=params['window_days']):
            transactions_list = TransactionModel.objects.select_related(
                'buy_order__trading_pair__quote_currency'
            ).filter(
                Q(Q(buy_order__user=user) | Q(sell_order__user=user)),
                created_at__range=[user.date_joined, user.date_joined + timedelta(days=params['window_days'])]
            )

            total_amount = 0
            detail_transactions = []
            for _transaction in transactions_list:
                if _transaction.buy_order.user == user:
                    amount = _transaction.quantity * _transaction.price * _transaction.buy_order.trading_pair.quote_currency.fiat_rate
                    total_amount += amount
                    order_type = _transaction.buy_order.order_type
                elif _transaction.sell_order.user == user:
                    amount = _transaction.quantity * _transaction.price * _transaction.sell_order.trading_pair.quote_currency.fiat_rate
                    total_amount += amount
                    order_type = _transaction.sell_order.order_type
                detail_transactions.append(
                        {
                            'id': _transaction.id, 'order_type': order_type, 'quantity': format_decimal(_transaction.quantity),
                            'price': format_decimal(_transaction.price), 'fiat_value': format_decimal(amount), 'at': _transaction.created_at.isoformat()
                        }
                    )

            if total_amount >= threshold:
                detail = {
                    'window': [user.date_joined.isoformat(), (user.date_joined + timedelta(days=params['window_days'])).isoformat()],
                    'threshold': threshold,
                    'amount': format_decimal(total_amount),
                    'transactions': detail_transactions
                }
                SuspiciousCaseModel.objects.get_or_create(user=user, rule=rule, ref_id=str(transaction.id),
                                                          defaults={'scenario': rule.scenario, 'ref_type': transaction.__class__.__name__, 'detail': detail})
    return True

def evaluate_s22_t2(transaction, rule):
    """
    客戶於本公司n個月內均無交易（即所謂靜止戶）而於 x 小時內(含)交易，金額達新台幣a萬。
    {
        "dormant_months": 6,
        "window_hours": 24,
        "tier_threshold": {"0": 1000000, "1": 3000000, "2": None},
    }
    """
    buyer = transaction.buy_order.user
    seller = transaction.sell_order.user
    users = [buyer, seller]
    params = rule.params

    anchor_time = transaction.created_at
    window_start = anchor_time - timedelta(hours=params['window_hours'])
    dormant_start = anchor_time - timedelta(days=params['dormant_months'] * 30)
    for user in users:
        # get threshold
        kyc_tier = str(user.profile.kyc_tier)
        threshold = params['tier_threshold'][kyc_tier]
        if threshold is None:
            continue

        at_least_one_transaction = TransactionModel.objects.filter(
            Q(buy_order__user=user) | Q(sell_order__user=user),
            created_at__lt=window_start,
        )
        if not at_least_one_transaction.exists():
            continue

        # x 小時內(含)交易
        window_hours_transactions = TransactionModel.objects.select_related(
            'buy_order__trading_pair__quote_currency'
        ).filter(
            Q(buy_order__user=user) | Q(sell_order__user=user),
            created_at__gte=window_start,
            created_at__lte=anchor_time
        )

        # n個月內均無交易（即所謂靜止戶）
        dormant_months_transactions = TransactionModel.objects.filter(
            Q(buy_order__user=user) | Q(sell_order__user=user),
            created_at__gte=dormant_start,
            created_at__lt=window_start
        )

        if dormant_months_transactions.exists():
            continue

        total_amount = window_hours_transactions.annotate(amount=Case(
            When(buy_order__user=user, then=F('quantity') * F('price') * F('buy_order__trading_pair__quote_currency__fiat_rate')),
            When(sell_order__user=user, then=F('quantity') * F('price') * F('sell_order__trading_pair__quote_currency__fiat_rate')),
            default=0,
            output_field=models.DecimalField()
        )).aggregate(total_amount=Sum('amount'))['total_amount'] or 0

        if total_amount >= threshold:
            detail = {
                'window': [window_start.isoformat(), anchor_time.isoformat()],
                'threshold': threshold,
                'amount': format_decimal(total_amount),
                'transactions': [{
                    'id': t.id, 'order_type': t.buy_order.order_type if t.buy_order.user == user else t.sell_order.order_type,
                    'quantity': format_decimal(t.quantity),
                    'price': format_decimal(t.price),
                    'fiat_value': format_decimal((t.quantity * t.price * (t.buy_order.trading_pair.quote_currency.fiat_rate if t.buy_order.user == user else t.sell_order.trading_pair.quote_currency.fiat_rate))),
                    'at': t.created_at.isoformat()
                } for t in window_hours_transactions]
            }
            SuspiciousCaseModel.objects.get_or_create(user=user, rule=rule, ref_id=str(transaction.id),
                                                      defaults={'scenario': rule.scenario, 'ref_type': transaction.__class__.__name__, 'detail': detail})
    return True


RULE_EVALUATORS = {                    # 定義在 evaluator 之後（它要引用那些函式）
    ("S22", "T1"): evaluate_s22_t1,
    ("S22", "T2"): evaluate_s22_t2,
}


def evaluate_transaction(transaction):

    rules = SuspiciousRuleModel.objects.select_related('scenario').filter(enable=True, scenario__enable=True)
    for rule in rules:
        rule_evaluator_key = (rule.scenario.code, rule.code)
        evaluator = RULE_EVALUATORS[rule_evaluator_key]

        evaluator(transaction, rule)
