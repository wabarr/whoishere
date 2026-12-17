"""Reading class rosters and matching what students type against them.

A roster row has a first name, a last name and a "username", which is the
student's GWID for some students and their email handle for others.
"""
import csv
import io
import re
from zoneinfo import ZoneInfo

REQUIRED_COLUMNS = ("Last Name", "First Name", "Username")
CLASS_TIME_ZONE = ZoneInfo("America/New_York")
GWID_PATTERN = re.compile(r"^G[0-9]{8}$")


def normalize_identifier(value):
    """Put a GWID or email handle into the one form we store and compare."""
    value = re.sub(r"\s+", "", value or "").split("@")[0]
    if re.fullmatch(r"[Gg]?[0-9]{8}", value):
        return "G" + value[-8:]
    return value.lower()


def is_gwid(identifier):
    return bool(GWID_PATTERN.match(identifier))


class RosterError(Exception):
    """The file can't be used as a roster at all."""


def _name_key(first_name, last_name):
    return (" ".join(first_name.split()).casefold(), " ".join(last_name.split()).casefold())


def parse_roster(text):
    """Return (rows, problems). Rows with a problem are left out of rows."""
    text = text.lstrip("﻿")
    first_line = text.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(text), delimiter="\t" if "\t" in first_line else ",")
    try:
        lines = list(reader)
    except csv.Error as error:
        raise RosterError("I couldn't read that file as a CSV: {}".format(error))

    #compare headers loosely, so "Last Name", "LastName" and "last_name" are all fine
    def header_key(name):
        return re.sub(r"[\s_]", "", name).lower()

    header = [header_key(cell) for cell in lines[0]] if lines else []
    missing = [name for name in REQUIRED_COLUMNS if header_key(name) not in header]
    if missing:
        raise RosterError("The file is missing these columns: {}".format(", ".join(missing)))
    #look columns up by name: the file can have any others, in any order
    last_name_column, first_name_column, username_column = (
        header.index(header_key(name)) for name in REQUIRED_COLUMNS)

    rows, problems, seen = [], [], set()
    for number, line in enumerate(lines[1:], start=2):
        if not any(cell.strip() for cell in line):
            continue
        line = line + [""] * (len(header) - len(line))
        first_name = " ".join(line[first_name_column].split())
        last_name = " ".join(line[last_name_column].split())
        username = normalize_identifier(line[username_column])
        if not username or not first_name or not last_name:
            problems.append("Row {}: skipped because a name or username is blank.".format(number))
            continue
        if max(len(first_name), len(last_name), len(username)) > 100:
            problems.append("Row {}: skipped because a value is too long.".format(number))
            continue
        if username in seen:
            problems.append("Row {}: skipped because {} is already in this file.".format(number, username))
            continue
        seen.add(username)
        warning = ""
        if not is_gwid(username) and re.fullmatch(r"g?[0-9]+", username):
            warning = "Looks like a GWID with the wrong number of digits"
        rows.append({
            "first_name": first_name,
            "last_name": last_name,
            "username": username,
            "kind": "GWID" if is_gwid(username) else "Email handle",
            "warning": warning,
        })
    if not rows:
        raise RosterError("I didn't find any students in that file.")
    return rows, problems


def plan_import(course, rows):
    """Work out what importing rows would do, without changing anything."""
    entries = list(course.roster.all())
    by_username = {entry.username: entry for entry in entries}
    file_usernames = {row["username"] for row in rows}

    # students already on the roster whose username isn't in the new file
    unmatched = {}
    for entry in entries:
        if entry.username not in file_usernames:
            unmatched.setdefault(_name_key(entry.first_name, entry.last_name), []).append(entry)

    new_names = [_name_key(r["first_name"], r["last_name"]) for r in rows if r["username"] not in by_username]
    plan = {"new": [], "existing": [], "username_changes": [], "not_in_file": []}
    for row in rows:
        if row["username"] in by_username:
            plan["existing"].append((by_username[row["username"]], row))
            continue
        key = _name_key(row["first_name"], row["last_name"])
        # only offer a username change when the name is unambiguous
        if len(unmatched.get(key, [])) == 1 and new_names.count(key) == 1:
            plan["username_changes"].append((unmatched.pop(key)[0], row))
        else:
            plan["new"].append(row)
    plan["not_in_file"] = [entry for group in unmatched.values() for entry in group]
    return plan


def apply_import(course, rows, same_student_ids=()):
    """Save rows, then link earlier check-ins. Returns the counts from link_checkins.

    same_student_ids are entries whose username change was confirmed.
    """
    from django.db import transaction
    from whoishere.models import RosterEntry

    with transaction.atomic():
        plan = plan_import(course, rows)
        to_create = list(plan["new"])
        updates = list(plan["existing"])
        for entry, row in plan["username_changes"]:
            if entry.pk in same_student_ids:
                updates.append((entry, row))
            else:
                to_create.append(row)
        for entry, row in updates:
            entry.first_name = row["first_name"]
            entry.last_name = row["last_name"]
            entry.username = row["username"]
            entry.save()
        for row in to_create:
            RosterEntry.objects.create(
                course=course, first_name=row["first_name"],
                last_name=row["last_name"], username=row["username"])
        return link_checkins(course)


def link_checkins(course):
    """Match a course's unmatched check-ins to its roster, by the same rule as the check-in form.

    Returns (number linked, number still unmatched). What the student typed is kept.
    """
    from whoishere.models import Checkin

    by_username = {entry.username: entry for entry in course.roster.all()}
    checkins = Checkin.objects.filter(attendance_poll__course=course)
    taken = set(checkins.exclude(roster_entry=None).values_list("attendance_poll_id", "roster_entry_id"))
    linked = remaining = 0
    for checkin in checkins.filter(roster_entry=None).order_by("timestamp", "pk"):
        typed = {normalize_identifier(checkin.GWID), normalize_identifier(checkin.gw_email_handle)}
        matches = [by_username[username] for username in typed if username in by_username]
        #leave it for review if it's ambiguous or the student is already checked in for that poll
        if len(matches) != 1 or (checkin.attendance_poll_id, matches[0].pk) in taken:
            remaining += 1
            continue
        checkin.roster_entry = matches[0]
        checkin.save(update_fields=["roster_entry"])
        taken.add((checkin.attendance_poll_id, matches[0].pk))
        linked += 1
    return linked, remaining


def attendance_table(course):
    """Return (header, rows) with a row per student and a column per class day.

    Polls on the same day count as one class. Days when nobody checked in at all are
    left out, since the class most likely didn't use the poll.
    """
    polls = {}
    for pk, starts in course.attendancepoll_set.filter(checkin__isnull=False).values_list("pk", "starts").distinct():
        polls[pk] = starts.astimezone(CLASS_TIME_ZONE).date()
    days = sorted(set(polls.values()))

    present = {}
    for entry_id, poll_id in course.roster.filter(checkin__attendance_poll__in=polls).values_list(
            "pk", "checkin__attendance_poll"):
        present.setdefault(entry_id, set()).add(polls[poll_id])

    header = list(REQUIRED_COLUMNS) + [day.isoformat() for day in days] + ["Days Present", "Class Days"]
    rows = []
    for entry in course.roster.all():
        attended = present.get(entry.pk, set())
        rows.append([entry.last_name, entry.first_name, entry.username]
                    + [1 if day in attended else 0 for day in days] + [len(attended), len(days)])
    return header, rows


def find_matches(course, GWID, email_handle):
    """Roster entries whose username is either of the identifiers typed."""
    typed = {normalize_identifier(GWID), normalize_identifier(email_handle)} - {""}
    return list(course.roster.filter(username__in=typed))
