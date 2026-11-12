from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import F, Count, OuterRef, Value
from django.db.models.functions import Concat
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ReadOnlyModelViewSet
from rest_framework import status
from common.permissions import ReviewKYCPermission
from monitoring.models import SuspiciousCaseModel
from monitoring.constants import CaseStatus
from monitoring.serializers import MonitoringCaseReviewSerializer, MonitoringCaseSerializer, MonitoringCaseSummarySerializer


class MonitoringCaseViewSet(ReadOnlyModelViewSet):
    permission_classes = [ReviewKYCPermission]
    queryset = SuspiciousCaseModel.objects.all()
    serializer_class = MonitoringCaseSerializer
    filterset_fields = ['user', 'status', 'rule']
    ordering = ['created_at']

    @action(methods=['get'], detail=False)
    def summary(self, request, *args, **kwargs):
        latest_at_subquery = SuspiciousCaseModel.objects.filter(status=CaseStatus.PENDING, user=OuterRef('user')).order_by('-id').values('created_at')[:1]
        queryset = SuspiciousCaseModel.objects.filter(status=CaseStatus.PENDING).values('user_id').annotate(
            rule_codes=ArrayAgg(Concat(F('scenario__code'), Value(' '), F('rule__code')), distinct=True),
            case_numbers=ArrayAgg('case_number'),
            pending_count=Count('id'),
            latest_at=latest_at_subquery
        )
        queryset = self.filter_queryset(queryset)

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = MonitoringCaseSummarySerializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = MonitoringCaseSummarySerializer(queryset, many=True)
        return Response(serializer.data)

    def get_reported(self):
        if self.action == 'clear':
            return False
        elif self.action == 'report':
            return True
        return

    @action(methods=['post'], detail=False)
    def clear(self, request, *args, **kwargs):
        """
        批次結案‧判定不需通報
        """
        reported = self.get_reported()

        serializer = MonitoringCaseReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        filter_dict = {
            'rule_id': serializer.validated_data['rule_id']
        } if serializer.validated_data.get('rule_id') else {}

        updated_ct = SuspiciousCaseModel.objects.filter(
            status=CaseStatus.PENDING, user_id=serializer.validated_data['user_id'], **filter_dict
        ).update(status=CaseStatus.CLOSED, reported=reported, reviewer=request.user, review_note=serializer.validated_data['note'], reviewed_at=timezone.now())

        if not updated_ct:
            raise exceptions.NotFound('查無符合的待審案件')

        return Response({'message': f'successfully {self.action}', 'updated': updated_ct}, status=status.HTTP_200_OK)

    @action(methods=['post'], detail=False)
    def report(self, request, *args, **kwargs):
        return self.clear(request, *args, **kwargs)