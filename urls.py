from whoishere.views import (QRView, CheckinView, SuccessView, SplashView,
                             AttendancePollList, AttendancePollCreate, CheckinList, login_view,
                             UndoCheckinView, RosterList, RosterUploadView, AttendanceExportView,
                             QRCurrentView)
"""
URL configuration for whoishere project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from whoishere.admin import checkinAdminSite, admin
from django.urls import path

urlpatterns = [
    path('success/', SuccessView.as_view(), name='success'),
    path("accounts/login/", login_view, name="login"),
    path('checkins/', CheckinList.as_view(), name='checkin-list'),
    path('checkin/<slug:slug>/', CheckinView.as_view(), name="checkin-view"),
    path('undo-checkin/', UndoCheckinView.as_view(), name='undo-checkin'),
    path('rosters/', RosterList.as_view(), name='roster-list'),
    path('rosters/<int:pk>/upload/', RosterUploadView.as_view(), name='roster-upload'),
    path('rosters/<int:pk>/attendance.csv', AttendanceExportView.as_view(), name='attendance-export'),
    path('attendance-polls/', AttendancePollList.as_view(), name='attendance-poll-list'),
    path('qr/<slug:slug>', QRView.as_view(), name='qr'),
    path('qr/<slug:slug>/current/', QRCurrentView.as_view(), name='qr-current'),
    path('create-poll/', AttendancePollCreate.as_view(), name='create-poll'),
    path('admin/', checkinAdminSite.urls),
    path('su/',admin.site.urls),
    path('', SplashView.as_view(), name='splash'),
]
