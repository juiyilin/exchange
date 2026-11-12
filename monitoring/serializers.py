from rest_framework import serializers
from monitoring.models import SuspiciousCaseModel


class MonitoringCaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = SuspiciousCaseModel
        fields = '__all__'


class MonitoringCaseSummarySerializer(serializers.Serializer):
    user_id = serializers.IntegerField()
    rule_codes = serializers.JSONField()
    case_numbers = serializers.JSONField()
    pending_count = serializers.IntegerField()
    latest_at = serializers.DateTimeField()
    

class MonitoringCaseReviewSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()
    note = serializers.CharField()
    rule_id = serializers.IntegerField(required=False)

