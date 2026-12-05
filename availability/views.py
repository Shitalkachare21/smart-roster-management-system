import calendar
from datetime import date
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from organization.models import Employee
from roster.models import Roster

from .forms import CompOffCreditForm, LeaveForm, RedemptionRequestForm
from .models import CompOffCredit, CompOffRedemption, Leave
from .services import (
    approve_redemption, balances, draft_rosters_for, expire_credits, months_between,
    reject_redemption, release_redemption,
)

STATUS_ACTIONS = {
    "approve": Leave.Status.APPROVED,
    "reject": Leave.Status.REJECTED,
    "pending": Leave.Status.PENDING,
}


def _impact_url(leave, year, month):
    query = urlencode({
        "change_type": "leave", "employee": leave.employee_id,
        "start_date": leave.start_date.isoformat(), "end_date": leave.end_date.isoformat(),
        "leave_type": leave.leave_type, "reason": leave.reason,
    })
    return f"{reverse('changes', args=[year, month])}?{query}"


def _notify_rosters(request, leave):
    """Approved leave never edits a roster by itself: point the manager at the impact check."""
    if leave.status != Leave.Status.APPROVED:
        return
    for roster in draft_rosters_for(leave.start_date, leave.end_date):
        messages.info(request, format_html(
            'The {} roster does not reflect this leave yet. <a href="{}">Check the impact and fix any gaps</a>.',
            f"{calendar.month_name[roster.month]} {roster.year}",
            _impact_url(leave, roster.year, roster.month),
        ))


# ---------------------------------------------------------------------------
# Leave
# ---------------------------------------------------------------------------

@require_GET
def leave_list(request):
    qs = Leave.objects.select_related("employee")
    status = request.GET.get("status", "")
    employee_id = request.GET.get("employee", "")
    month = request.GET.get("month", "")
    if status in dict(Leave.Status.choices):
        qs = qs.filter(status=status)
    if employee_id.isdigit():
        qs = qs.filter(employee_id=int(employee_id))
    if month:
        try:
            year, mon = (int(part) for part in month.split("-"))
            first = date(year, mon, 1)
            last = date(year, mon, calendar.monthrange(year, mon)[1])
            qs = qs.filter(start_date__lte=last, end_date__gte=first)
        except ValueError:
            month = ""

    drafts = {(r.year, r.month): r for r in Roster.objects.filter(status=Roster.Status.DRAFT)}
    rows = []
    for leave in qs[:300]:
        links = []
        if leave.status == Leave.Status.APPROVED:
            for year, mon in months_between(leave.start_date, leave.end_date):
                if (year, mon) in drafts:
                    links.append((f"{calendar.month_abbr[mon]} {year}", _impact_url(leave, year, mon)))
        rows.append({"leave": leave, "links": links})

    return render(request, "availability/leaves.html", {
        "rows": rows, "employees": Employee.objects.filter(is_active=True).order_by("name"),
        "statuses": Leave.Status.choices, "status": status, "employee_id": employee_id, "month": month,
    })


@require_http_methods(["GET", "POST"])
def leave_create(request):
    form = LeaveForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        leave = form.save()
        messages.success(
            request, f"Leave recorded for {leave.employee.name} ({leave.get_status_display().lower()}).",
        )
        _notify_rosters(request, leave)
        return redirect("leaves")
    return render(request, "availability/form_page.html", {
        "form": form, "title": "Record leave", "submit": "Save leave", "back": reverse("leaves"),
        "subtitle": "Approved leave is picked up by the validator and by the roster Changes page.",
    })


@require_http_methods(["GET", "POST"])
def leave_edit(request, pk):
    leave = get_object_or_404(Leave, pk=pk)
    form = LeaveForm(request.POST or None, instance=leave)
    if request.method == "POST" and form.is_valid():
        leave = form.save()
        messages.success(request, "Leave updated.")
        _notify_rosters(request, leave)
        return redirect("leaves")
    return render(request, "availability/form_page.html", {
        "form": form, "title": f"Edit leave for {leave.employee.name}", "submit": "Save changes",
        "back": reverse("leaves"),
    })


