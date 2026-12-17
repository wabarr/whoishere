from django.contrib import admin
from whoishere.models import Course, Checkin, AttendancePoll, RosterEntry
import csv
from django.db.models import Q
from django.http import HttpResponse

class CourseAdmin(admin.ModelAdmin):
    fields = ["nickname", "instructor", "semester", "year", "subject_code", "course_number", "is_active"]
    list_display = ["__str__", "is_active"]
    list_editable = ["is_active"]
    list_filter = ["is_active"]


class RosterStatusFilter(admin.SimpleListFilter):
    title = "roster match"
    parameter_name = "roster_status"

    def lookups(self, request, model_admin):
        return [("review", "Needs review"), ("matched", "Matched"), ("no_roster", "Course has no roster")]

    def queryset(self, request, queryset):
        with_roster = RosterEntry.objects.values("course")
        if self.value() == "review":
            return queryset.filter(roster_entry=None, attendance_poll__course__in=with_roster)
        if self.value() == "matched":
            return queryset.exclude(roster_entry=None)
        if self.value() == "no_roster":
            return queryset.filter(roster_entry=None).exclude(attendance_poll__course__in=with_roster)
        return queryset


class RosterEntryAdmin(admin.ModelAdmin):
    list_display = ["last_name", "first_name", "username", "course"]
    list_filter = ["course"]
    search_fields = ["last_name", "first_name", "username"]


class CheckinAdmin(admin.ModelAdmin):
    fields = ["timestamp", "attendance_poll", "roster_entry", "student_last_name", "student_first_name", "gw_email_handle", "GWID"]
    readonly_fields = ["timestamp"]
    list_display = fields
    list_filter = [RosterStatusFilter, "attendance_poll__course__year", "attendance_poll__course__semester","attendance_poll__course__nickname"]
    search_fields = ["student_last_name", "student_first_name", "gw_email_handle", "GWID"]
    actions = ["export_as_csv"]
    list_select_related = ["attendance_poll__course", "roster_entry"]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        #only offer students from the roster of the course this check-in is for
        if obj and "roster_entry" in form.base_fields:
            form.base_fields["roster_entry"].queryset = obj.attendance_poll.course.roster.all()
        return form

    def export_as_csv(self, request, queryset):
        meta = self.model._meta
        field_names = [field.name for field in meta.fields]

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename={}.csv'.format(meta)
        writer = csv.writer(response)

        writer.writerow(field_names)
        for obj in queryset:
            row = writer.writerow([getattr(obj, field) for field in field_names])

        return response

    export_as_csv.short_description = "Export Selected"

class AttendanceCheckAdmin(admin.ModelAdmin):
    fields = ["slug", "course", "starts", "expires"]
    readonly_fields = ["slug"]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if "course" in form.base_fields:
            #an existing poll keeps its own course as a choice, even if that course is now inactive
            courses = Q(is_active=True) | Q(pk=obj.course_id if obj else None)
            form.base_fields["course"].queryset = Course.objects.filter(courses)
        return form

class CheckinAdminSite(admin.AdminSite):
    site_header = "Checkin administration"
checkinAdminSite = CheckinAdminSite(name='checkin-admin')

checkinAdminSite.register(Course, CourseAdmin)
checkinAdminSite.register(Checkin, CheckinAdmin)
checkinAdminSite.register(AttendancePoll, AttendanceCheckAdmin)
checkinAdminSite.register(RosterEntry, RosterEntryAdmin)
