import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.timezone import now

from whoishere.models import AttendancePoll, Checkin, Course, RosterEntry
from whoishere.roster import RosterError, normalize_identifier, parse_roster

#all students here are made up
ROSTER = "First Name,Last Name,Username\nMaria,Example,G11111111\nSam,Sample,ssample\n"


class ParseRosterTests(SimpleTestCase):
    def test_normalize_identifier(self):
        for typed, expected in [
            (" g12345678 ", "G12345678"), ("12345678", "G12345678"), ("G1234 5678", "G12345678"),
            ("SSample@gwu.edu", "ssample"), ("ssample", "ssample"), ("", ""), (None, ""),
        ]:
            self.assertEqual(normalize_identifier(typed), expected)

    def test_mixed_usernames(self):
        rows, problems = parse_roster("﻿" + ROSTER)
        self.assertEqual([(r["username"], r["kind"]) for r in rows],
                         [("G11111111", "GWID"), ("ssample", "Email handle")])
        self.assertEqual(problems, [])

    def test_odd_rows(self):
        rows, problems = parse_roster(
            "Username,Last Name,First Name\nG1234567,Short,Ann\n,Blank,Bob\nssample,One,Sam\nSSample@gwu.edu,Two,Sam\n\n")
        self.assertEqual([r["last_name"] for r in rows], ["Short", "One"])
        self.assertTrue(rows[0]["warning"])
        self.assertFalse(rows[1]["warning"])
        self.assertEqual(len(problems), 2)

    def test_other_columns_are_ignored(self):
        #extra columns before, between and after, with commas, newlines, blanks and similar names
        rows, problems = parse_roster(
            '"Section","Last Name","Student ID","First Name","Preferred First Name","Username","Last Access","Notes"\r\n'
            '"10","Example","999","Maria","Mia","G11111111","2050-01-01, 9:00","two\nlines"\r\n'
            '"","Sample","","Sam","","ssample"\r\n')
        self.assertEqual([(r["first_name"], r["last_name"], r["username"]) for r in rows],
                         [("Maria", "Example", "G11111111"), ("Sam", "Sample", "ssample")])
        self.assertEqual(problems, [])

    def test_unusable_files(self):
        for text in ("", "First Name,Last Name\nA,B\n", "First Name,Last Name,Username\n"):
            with self.assertRaises(RosterError):
                parse_roster(text)


@override_settings(ROOT_URLCONF="whoishere.urls")
class RosterTestCase(TestCase):
    def setUp(self):
        self.course = Course.objects.create(semester="Spring", year=2050, course_number=7000, nickname="one")
        self.maria = RosterEntry.objects.create(course=self.course, first_name="Maria", last_name="Example", username="G11111111")
        self.sam = RosterEntry.objects.create(course=self.course, first_name="Sam", last_name="Sample", username="ssample")
        self.poll = self.open_poll(self.course)

    def open_poll(self, course):
        return AttendancePoll.objects.create(course=course, starts=now() - datetime.timedelta(minutes=1))

    def check_in(self, GWID, handle, poll=None, client=None, **extra):
        poll = poll or self.poll
        return (client or self.client).post(reverse("checkin-view", args=[poll.slug]),
                                            {"GWID": GWID, "gw_email_handle": handle, **extra})