@require_POST
def leave_status(request, pk, status):
    if status not in STATUS_ACTIONS:
        raise Http404("Unknown action.")
    leave = get_object_or_404(Leave.objects.select_related("employee"), pk=pk)
    leave.status = STATUS_ACTIONS[status]
    leave.save(update_fields=["status"])
    messages.success(request, f"Leave for {leave.employee.name} is now {leave.get_status_display().lower()}.")
    _notify_rosters(request, leave)
    return redirect("leaves")


@require_POST
def leave_delete(request, pk):
    leave = get_object_or_404(Leave.objects.select_related("employee"), pk=pk)
    name = leave.employee.name
    leave.delete()
    messages.success(request, f"Leave for {name} deleted.")
    return redirect("leaves")


# ---------------------------------------------------------------------------
# Comp-off
# ---------------------------------------------------------------------------

@require_GET
def compoff_overview(request):
    expire_credits()
    status = request.GET.get("status", "")
    employee_id = request.GET.get("employee", "")
    credits = CompOffCredit.objects.select_related("employee")
    if status in dict(CompOffCredit.Status.choices):
        credits = credits.filter(status=status)
    if employee_id.isdigit():
        credits = credits.filter(employee_id=int(employee_id))
    redemptions = CompOffRedemption.objects.select_related("employee", "credit")
    if employee_id.isdigit():
        redemptions = redemptions.filter(employee_id=int(employee_id))
    return render(request, "availability/compoff.html", {
        "balances": balances(),
        "credits": credits[:200],
        "redemptions": redemptions[:100],
        "employees": Employee.objects.filter(is_active=True).order_by("name"),
        "statuses": CompOffCredit.Status.choices,
        "status": status, "employee_id": employee_id,
    })


@require_http_methods(["GET", "POST"])
def credit_create(request):
    form = CompOffCreditForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        credit = form.save()
        messages.success(request, f"Added {credit.credit_value} comp-off credit for {credit.employee.name}.")
        return redirect("compoff")
    return render(request, "availability/form_page.html", {
        "form": form, "title": "Add comp-off credit", "submit": "Add credit", "back": reverse("compoff"),
        "subtitle": "Use this for opening balances or credits agreed outside the roster. "
                    "Credits from working a roster are created automatically when it is published.",
    })


@require_POST
def credit_cancel(request, pk):
    credit = get_object_or_404(CompOffCredit.objects.select_related("employee"), pk=pk)
    if credit.status != CompOffCredit.Status.AVAILABLE:
        messages.error(request, "Only available credits can be cancelled.")
    else:
        credit.status = CompOffCredit.Status.CANCELLED
        credit.save(update_fields=["status"])
        messages.success(request, f"Credit for {credit.employee.name} cancelled.")
    return redirect("compoff")


@require_http_methods(["GET", "POST"])
def redemption_create(request):
    form = RedemptionRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        redemption = form.save()
        messages.success(request, f"Comp-off requested for {redemption.employee.name} on {redemption.date:%d %b %Y}.")
        return redirect("compoff")
    return render(request, "availability/form_page.html", {
        "form": form, "title": "Request a comp-off day", "submit": "Request comp-off",
        "back": reverse("compoff"),
        "subtitle": "A credit is only consumed when the request is approved.",
    })


@require_POST
def redemption_action(request, pk, action):
    redemption = get_object_or_404(CompOffRedemption.objects.select_related("employee", "credit"), pk=pk)
    if action == "approve":
        try:
            approve_redemption(redemption)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("compoff")
        messages.success(request, f"Comp-off approved for {redemption.employee.name} on {redemption.date:%d %b %Y}.")
        roster = Roster.objects.filter(
            year=redemption.date.year, month=redemption.date.month, status=Roster.Status.DRAFT,
        ).first()
        if roster:
            messages.info(request, format_html(
                'The {} roster may still show {} as working that day. <a href="{}">Open their calendar</a> '
                "and set the day to Comp-off.",
                f"{calendar.month_name[roster.month]} {roster.year}", redemption.employee.name,
                reverse("employee", args=[roster.year, roster.month, redemption.employee_id]),
            ))
    elif action == "reject":
        reject_redemption(redemption)
        messages.success(request, "Comp-off request rejected.")
    elif action == "cancel":
        release_redemption(redemption)
        redemption.delete()
        messages.success(request, "Comp-off request removed and any credit returned.")
    else:
        raise Http404("Unknown action.")
    return redirect("compoff")