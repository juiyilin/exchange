from django.db import models


class MonitorType(models.TextChoices):
    SYSTEM = 'SYSTEM', '系統自動比對'
    MANUAL = 'MANUAL', '人工建案'


class CaseStatus(models.TextChoices):
    PENDING = 'PENDING', '待審'
    CLOSED = 'CLOSED', '結案'
