from whoishere.models import Checkin, AttendancePoll, Course, RosterEntry, GWID_validator
from whoishere.roster import (RosterError, apply_import, attendance_table, find_matches, normalize_identifier,
                              parse_roster, plan_import)
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.http import HttpResponse, JsonResponse
from urllib.parse import urlencode
from whoishere.checkin_codes import code_for, is_valid_code, polls_for_code, seconds_until_next_code
from django.views import View
from django.utils.functional import cached_property
from django.views.generic.edit import CreateView
from django.views.generic import TemplateView, ListView
from django import forms
import csv
import qrcode
import qrcode.image.svg
from django.urls import reverse
from django.core.exceptions import ValidationError, ObjectDoesNotExist
from django.contrib.auth.forms import AuthenticationForm
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib.auth.decorators import login_not_required
#note we need the method_decorator to use login_not_required decorator with class based views
from django.utils.decorators import method_decorator
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.contrib.auth import login
from django.contrib import messages



#class URLForm(forms.Form):
#    URL = forms.URLField(label="URL", max_length=500)


def qr_svg(data):
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=50,
        border=4,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    return img.to_string(encoding='unicode')

def current_qr(request, poll):
    """What the QR page shows right now"""
    #use reverse to get the URL, then build the full url with domain
    URL = request.build_absolute_uri(reverse("checkin-view", args=(poll.slug,)))
    code = code_for(poll)
    home = request.build_absolute_uri(reverse("splash"))
    return {
        "URL": URL,
        "home_url": home,
        #what students type: browsers add https:// and the slash themselves
        "home_address": home.split("://", 1)[-1].rstrip("/"),
        "code": code,
        "svg": qr_svg("{}?{}".format(URL, urlencode({"code": code}))),
        "seconds_left": seconds_until_next_code(),
    }

class QRView(PermissionRequiredMixin, TemplateView):
    template_name = "whoishere/qr.html"
    permission_required = "whoishere.add_attendancepoll"

    def get_context_data(self, *args, **kwargs):
        context = super(QRView, self).get_context_data(*args, **kwargs)
        poll = get_object_or_404(AttendancePoll, slug=self.kwargs["slug"])
        context["object"] = poll
        context.update(current_qr(self.request, poll))
        return context

class QRCurrentView(PermissionRequiredMixin, View):
    """The current QR code and check-in code, which the QR page fetches as they change"""
    permission_required = "whoishere.add_attendancepoll"

    def get(self, request, slug):
        response = JsonResponse(current_qr(request, get_object_or_404(AttendancePoll, slug=slug)))
        response["Cache-Control"] = "no-store"
        return response

ALREADY_CHECKED_IN = "That student is already checked in for this attendance poll."

class CheckinModelForm(forms.ModelForm):
    """Checks a student in by matching what they type against the course roster.

    Either the GWID or the email handle is enough, because the roster only has one
    of them for each student. Names are only asked for when there's no match.
    """
    #plain CharFields so that clean_ methods can tidy up the value before it's validated
    gw_email_handle = forms.CharField(max_length=100, widget=forms.TextInput(
        attrs={'placeholder': 'part before @gwu.edu', 'autocapitalize': 'none', 'autocorrect': 'off'}))
    GWID = forms.CharField(label="GWID", max_length=30, widget=forms.TextInput(
        attrs={'placeholder': 'e.g. G12345678', 'autocorrect': 'off'}))
    #set by the "submit for review" version of the form
    review = forms.BooleanField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = Checkin
        fields = ["student_first_name", "student_last_name", "gw_email_handle", "GWID"]
        widgets = {
            'student_last_name': forms.TextInput(attrs={'placeholder': 'your last name'}),
            'student_first_name': forms.TextInput(attrs={'placeholder': 'your first name'}),
        }

    def __init__(self, *args, poll, **kwargs):
        super().__init__(*args, **kwargs)
        self.poll = poll
        self.instance.attendance_poll = poll
        self.has_roster = poll.course.roster.exists()
        #names are needed when there's no roster to get them from
        self.ask_for_names = not self.has_roster or bool(self.data.get("review"))
        self.fields["student_first_name"].required = False
        self.fields["student_last_name"].required = False

    def clean_gw_email_handle(self):
        handle = normalize_identifier(self.cleaned_data["gw_email_handle"])
        if not handle:
            raise ValidationError("Enter the part of your GW email address before @gwu.edu")
        return handle

    def clean_GWID(self):
        GWID = normalize_identifier(self.cleaned_data["GWID"])
        GWID_validator(GWID)
        return GWID

    def clean(self):
        cleaned_data = super().clean()
        if not self.poll.is_active():
            raise ValidationError("I can't check you in because this attendance poll is not currently open.")
        if "GWID" not in cleaned_data or "gw_email_handle" not in cleaned_data:
            return cleaned_data

        matches = find_matches(self.poll.course, cleaned_data["GWID"], cleaned_data["gw_email_handle"])
        if len(matches) == 1:
            entry = matches[0]
            if self.poll.checkin_set.filter(roster_entry=entry).exists():
                raise ValidationError(ALREADY_CHECKED_IN)
            self.instance.roster_entry = entry
            cleaned_data["student_first_name"] = entry.first_name
            cleaned_data["student_last_name"] = entry.last_name
            return cleaned_data

        if not self.ask_for_names:
            self.ask_for_names = True
            if matches:
                raise ValidationError("Your GWID and email handle belong to two different people on the roster. Check both for typos and try again.")
            raise ValidationError("That doesn't match the class roster. Check your GWID and email handle for typos and try again.")

        for name in ("student_first_name", "student_last_name"):
            if not cleaned_data.get(name):
                self.add_error(name, "This field is required.")
        if self.poll.checkin_set.filter(roster_entry=None, GWID=cleaned_data["GWID"]).exists():
            raise ValidationError(ALREADY_CHECKED_IN)
        return cleaned_data

