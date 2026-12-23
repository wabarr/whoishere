import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.timezone import now

from whoishere import checkin_codes
from whoishere.checkin_codes import ALPHABET, CODE_LENGTH, CODE_PERIOD, code_for, is_valid_code
from whoishere.models import AttendancePoll, Checkin, Course, RosterEntry


class FakePoll:
    def __init__(self, pk):
        self.pk = pk


def at_step(step):
    """Pretend the time is partway through the given step"""
    return mock.patch.object(checkin_codes.time, "time", return_value=step * CODE_PERIOD + 3.5)


class CodeTests(SimpleTestCase):
    def test_code_format(self):
        codes = {code_for(FakePoll(1), step) for step in range(200)}
        self.assertGreater(len(codes), 190)
        for code in codes:
            self.assertEqual(len(code), CODE_LENGTH)
            self.assertTrue(set(code) <= set(ALPHABET))

    def test_codes_differ_by_poll(self):
        self.assertNotEqual(code_for(FakePoll(1), 5), code_for(FakePoll(2), 5))

    @override_settings(SECRET_KEY="a different key")
    def test_codes_depend_on_the_secret_key(self):
        with override_settings(SECRET_KEY="local-test-only"):
            original = code_for(FakePoll(1), 5)
        self.assertNotEqual(code_for(FakePoll(1), 5), original)

    def test_current_and_previous_codes_work(self):
        poll = FakePoll(1)
        with at_step(1000):
            self.assertTrue(is_valid_code(poll, code_for(poll, 1000)))
            self.assertTrue(is_valid_code(poll, " " + code_for(poll, 999).lower()))
            self.assertFalse(is_valid_code(poll, code_for(poll, 998)))
            self.assertFalse(is_valid_code(poll, code_for(poll, 1001)))
            self.assertFalse(is_valid_code(FakePoll(2), code_for(poll, 1000)))
            for typed in ("", None, "ABC", code_for(poll, 1000) + "X"):
                self.assertFalse(is_valid_code(poll, typed))


@override_settings(ROOT_URLCONF="whoishere.urls")
class CheckinWithCodeTests(TestCase):
    def setUp(self):
        self.course = Course.objects.create(semester="Spring", year=2050, course_number=7000)
        RosterEntry.objects.create(course=self.course, first_name="Maria", last_name="Example", username="G11111111")
        self.poll = AttendancePoll.objects.create(course=self.course, starts=now() - datetime.timedelta(minutes=1))
        self.url = reverse("checkin-view", args=[self.poll.slug])
        self.details = {"GWID": "G11111111", "gw_email_handle": "mexample"}

    def test_without_a_code(self):
        self.assertContains(self.client.get(self.url), "type the code shown with it")
        self.assertContains(self.client.post(self.url, self.details), "type the code shown with it")
        self.assertEqual(Checkin.objects.count(), 0)

    def test_wrong_code(self):
        response = self.client.get(self.url, {"code": "AAAA"})
        self.assertContains(response, "expired or isn")
        self.assertNotIn("verified_polls", self.client.session)

    def test_scanned_code_lets_you_check_in_later(self):
        with at_step(1000):
            response = self.client.get(self.url, {"code": code_for(self.poll, 1000)})
        self.assertRedirects(response, self.url)
        #filling in the form takes longer than the code lasts
        with at_step(1100):
            self.assertContains(self.client.get(self.url), "Email handle")
            self.assertRedirects(self.client.post(self.url, self.details), "/success/")
        self.assertEqual(Checkin.objects.count(), 1)

    def test_forwarded_code_expires(self):
        with at_step(1000):
            code = code_for(self.poll, 1000)
        with at_step(1002):
            self.assertContains(self.client.get(self.url, {"code": code}), "expired or isn")

    def test_code_is_only_for_its_poll(self):
        other = AttendancePoll.objects.create(course=self.course, starts=now() - datetime.timedelta(minutes=1))
        self.client.get(self.url, {"code": code_for(self.poll)})
        self.assertContains(self.client.get(reverse("checkin-view", args=[other.slug])), "type the code shown with it")

    def test_typo_then_review_still_works(self):
        self.client.get(self.url, {"code": code_for(self.poll)})
        self.assertContains(self.client.post(self.url, {"GWID": "G99999999", "gw_email_handle": "nobody"}), "match the class roster")

    def test_closed_poll_skips_the_code(self):
        AttendancePoll.objects.filter(pk=self.poll.pk).update(expires=now() - datetime.timedelta(seconds=1))
        self.assertContains(self.client.post(self.url, self.details), "not currently open")


