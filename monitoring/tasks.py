from monitoring.services import evaluate_transaction
from celery import shared_task

from transaction.models import TransactionModel


@shared_task
def celery_evaluate_transaction(transaction_id):
    try:
        transaction = TransactionModel.objects.select_related('buy_order', 'sell_order').get(id=transaction_id)
    except TransactionModel.DoesNotExist:
        return
    try:
        evaluate_transaction(transaction)
    except Exception as e:
        return