def verified_redirect(request, poll):
    """Remember that this browser had a valid code for poll, and go to its check-in form"""
    request.session["verified_polls"] = request.session.get("verified_polls", [])[-9:] + [poll.pk]
    #the address doesn't have the code in it, so reloading the page doesn't need it
    return redirect("checkin-view", slug=poll.slug)

@method_decorator(login_not_required, name='dispatch')
class CheckinView(CreateView):
    model = Checkin
    success_url = "/success/"
    form_class = CheckinModelForm
    remembered_fields = ["student_last_name", "student_first_name", "GWID", "gw_email_handle"]

    @cached_property
    def poll(self):
        return get_object_or_404(AttendancePoll, slug=self.kwargs["slug"])

    def dispatch(self, request, *args, **kwargs):
        #students prove they're in the room with the code on the instructor's screen.
        #A closed poll skips this, so the form can say the poll isn't open.
        if self.poll.is_active() and self.poll.pk not in request.session.get("verified_polls", []):
            typed = request.GET.get("code")
            if typed is None or not is_valid_code(self.poll, typed):
                return render(request, "whoishere/checkin_code.html",
                              {"pollObject": self.poll, "code_error": typed is not None and
                               "That code has expired or isn't right. Scan the QR code again, or type the code that's on the screen now."})
            return verified_redirect(request, self.poll)
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "poll": self.poll}

    def get_initial(self):
        initial = super(CheckinView, self).get_initial()
        for field in self.remembered_fields:
            initial[field] = self.request.session.get(field)
        return initial

    def get_context_data(self, **kwargs):
        context = super(CheckinView, self).get_context_data(**kwargs)
        context["pollObject"] = self.poll
        return context

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            #the same student checked in twice at the same moment
            self.object = None
            form.add_error(None, ALREADY_CHECKED_IN)
            return self.form_invalid(form)

        session = self.request.session
        #don't remember details that might be a typo
        if self.object.roster_entry or not form.has_roster:
            for field in self.remembered_fields:
                session[field] = getattr(self.object, field)
        session["last_poll_participated"] = self.poll.id
        session["last_checkin"] = self.object.pk
        return redirect(self.get_success_url())

@method_decorator(login_not_required, name='dispatch')
class SuccessView(TemplateView):
    template_name = 'whoishere/success.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        checkin = Checkin.objects.filter(pk=self.request.session.get("last_checkin")).first()
        if checkin:
            context["checkin"] = checkin
            context["needs_review"] = not checkin.roster_entry and checkin.attendance_poll.course.roster.exists()
        return context

@method_decorator(login_not_required, name='dispatch')
class UndoCheckinView(View):
    """Lets someone who was matched to the wrong student take back the check-in they just made"""
    http_method_names = ["post"]

    def post(self, request):
        checkin = Checkin.objects.filter(pk=request.session.get("last_checkin")).first()
        if not checkin or not checkin.attendance_poll.is_active():
            return redirect("success")
        slug = checkin.attendance_poll.slug
        checkin.delete()
        for key in CheckinView.remembered_fields + ["last_poll_participated", "last_checkin"]:
            request.session.pop(key, None)
        return redirect("checkin-view", slug=slug)

@method_decorator(login_not_required, name='dispatch')
class SplashView(TemplateView):
    """The site's home page, where students type the code from the instructor's screen"""
    template_name = "whoishere/splash.html"

    def get(self, request, *args, **kwargs):
        typed = request.GET.get("code")
        if typed is None:
            return super().get(request, *args, **kwargs)
        polls = polls_for_code(typed)
        if len(polls) == 1:
            return verified_redirect(request, polls[0])
        if polls:
            #two open polls happen to have the same code right now
            code_error = "Two classes have that code right now. Wait for the next code and type that one."
        else:
            code_error = "That code has expired or isn't right. Type the code that's on the screen now."
        return self.render_to_response(self.get_context_data(code_error=code_error, **kwargs))