@override_settings(ROOT_URLCONF="whoishere.urls")
class HomePageCodeTests(TestCase):
    def setUp(self):
        self.course = Course.objects.create(semester="Spring", year=2050, course_number=7000)
        self.poll = self.open_poll()

    def open_poll(self, **times):
        times.setdefault("starts", now() - datetime.timedelta(minutes=1))
        return AttendancePoll.objects.create(course=self.course, **times)

    def test_home_page_asks_for_the_code(self):
        self.assertContains(self.client.get("/"), "Code on the screen")

    def test_code_goes_to_its_poll(self):
        self.open_poll()
        with at_step(1000):
            response = self.client.get("/", {"code": code_for(self.poll, 999).lower()})
        url = reverse("checkin-view", args=[self.poll.slug])
        self.assertRedirects(response, url)
        self.assertContains(self.client.get(url), "Email handle")

    def test_wrong_or_expired_code(self):
        with at_step(1000):
            old = code_for(self.poll, 998)
            for typed in ("AAAA", old, ""):
                self.assertContains(self.client.get("/", {"code": typed}), "expired or isn")
        self.assertNotIn("verified_polls", self.client.session)

    def test_closed_and_future_polls_are_not_found(self):
        closed = self.open_poll(starts=now() - datetime.timedelta(hours=2), expires=now() - datetime.timedelta(hours=1))
        future = self.open_poll(starts=now() + datetime.timedelta(hours=1))
        for poll in (closed, future):
            self.assertContains(self.client.get("/", {"code": code_for(poll)}), "expired or isn")

    def test_two_polls_with_the_same_code(self):
        self.open_poll()
        with mock.patch("whoishere.checkin_codes.is_valid_code", return_value=True):
            response = self.client.get("/", {"code": "ABCD"})
        self.assertContains(response, "Wait for the next code")
        self.assertNotIn("verified_polls", self.client.session)


@override_settings(ROOT_URLCONF="whoishere.urls")
class QRPageTests(TestCase):
    def setUp(self):
        self.poll = AttendancePoll.objects.create(course=Course.objects.create(semester="Spring", year=2050, course_number=7000))
        self.current = reverse("qr-current", args=[self.poll.slug])

    def test_qr_shows_the_current_code(self):
        self.client.force_login(get_user_model().objects.create_superuser("teacher", password="password123"))
        with at_step(1000):
            page = self.client.get(reverse("qr", args=[self.poll.slug]))
            data = self.client.get(self.current).json()
        code = code_for(self.poll, 1000)
        self.assertContains(page, code)
        self.assertContains(page, '<a href="http://testserver/">testserver</a>')
        self.assertEqual(data["code"], code)
        self.assertIn("<svg", data["svg"])
        self.assertAlmostEqual(data["seconds_left"], CODE_PERIOD - 3.5)
        self.assertEqual(data["URL"], "http://testserver" + reverse("checkin-view", args=[self.poll.slug]))
        self.assertEqual(self.client.get(reverse("qr-current", args=["NOPE"])).status_code, 404)

    def test_current_code_is_protected(self):
        self.assertEqual(self.client.get(self.current).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("student"))
        self.assertEqual(self.client.get(self.current).status_code, 403)
