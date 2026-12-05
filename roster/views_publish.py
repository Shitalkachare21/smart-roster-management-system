import json

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from .engine.exports import EXPORTS, build_csv
from .engine.publishing import PublishError, publish_roster, readiness, unpublish_roster
from .models import AuditLog
from .views import _get_roster, _nav, _user


def _summarise(log):
    d = log.details or {}
    if log.action == "GENERATE":
        return (f"Version {d.get('version')}: {d.get('errors')} errors, {d.get('warnings')} warnings, "
                f"{d.get('assignments')} assignments, {d.get('locked_days_kept', 0)} locked days kept")
    if log.action == "EDIT_CELL":
        return (f"{d.get('date')}: {d.get('status_before')} to {d.get('status_after')}"
                f"{' (locked)' if d.get('locked') else ''}")
    if log.action == "CHANGE_APPLIED":
        text = d.get("summary", "")
        if d.get("fixes_applied"):
            text += " Fixes: " + " | ".join(d["fixes_applied"])
        return text
    if log.action == "PUBLISH":
        return f"{d.get('credits_created', 0)} comp-off credits created; errors accepted: {d.get('errors', 0)}"
    if log.action == "UNPUBLISH":
        return f"{d.get('credits_removed', 0)} comp-off credits removed"
    return json.dumps(d, default=str)[:300]


def publish_page(request, year, month):
    roster = _get_roster(year, month)
    ctx = _nav(year, month)
    ctx.update({"scope": "publish", "title": "Publish and export", "roster": roster})
    if roster is None:
        return render(request, "roster/no_roster.html", ctx)
    ctx["ready"] = readiness(roster)
    ctx["exports"] = [(key, label) for key, (label, _fn) in EXPORTS.items()]
    return render(request, "roster/publish.html", ctx)


@require_POST
def publish_action(request, year, month):
    roster = _get_roster(year, month)
    if roster is None:
        raise Http404("No roster for this month.")
    try:
        result = publish_roster(
            roster, user=_user(request), accept_errors=request.POST.get("accept_errors") == "yes",
        )
    except PublishError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Roster published. {result['credits_created']} comp-off credit(s) created"
            + (f"; published with {result['errors']} accepted error(s)." if result["errors"] else "."),
        )
    return redirect("publish", year=year, month=month)


@require_POST
def unpublish_action(request, year, month):
    roster = _get_roster(year, month)
    if roster is None:
        raise Http404("No roster for this month.")
    try:
        result = unpublish_roster(roster, user=_user(request))
    except PublishError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Roster returned to draft; {result['credits_removed']} credit(s) removed.")
    return redirect("publish", year=year, month=month)


@require_GET
def export_view(request, year, month, kind):
    roster = _get_roster(year, month)
    if roster is None or kind not in EXPORTS:
        raise Http404("Nothing to export.")
    _label, builder = EXPORTS[kind]
    response = HttpResponse(build_csv(builder(roster)), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="roster-{year}-{month:02d}-{kind}.csv"'
    return response


@require_GET
def audit_view(request, year, month):
    roster = _get_roster(year, month)
    ctx = _nav(year, month)
    ctx.update({"scope": "audit", "title": "Audit trail", "roster": roster})
    if roster is None:
        return render(request, "roster/no_roster.html", ctx)
    logs = AuditLog.objects.filter(roster=roster).select_related("user")[:300]
    ctx["rows"] = [{"log": log, "text": _summarise(log)} for log in logs]
    return render(request, "roster/audit.html", ctx)