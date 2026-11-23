from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from whoishere.models import AttendancePoll, Course

User = get_user_model()

@override_settings(ROOT_URLCONF="whoishere.urls")
class ViewPermissionTests(TestCase):
    def setUp(self):
        Course.objects.create(semester="Spring", year=2050, course_number="7000")
        AttendancePoll.objects.create(course=Course.objects.get(pk=1))

        ## define urlnames in a tuple that has the named url pattern, whether or not it is protected, and optionally
        ## any necessary kwargs as the final element
        self.urlnames_to_check = [
            ('success','unprotected'),
            ("splash", "unprotected"),
            ('login', "unprotected"),
            ("checkin-view", "unprotected", {"slug":AttendancePoll.objects.get(pk=1).slug}),
            ('attendance-poll-list',"protected"),
            ("qr","protected", {"slug":AttendancePoll.objects.get(pk=1).slug}),
            ("create-poll", "protected"),
            ('checkin-list', 'protected')
                              ]
        # 1. Create a standard user with no permissions
        self.regular_user = User.objects.create_user(
            username="regular", password="password123"
        )

        # 2. Create a user and assign a specific model permission
        self.authorized_user = User.objects.create_user(
            username="authorized", password="password123"
        )

        permission = Permission.objects.get(codename="add_attendancepoll")
        self.authorized_user.user_permissions.add(permission)




    def test_anonymous_user(self):
        for urlname in self.urlnames_to_check:
            if len(urlname) == 2:
                response = self.client.get(reverse(urlname[0]))
            if len(urlname) == 3:
                response = self.client.get(reverse(urlname[0], kwargs=urlname[-1]))

            if(urlname[1] == "unprotected"):
                self.assertEqual(response.status_code, 200)
            if(urlname[1] == "protected"):
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("login"),response.url)

    def test_regular_user_denied_access(self):
        self.client.force_login(self.regular_user)
        for urlname in self.urlnames_to_check:
            if len(urlname) == 2:
                response = self.client.get(reverse(urlname[0]))
            if len(urlname) == 3:
                response = self.client.get(reverse(urlname[0], kwargs=urlname[-1]))
            if(urlname[1] == "unprotected"):
                self.assertEqual(response.status_code, 200)
            if urlname[1] == "protected":
                self.assertEqual(response.status_code, 403)

    def test_authorized_user_granted_access(self):
        self.client.force_login(self.authorized_user)
        for urlname in self.urlnames_to_check:
            if len(urlname) == 2:
                response = self.client.get(reverse(urlname[0]))
            if len(urlname) == 3:
                response = self.client.get(reverse(urlname[0], kwargs=urlname[-1]))
            if(urlname[1] == "unprotected"):
                self.assertEqual(response.status_code, 200)
            if(urlname[1] == "protected"):
                self.assertEqual(response.status_code, 200)