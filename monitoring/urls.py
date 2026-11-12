from rest_framework import routers

from .views import MonitoringCaseViewSet

router = routers.SimpleRouter()
router.register(r"case", MonitoringCaseViewSet)

urlpatterns = router.urls
