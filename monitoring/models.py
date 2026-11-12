from django.contrib.auth.models import User

from common.func import generate_hex_uuid
from common.models import BaseTimeModel
from django.db import models
from .constants import CaseStatus, MonitorType


class SuspiciousScenarioModel(BaseTimeModel):
    code = models.CharField(max_length=4, unique=True, verbose_name='情境代碼', help_text='例如: S22')
    description = models.CharField(max_length=100, verbose_name='情境說明')
    monitor_type = models.CharField(choices=MonitorType.choices, max_length=20, verbose_name='監測類型', help_text='系統自動比對 / 人工建案')
    enable = models.BooleanField(default=False, verbose_name='是否啟用')

    class Meta:
        verbose_name = "可疑樣態設定表"
        verbose_name_plural = "可疑樣態設定表"


class SuspiciousRuleModel(BaseTimeModel):
    scenario = models.ForeignKey(SuspiciousScenarioModel, on_delete=models.CASCADE, related_name='rules', verbose_name='情境')
    code = models.CharField(max_length=4, verbose_name='規則代碼', help_text='例如: T1')
    description = models.CharField(max_length=100, verbose_name='規則說明')
    params = models.JSONField(default=dict, verbose_name='規則參數', help_text='門檻、時間窗、依 tier 門檻')
    enable = models.BooleanField(default=False, verbose_name='是否啟用')

    class Meta:
        verbose_name = "可疑樣態規則設定表"
        verbose_name_plural = "可疑樣態規則設定表"
        constraints = [
                models.UniqueConstraint(fields=['scenario', 'code'], name='unique_scenario_code')
            ]


class SuspiciousCaseModel(BaseTimeModel):
    case_number = models.CharField(default=generate_hex_uuid, max_length=32, unique=True, verbose_name="案件編號")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='suspicious_cases', verbose_name='被標記的trader')
    scenario = models.ForeignKey(SuspiciousScenarioModel, on_delete=models.SET_NULL, null=True, verbose_name='情境')
    rule = models.ForeignKey(SuspiciousRuleModel, on_delete=models.SET_NULL, null=True, verbose_name='規則', help_text='人工建案可為 null')
    ref_type = models.CharField(max_length=32, blank=True, default="", verbose_name='來源model', help_text='如果不是可疑交易產生的為 manual')
    ref_id = models.CharField(max_length=32, blank=True, default="", verbose_name='來源id', help_text='如果不是可疑交易產生的為 ""')
    detail = models.JSONField(default=dict, verbose_name='命中細節')
    status = models.CharField(choices=CaseStatus.choices, default=CaseStatus.PENDING, max_length=20, verbose_name='結案狀態')

    # 審核區域
    reported = models.BooleanField(null=True, default=None, verbose_name='是否需通報STR/SAR', help_text='尚未審核: null, 需通報: true, 不需通報: false')
    reviewer = models.ForeignKey(User, null=True, default=None, on_delete=models.SET_NULL, related_name='reviewed_suspicious_cases', verbose_name='審核者')
    review_note = models.TextField(blank=True, default='', verbose_name='審核理由/備註')
    reviewed_at = models.DateTimeField(null=True, blank=True, default=None, verbose_name='審核時間')

    class Meta:
        verbose_name = "可疑案件 / 待審清單"
        verbose_name_plural = "可疑案件 / 待審清單"
        constraints = [
            models.UniqueConstraint(  # 避免celery重複寫入
                        fields=['user', 'rule', 'ref_id'],
                        condition=models.Q(rule__isnull=False),
                        name='uniq_case_per_hit'
                    )
        ]