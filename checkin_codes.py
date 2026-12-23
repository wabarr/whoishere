"""Short check-in codes that change every few seconds.

The QR code on the instructor's screen carries the current code, and students can
also type it. A code forwarded to someone outside the room is soon out of date.
Codes are worked out from the poll and the time, so nothing is stored.
"""
import time

from django.utils.crypto import constant_time_compare, salted_hmac

#seconds each code is shown for. The previous code is also accepted,
#so students have between one and two periods to use a code.
CODE_PERIOD = 15
CODE_LENGTH = 4
#no 0/O or 1/I, which are easy to mix up when typing
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def current_step():
    return int(time.time() // CODE_PERIOD)


def seconds_until_next_code():
    return CODE_PERIOD - time.time() % CODE_PERIOD


def code_for(poll, step=None):
    if step is None:
        step = current_step()
    digest = salted_hmac("whoishere.checkin-code", "{}:{}".format(poll.pk, step)).digest()
    #32 divides 256, so every character is equally likely
    return "".join(ALPHABET[byte % len(ALPHABET)] for byte in digest[:CODE_LENGTH])


def normalize_code(typed):
    return "".join((typed or "").split()).upper()


def polls_for_code(typed):
    """The open polls whose current or previous code is the one typed"""
    from django.utils.timezone import now
    from whoishere.models import AttendancePoll

    return [poll for poll in AttendancePoll.objects.filter(starts__lt=now(), expires__gt=now())
            if is_valid_code(poll, typed)]


def is_valid_code(poll, typed):
    typed = normalize_code(typed)
    if len(typed) != CODE_LENGTH:
        return False
    step = current_step()
    #check both without stopping early, so timing doesn't hint at which one matched
    matches = [constant_time_compare(typed, code_for(poll, s)) for s in (step, step - 1)]
    return any(matches)