class AttendancePollList(PermissionRequiredMixin, ListView):
    template_name = "whoishere/attendancepoll_list.html"
    permission_required = "whoishere.add_attendancepoll"
    queryset = AttendancePoll.objects.all()#to be filtered in template

    def get_context_data(self, **kwargs):
        context = super(AttendancePollList, self).get_context_data()
        count = 0
        polls = AttendancePoll.objects.all()
        for poll in polls:
            if poll.is_active():
                count += 1
        context["active_poll_count"] = count
        return context

class AttendancePollForm(forms.ModelForm):
    class Meta:
        model = AttendancePoll
        fields = ["course", "starts", "expires"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["course"].queryset = Course.objects.filter(is_active=True)

class AttendancePollCreate(PermissionRequiredMixin, CreateView):
    model = AttendancePoll
    success_url = "/attendance-polls"
    permission_required = "whoishere.add_attendancepoll"
    form_class = AttendancePollForm

class CheckinList(PermissionRequiredMixin, ListView):
    template_name = "whoishere/checkin_list.html"
    permission_required = "whoishere.add_attendancepoll"
    #the queryset gets attendance poll objects, rather than checkins, to simplify grouping by attendance poll in template logic
    queryset = AttendancePoll.objects.all()

class RosterList(PermissionRequiredMixin, ListView):
    template_name = "whoishere/roster_list.html"
    permission_required = "whoishere.add_attendancepoll"

    def get_queryset(self):
        courses = Course.objects.annotate(
            student_count=Count("roster", distinct=True),
            review_count=Count("attendancepoll__checkin", distinct=True,
                               filter=Q(attendancepoll__checkin__roster_entry=None)),
        ).order_by("-year", "semester", "course_number")
        if self.show_all:
            return courses
        return courses.filter(is_active=True)

    @property
    def show_all(self):
        #old rosters and attendance exports are still reachable this way
        return "all" in self.request.GET

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["show_all"] = self.show_all
        context["review_count"] = Checkin.objects.filter(
            Exists(RosterEntry.objects.filter(course=OuterRef("attendance_poll__course"))), roster_entry=None).count()
        return context

class RosterUploadForm(forms.Form):
    file = forms.FileField(label="Roster CSV", help_text="Needs the columns Last Name, First Name and Username. Any other columns are ignored.")

    def clean_file(self):
        #the file is only ever read here, never saved to storage
        file = self.cleaned_data["file"]
        if file.size > 1024 * 1024:
            raise ValidationError("That file is too big to be a class roster.")
        data = file.read()
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return data.decode("cp1252", errors="replace")

class RosterUploadView(PermissionRequiredMixin, View):
    """Upload a roster, see what would change, then confirm"""
    template_name = "whoishere/roster_upload.html"
    permission_required = "whoishere.add_attendancepoll"

    def get(self, request, pk):
        course = get_object_or_404(Course, pk=pk)
        return render(request, self.template_name, {"course": course, "form": RosterUploadForm()})

    def post(self, request, pk):
        course = get_object_or_404(Course, pk=pk)
        confirming = "confirm" in request.POST
        if confirming:
            form, text = RosterUploadForm(), request.POST.get("csv_text", "")
        else:
            form = RosterUploadForm(request.POST, request.FILES)
            text = form.cleaned_data["file"] if form.is_valid() else None

        context = {"course": course, "form": form}
        if text is not None:
            try:
                rows, problems = parse_roster(text)
            except RosterError as error:
                context["roster_error"] = str(error)
            else:
                if confirming:
                    same_student_ids = {int(i) for i in request.POST.getlist("same_student") if i.isdecimal()}
                    linked, remaining = apply_import(course, rows, same_student_ids)
                    message = "Roster saved for {}.".format(course)
                    if linked or remaining:
                        message += " Linked {} earlier check-in{}, {} still need{} review.".format(
                            linked, "" if linked == 1 else "s", remaining, "s" if remaining == 1 else "")
                    messages.success(request, message)
                    return redirect("roster-list")
                context.update(rows=rows, problems=problems, plan=plan_import(course, rows), csv_text=text)
        return render(request, self.template_name, context)

class AttendanceExportView(PermissionRequiredMixin, View):
    """Download a course's attendance as a CSV"""
    permission_required = "whoishere.add_attendancepoll"

    def get(self, request, pk):
        course = get_object_or_404(Course, pk=pk)
        header, rows = attendance_table(course)
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="attendance-{}-{}-{}-{}.csv"'.format(
            course.subject_code, course.course_number, course.semester, course.year)
        response.write("\ufeff") #so that Excel reads accented names correctly
        writer = csv.writer(response)
        writer.writerow(header)
        writer.writerows(rows)
        return response

#apply directly to the function based login view
@login_not_required
def login_view(request):
  if request.method == "POST":
    form = AuthenticationForm(request, data=request.POST)
    if form.is_valid():
      user = form.get_user()
      login(request, user)
      urlForRedirect = request.GET.get('next')
      return redirect(urlForRedirect)
  else:
    form = AuthenticationForm()

  return render(request, "whoishere/login.html", {"form": form})