class CheckinTests(RosterTestCase):
    def test_either_identifier_matches(self):
        self.assertRedirects(self.check_in(" g11111111", "mexample@gwu.edu"), "/success/")
        self.assertRedirects(self.check_in("G22222222", "SSample", client=self.client_class()), "/success/")
        self.assertEqual(set(Checkin.objects.values_list("roster_entry", "student_last_name")),
                         {(self.maria.pk, "Example"), (self.sam.pk, "Sample")})

    def test_typo_in_the_other_identifier_still_links_both_days(self):
        self.check_in("G22222222", "ssample")
        self.check_in("G22222223", "ssample", poll=self.open_poll(self.course))
        self.assertEqual(Checkin.objects.filter(roster_entry=self.sam).count(), 2)

    def test_typo_then_fix(self):
        response = self.check_in("G11111112", "mexample")
        self.assertContains(response, "match the class roster")
        self.assertContains(response, 'name="review"')
        self.assertNotContains(response, "Maria")
        self.assertEqual(Checkin.objects.count(), 0)
        #the corrected form still has review set, and should match normally
        self.check_in("G11111111", "mexample", review="1")
        self.assertEqual(Checkin.objects.get().roster_entry, self.maria)

    def test_late_add_submits_for_review(self):
        self.assertContains(self.check_in("G33333333", "newbie", review="1"), "This field is required")
        names = {"student_first_name": "New", "student_last_name": "Bie", "review": "1"}
        response = self.client.post(reverse("checkin-view", args=[self.poll.slug]),
                                    {"GWID": "G33333333", "gw_email_handle": "newbie", **names}, follow=True)
        self.assertContains(response, "Submitted for review")
        self.assertIsNone(Checkin.objects.get().roster_entry)
        self.assertNotIn("GWID", self.client.session)
        again = self.check_in("G33333333", "newbie", client=self.client_class(), **names)
        self.assertContains(again, "already checked in")

    def test_identifiers_of_two_students(self):
        self.assertContains(self.check_in("G11111111", "ssample"), "two different people")
        self.assertEqual(Checkin.objects.count(), 0)

    def test_duplicate_is_refused(self):
        self.check_in("G11111111", "mexample")
        response = self.check_in("G11111111", "other", client=self.client_class())
        self.assertContains(response, "already checked in")
        self.assertEqual(Checkin.objects.count(), 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Checkin.objects.create(attendance_poll=self.poll, roster_entry=self.maria)

    def test_simultaneous_duplicate_is_refused(self):
        with mock.patch("whoishere.views.CheckinModelForm.save", side_effect=IntegrityError):
            self.assertContains(self.check_in("G11111111", "mexample"), "already checked in")

    def test_student_in_two_courses(self):
        other = Course.objects.create(semester="Spring", year=2050, course_number=7000, nickname="two")
        entry = RosterEntry.objects.create(course=other, first_name="Maria", last_name="Example", username="mexample")
        self.check_in("G11111111", "mexample")
        self.check_in("G11111111", "mexample", poll=self.open_poll(other))
        self.assertEqual(set(Checkin.objects.values_list("roster_entry", flat=True)), {self.maria.pk, entry.pk})

    def test_course_without_a_roster(self):
        poll = self.open_poll(Course.objects.create(semester="Fall", year=2050, course_number=7000))
        page = self.client.get(reverse("checkin-view", args=[poll.slug]))
        self.assertContains(page, "First Name")
        self.assertNotContains(page, "Still not working")
        self.check_in("G11111111", "mexample", poll=poll, student_first_name="Maria", student_last_name="Example")
        self.assertIsNone(Checkin.objects.get().roster_entry)

    def test_closed_and_missing_polls(self):
        AttendancePoll.objects.filter(pk=self.poll.pk).update(expires=now() - datetime.timedelta(seconds=1))
        self.assertContains(self.check_in("G11111111", "mexample"), "not currently open")
        self.assertEqual(self.client.get(reverse("checkin-view", args=["NOPE"])).status_code, 404)

    def test_undo(self):
        self.check_in("G11111111", "mexample")
        self.assertContains(self.client.get("/success/"), "Checked in as Maria")
        self.client_class().post(reverse("undo-checkin"))  #someone else can't undo it
        self.assertEqual(Checkin.objects.count(), 1)
        self.assertRedirects(self.client.post(reverse("undo-checkin")), reverse("checkin-view", args=[self.poll.slug]))
        self.assertEqual(Checkin.objects.count(), 0)
        self.assertNotIn("GWID", self.client.session)

    def test_undo_after_poll_closes(self):
        self.check_in("G11111111", "mexample")
        AttendancePoll.objects.filter(pk=self.poll.pk).update(expires=now() - datetime.timedelta(seconds=1))
        self.client.post(reverse("undo-checkin"))
        self.assertEqual(Checkin.objects.count(), 1)


class InstructorTests(RosterTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("roster-upload", args=[self.course.pk])
        self.client.force_login(get_user_model().objects.create_superuser("teacher", password="password123"))

    def preview(self, text):
        return self.client.post(self.url, {"file": SimpleUploadedFile("roster.csv", text.encode())})

    def test_pages_are_protected(self):
        for url in (self.url, reverse("roster-list")):
            self.assertEqual(self.client_class().get(url).status_code, 302)
            self.assertEqual(self.client_class().post(url).status_code, 302)
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_list_only_has_courses_with_recent_checkins(self):
        old, new = (Course.objects.create(semester="Fall", year=2050, course_number=7000, nickname=n) for n in ("old", "new"))
        for course, days in ((self.course, 364), (self.course, 1), (old, 366)):
            checkin = Checkin.objects.create(attendance_poll=self.open_poll(course))
            Checkin.objects.filter(pk=checkin.pk).update(timestamp=now() - datetime.timedelta(days=days))
        url = reverse("roster-list")
        recent = list(self.client.get(url).context["object_list"])
        self.assertEqual(recent, [self.course])
        self.assertEqual(recent[0].student_count, 2)
        self.assertEqual(set(self.client.get(url + "?all").context["object_list"]), {self.course, old, new})

    def test_preview_saves_nothing(self):
        response = self.preview(ROSTER + "Ann,Other,aother\n")
        self.assertEqual([r["username"] for r in response.context["plan"]["new"]], ["aother"])
        self.assertEqual(self.course.roster.count(), 2)

    def test_reupload_keeps_links(self):
        self.client_class().post(reverse("checkin-view", args=[self.poll.slug]), {"GWID": "G22222222", "gw_email_handle": "ssample"})
        #Sam is now listed by GWID, and Maria isn't in the file
        text = "First Name,Last Name,Username\nSam,Sample,G22222222\nAnn,Other,aother\n"
        plan = self.preview(text).context["plan"]
        self.assertEqual([entry for entry, row in plan["username_changes"]], [self.sam])
        self.assertEqual(plan["not_in_file"], [self.maria])
        self.client.post(self.url, {"confirm": "1", "csv_text": text, "same_student": [self.sam.pk]})
        self.sam.refresh_from_db()
        self.assertEqual(self.sam.username, "G22222222")
        self.assertEqual(self.course.roster.count(), 3)
        self.assertEqual(Checkin.objects.get().roster_entry, self.sam)

    def test_unconfirmed_username_change_adds_a_student(self):
        self.client.post(self.url, {"confirm": "1", "csv_text": "First Name,Last Name,Username\nSam,Sample,G22222222\n"})
        self.assertEqual(self.course.roster.filter(last_name="Sample").count(), 2)

    def test_upload_links_earlier_checkins(self):
        def add(GWID, handle, poll=None, **extra):
            return Checkin.objects.create(attendance_poll=poll or self.poll, GWID=GWID, gw_email_handle=handle, **extra)
        other_poll = self.open_poll(Course.objects.create(semester="Fall", year=2050, course_number=7000))
        second_poll = self.open_poll(self.course)
        by_handle = add("G33333333", "Newbie ", student_first_name="Typed")
        by_gwid = add("G44444444", "whatever")
        next_day = add("G33333334", "newbie", poll=second_poll)
        already_linked = add("G11111111", "mexample", roster_entry=self.maria)
        left_alone = [
            add("G55555555", "newbie"),             #Newbie is already checked in for this poll
            add("G44444444", "newbie", poll=second_poll),  #two different students
            add("G66666666", "nobody"),             #nobody on the roster
            add("G33333333", "newbie", poll=other_poll),   #a different course
        ]
        text = ROSTER + "New,Bie,newbie\nFour,Student,G44444444\n"
        self.preview(text)
        self.assertEqual(Checkin.objects.exclude(roster_entry=None).count(), 1)  #preview links nothing
        response = self.client.post(self.url, {"confirm": "1", "csv_text": text}, follow=True)
        self.assertContains(response, "Linked 3 earlier check-ins, 3 still need review.")

        newbie = self.course.roster.get(username="newbie")
        for checkin, username in ((by_handle, "newbie"), (by_gwid, "G44444444"), (next_day, "newbie"), (already_linked, "G11111111")):
            checkin.refresh_from_db()
            self.assertEqual(checkin.roster_entry.username, username)
        self.assertEqual(newbie.checkin_set.count(), 2)
        by_handle.refresh_from_db()
        self.assertEqual((by_handle.student_first_name, by_handle.gw_email_handle), ("Typed", "Newbie "))
        for checkin in left_alone:
            checkin.refresh_from_db()
            self.assertIsNone(checkin.roster_entry)

        #uploading the same file again changes nothing
        response = self.client.post(self.url, {"confirm": "1", "csv_text": text}, follow=True)
        self.assertContains(response, "Linked 0 earlier check-ins, 3 still need review.")

    def test_attendance_export(self):
        def poll_at(*when):
            return AttendancePoll.objects.create(course=self.course, starts=datetime.datetime(*when, tzinfo=datetime.timezone.utc))
        def add(poll, entry):
            Checkin.objects.create(attendance_poll=poll, roster_entry=entry)
        self.sam.first_name = "Sám"
        self.sam.save()
        #late evening in New York on Jan 10 is already Jan 11 in UTC
        first, evening, second, unused = poll_at(2050, 1, 10, 15), poll_at(2050, 1, 11, 2), poll_at(2050, 1, 12, 15), poll_at(2050, 1, 13, 15)
        add(first, self.maria)
        add(evening, self.maria)
        add(evening, self.sam)
        add(second, self.maria)
        add(second, None)
        other = Course.objects.create(semester="Fall", year=2050, course_number=7000)
        add(self.open_poll(other), RosterEntry.objects.create(course=other, first_name="Not", last_name="Here", username="nhere"))

        url = reverse("attendance-export", args=[self.course.pk])
        response = self.client.get(url)
        self.assertIn("attendance-ANTH-7000-Spring-2050.csv", response["Content-Disposition"])
        self.assertEqual(response.content.decode("utf-8-sig").splitlines(), [
            "Last Name,First Name,Username,2050-01-10,2050-01-12,Days Present,Class Days",
            "Example,Maria,G11111111,1,1,2,2",
            "Sample,Sám,ssample,1,0,1,2",
        ])
        page = self.client.get(reverse("roster-list") + "?all")
        course = page.context["object_list"].get(pk=self.course.pk)
        self.assertEqual((course.student_count, course.review_count), (2, 1))
        self.assertContains(page, "1 check-in to review, not included")

        self.assertEqual(self.client_class().get(url).status_code, 302)
        student = self.client_class()
        student.force_login(get_user_model().objects.create_user("student"))
        self.assertEqual(student.get(url).status_code, 403)

    def test_bad_file(self):
        self.assertContains(self.preview("a,b\n1,2\n"), "missing these columns")

    def test_review_in_admin(self):
        checkin = Checkin.objects.create(attendance_poll=self.poll, student_first_name="Sam", student_last_name="Sample",
                                         gw_email_handle="ssampel", GWID="G22222222")
        other = Course.objects.create(semester="Fall", year=2050, course_number=7000)
        RosterEntry.objects.create(course=other, first_name="Not", last_name="Here", username="nhere")
        self.assertContains(self.client.get(reverse("roster-list")), "1 check-in to review")
        changelist = reverse("checkin-admin:whoishere_checkin_changelist")
        self.assertContains(self.client.get(changelist + "?roster_status=review"), "ssampel")
        self.assertNotContains(self.client.get(changelist + "?roster_status=matched"), "ssampel")

        url = reverse("checkin-admin:whoishere_checkin_change", args=[checkin.pk])
        self.assertNotContains(self.client.get(url), "nhere")
        data = {"attendance_poll": self.poll.pk, "roster_entry": self.sam.pk, "student_first_name": "Sam",
                "student_last_name": "Sample", "gw_email_handle": "ssampel", "GWID": "G22222222"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        checkin.refresh_from_db()
        self.assertEqual(checkin.roster_entry, self.sam)

        #a second check-in can't be assigned to the same student for this poll
        second = Checkin.objects.create(attendance_poll=self.poll, student_first_name="S", student_last_name="S",
                                        gw_email_handle="x", GWID="G22222223")
        response = self.client.post(reverse("checkin-admin:whoishere_checkin_change", args=[second.pk]), data)
        self.assertContains(response, "already checked in")
