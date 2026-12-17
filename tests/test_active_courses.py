from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from whoishere.models import AttendancePoll, Course


@override_settings(ROOT_URLCONF="whoishere.urls")
class ActiveCourseTests(TestCase):
    def setUp(self):
        self.active = Course.objects.create(semester="Spring", year=2050, course_number=7000, nickname="Current")
        self.inactive = Course.objects.create(semester="Fall", year=2049, course_number=7000, nickname="Finished", is_active=False)
        self.client.force_login(get_user_model().objects.create_superuser("teacher", password="password123"))

    def test_create_poll_only_offers_active_courses(self):
        page = self.client.get(reverse("create-poll"))
        self.assertContains(page, "Current")
        self.assertNotContains(page, "Finished")

    def test_create_poll_refuses_inactive_course(self):
        data = {"course": self.inactive.pk, "starts": "2050-01-10 10:00"}
        self.assertContains(self.client.post(reverse("create-poll"), data), "Select a valid choice")
        self.assertEqual(AttendancePoll.objects.count(), 0)
        self.client.post(reverse("create-poll"), {**data, "course": self.active.pk})
        self.assertEqual(AttendancePoll.objects.get().course, self.active)

    def test_admin_poll_form(self):
        def offered(url):
            return set(self.client.get(url).context["adminform"].form.fields["course"].queryset)
        other_inactive = Course.objects.create(semester="Fall", year=2048, course_number=7000, is_active=False)
        poll = AttendancePoll.objects.create(course=self.inactive)
        change = reverse("checkin-admin:whoishere_attendancepoll_change", args=[poll.pk])
        self.assertEqual(offered(reverse("checkin-admin:whoishere_attendancepoll_add")), {self.active})
        self.assertEqual(offered(change), {self.active, self.inactive})
        self.assertNotIn(other_inactive, offered(change))
        #a poll for an inactive course can still be edited
        data = {"course": self.inactive.pk, "starts_0": "2050-01-10", "starts_1": "10:00", "expires_0": "2050-01-10", "expires_1": "11:00"}
        self.assertEqual(self.client.post(change, data).status_code, 302)
        poll.refresh_from_db()
        self.assertEqual(poll.starts.year, 2050)

    def test_migration_marks_old_courses_inactive(self):
        old = Course.objects.create(semester="Fall", year=2049, course_number=7000, nickname="Old")
        unnamed = Course.objects.create(semester="Fall", year=2049, course_number=7000, nickname=None)
        import_module("whoishere.migrations.0004_course_is_active").mark_old_courses_inactive(apps, None)
        self.assertEqual(set(Course.objects.filter(is_active=True)), {self.active, unnamed})
        old.refresh_from_db()
        self.assertEqual(old.nickname, "Old")
