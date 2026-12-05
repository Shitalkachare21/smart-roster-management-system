from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from organization.models import BrandProcess, Employee

from .engine.changes import ChangeError, analyze_change, apply_change, parse_change
from .models import AuditLog
from .views import _get_roster, _nav, _user

WEEKDAYS = [(0, "Monday"), (1, "Tuesday"), (2, "Wednesday"), (3, "Thursday"),
            (4, "Friday"), (5, "Saturday"), (6, "Sunday")]

PREFILL_KEYS = (
    "change_type", "employee", "start_date", "end_date", "leave_type", "reason",
    "bp", "scope", "weekday", "on_date", "min_coverage", "note",
)

def _form_context(roster):
    return {
        "employees": Employee.objects.filter(is_active=True).order_by("name"),
        "bps": BrandProcess.objects.filter(is_active=True, brand__is_active=True)
        .select_related("brand", "process").order_by("brand__name", "process__name"),
        "weekdays": WEEKDAYS,
        "recent_changes": AuditLog.objects.filter(roster=roster, action="CHANGE_APPLIED")[:10],
    }


@require_http_methods(["GET", "POST"])
def changes_view(request, year, month):
    roster = _get_roster(year, month)
    ctx = _nav(year, month)
    ctx.update({"scope": "changes", "title": "Changes", "roster": roster})
    if roster is None:
        return render(request, "roster/no_roster.html", ctx)

    ctx.update(_form_context(roster))
    if request.method == "POST":
        form = request.POST.dict()
        ctx["form"] = form
        try:
            change = parse_change(roster, form)
            ctx["analysis"] = analyze_change(roster, change)
        except ChangeError as exc:
            messages.error(request, str(exc))
    else:
        form = {"change_type": "leave"}
        form.update({key: value for key, value in request.GET.items() if key in PREFILL_KEYS})
        ctx["form"] = form
    return render(request, "roster/changes.html", ctx)


@require_POST
def changes_apply(request, year, month):
    roster = _get_roster(year, month)
    if roster is None:
        raise Http404("No roster for this month.")
    form = request.POST.dict()
    try:
        change = parse_change(roster, form)
        result = apply_change(
            roster, change, form.get("mode", "flag"), request.POST.getlist("fix"), user=_user(request),
        )
    except (ChangeError, ValueError) as exc:
        messages.error(request, str(exc))
        return redirect("changes", year=year, month=month)
    messages.success(request, result["message"])
    return redirect("company", year=year, month=month)