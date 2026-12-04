import calendar
import json
from collections import defaultdict
from datetime import date

from django.contrib import messages
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from availability.models import CompOffCredit, CompOffRedemption, Leave
from organization.models import Brand, BrandProcess, Employee, Pod, Process, ProcessAllocation
from rules.models import Holiday

from .engine.demand import build_demand, load_planning_data
from .engine.editing import EditError, build_cell_info, parse_edit, preview_edit, save_edit
from .engine.generator import generate_roster
from .models import Issue, Roster, RosterAssignment, RosterEntry

CORE_ROLES = [ProcessAllocation.Role.PRIMARY, ProcessAllocation.Role.SHARED]
SEVERITY_RANK = {"ERROR": 0, "WARNING": 1, "INFO": 2}

STATUS_META = {
    "WORK": ("W", "st-work", "Working"),
    "WEEKOFF": ("O", "st-weekoff", "Weekly off"),
    "HOLIDAY": ("H", "st-holiday", "Public holiday"),
    "LEAVE": ("L", "st-leave", "Leave"),
    "COMPOFF": ("C", "st-compoff", "Comp-off"),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_roster(year, month):
    if not (1 <= month <= 12 and 1900 <= year <= 2200):
        raise Http404("Invalid month.")
    return Roster.objects.filter(year=year, month=month).first()


def _nav(year, month):
    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)
    return {
        "year": year,
        "month": month,
        "month_name": calendar.month_name[month],
        "prev": {"year": prev_y, "month": prev_m},
        "next": {"year": next_y, "month": next_m},
        "nav_pods": Pod.objects.all(),
        "nav_brands": Brand.objects.filter(is_active=True),
        "nav_processes": Process.objects.all(),
        "nav_employees": Employee.objects.filter(is_active=True).order_by("name"),
    }


def _user(request):
    return request.user if request.user.is_authenticated else None


def _load_cells(roster):
    entries = {(e.employee_id, e.date): e for e in RosterEntry.objects.filter(roster=roster)}
    by_emp_day = defaultdict(list)
    by_bp_day = defaultdict(list)
    qs = RosterAssignment.objects.filter(roster=roster).select_related(
        "employee", "shift", "brand_process__brand", "brand_process__process",
    )
    for a in qs:
        by_emp_day[(a.employee_id, a.date)].append(a)
        by_bp_day[(a.brand_process_id, a.date)].append(a)
    return entries, by_emp_day, by_bp_day


def _issue_cell_map(roster):
    rank = {"ERROR": 2, "WARNING": 1}
    out = {}
    rows = Issue.objects.filter(
        roster=roster, employee__isnull=False, date__isnull=False,
        severity__in=["ERROR", "WARNING"],
    ).values_list("employee_id", "date", "severity")
    for emp_id, d, severity in rows:
        key = (emp_id, d)
        if key not in out or rank[severity] > rank[out[key]]:
            out[key] = severity
    return {key: value.lower() for key, value in out.items()}


def _headers(data):
    names = dict(
        Holiday.objects.filter(date__range=(data.dates[0], data.dates[-1])).values_list("date", "name")
    )
    return [
        {
            "iso": d.isoformat(), "day": d.day, "wd": d.strftime("%a")[:2],
            "is_sun": d.weekday() == 6, "holiday": names.get(d, ""),
        }
        for d in data.dates
    ]


def _cell(d, entry, items, issue):
    status = entry.status if entry else None
    code, css, label = STATUS_META.get(status, ("?", "st-missing", "No entry"))
    lines = [label]
    assignments = []
    for a in items:
        tag = " (backup)" if a.source == "BACKUP" else " (manual)" if a.source == "MANUAL" else ""
        lines.append(f"{a.brand_process} - {a.shift.name}{tag}")
        assignments.append({"text": str(a.brand_process), "shift": a.shift.name, "source": a.source})
    if entry and entry.is_locked:
        lines.append("Locked")
    return {
        "date": d, "iso": d.isoformat(), "day": d.day,
        "status": status or "", "label": label, "code": code, "css": css,
        "tip": " | ".join(lines), "issue": issue,
        "manual": bool(entry and entry.is_manual),
        "locked": bool(entry and entry.is_locked),
        "backup": any(a.source == "BACKUP" for a in items),
        "assignments": assignments,
    }


def _employee_rows(data, employees, entries, by_emp_day, issue_map):
    rows = []
    for emp in employees:
        cells, work, off, other = [], 0, 0, 0
        for d in data.dates:
            cell = _cell(d, entries.get((emp.id, d)), by_emp_day.get((emp.id, d), []),
                         issue_map.get((emp.id, d), ""))
            cells.append(cell)
            if cell["status"] == "WORK":
                work += 1
            elif cell["status"] == "WEEKOFF":
                off += 1
            else:
                other += 1
        rows.append({"employee": emp, "cells": cells, "work": work, "off": off, "other": other})
    return rows


def _coverage_rows(data, bps, by_bp_day):
    meta = {pk: (brand_id, process_id)
            for pk, brand_id, process_id in BrandProcess.objects.values_list("id", "brand_id", "process_id")}
    rows = []
    for bp in bps:
        cells, short = [], 0
        for d in data.dates:
            iso = d.isoformat()
            label_date = d.strftime("%a %d %b")
            if not bp.operates_on(d, data.holidays):
                cells.append({"iso": iso, "css": "cov-closed", "text": "",
                              "tip": f"{bp.label} on {label_date}: closed"})
                continue
            required = bp.required_on(d, data.holidays)
            people = by_bp_day.get((bp.id, d), [])
            count = len({a.employee_id for a in people})
            if count < required:
                short += 1
            if required == 0 or count >= required:
                css = "cov-ok"
            elif count == 0:
                css = "cov-none"
            else:
                css = "cov-low"
            names = ", ".join(
                a.employee.name + (" (backup)" if a.source == "BACKUP" else "") for a in people
            ) or "nobody"
            cells.append({
                "iso": iso, "css": css, "text": str(count),
                "tip": f"{bp.label} on {label_date}: {count} of {required} - {names}",
            })
        brand_id, process_id = meta.get(bp.id, (None, None))
        rows.append({"bp": bp, "brand_id": brand_id, "process_id": process_id,
                     "cells": cells, "short_days": short})
    return rows


def _issues_panel(roster, emp_ids=None, bp_ids=None, limit=12):
    qs = Issue.objects.filter(roster=roster)
    if emp_ids is not None or bp_ids is not None:
        cond = Q()
        if emp_ids is not None:
            cond |= Q(employee_id__in=list(emp_ids))
        if bp_ids is not None:
            cond |= Q(brand_process_id__in=list(bp_ids))
        qs = qs.filter(cond)
    counts = {row["severity"]: row["n"] for row in qs.values("severity").annotate(n=Count("id"))}
    top = list(qs.filter(severity="ERROR")[:limit])
    if len(top) < limit:
        top += list(qs.filter(severity="WARNING")[: limit - len(top)])
    return {
        "errors": counts.get("ERROR", 0), "warnings": counts.get("WARNING", 0),
        "infos": counts.get("INFO", 0), "top": top,
    }


def _coverage_stats(roster, data):
    covered = defaultdict(set)
    for bp_id, d, emp_id in RosterAssignment.objects.filter(roster=roster).values_list(
        "brand_process_id", "date", "employee_id",
    ):
        covered[(bp_id, d)].add(emp_id)
    required_days = met = 0
    for key, required in build_demand(data).items():
        if required == 0:
            continue
        required_days += 1
        if len(covered.get(key, ())) >= required:
            met += 1
    percent = round(100 * met / required_days, 1) if required_days else 100
    return {"required_days": required_days, "met_days": met,
            "short_days": required_days - met, "percent": percent}


def _scoped_page(request, year, month, scope, title, subtitle, employees_fn, bp_ids):
    roster = _get_roster(year, month)
    ctx = _nav(year, month)
    ctx.update({"scope": scope, "title": title, "subtitle": subtitle, "roster": roster})
    if roster is None:
        return render(request, "roster/no_roster.html", ctx)

    data = load_planning_data(year, month)
    entries, by_emp_day, by_bp_day = _load_cells(roster)
    employees = list(employees_fn(roster))
    wanted_ids = set(data.bps) if bp_ids is None else set(bp_ids)
    bps = sorted((data.bps[i] for i in wanted_ids if i in data.bps), key=lambda b: b.label)

    ctx.update({
        "headers": _headers(data),
        "emp_rows": _employee_rows(data, employees, entries, by_emp_day, _issue_cell_map(roster)),
        "cov_rows": _coverage_rows(data, bps, by_bp_day),
        "panel": _issues_panel(
            roster,
            emp_ids=None if scope == "company" else [e.id for e in employees],
            bp_ids=None if scope == "company" else [b.id for b in bps],
        ),
    })
    return render(request, "roster/grid.html", ctx)


# ---------------------------------------------------------------------------
# Dashboard and generation
# ---------------------------------------------------------------------------

def home(request):
    today = timezone.localdate()
    try:
        year = int(request.GET["year"])
        month = int(request.GET["month"])
        if not 1 <= month <= 12:
            raise ValueError
    except (KeyError, ValueError):
        latest = Roster.objects.order_by("-year", "-month").first()
        year, month = (latest.year, latest.month) if latest else (today.year, today.month)

    roster = Roster.objects.filter(year=year, month=month).first()
    ctx = _nav(year, month)
    ctx.update({
        "roster": roster,
        "months": [(i, calendar.month_name[i]) for i in range(1, 13)],
        "years": sorted(set(range(today.year - 1, today.year + 3)) | {year}),
        "rosters": Roster.objects.annotate(
            n_errors=Count("issues", filter=Q(issues__severity="ERROR")),
            n_warnings=Count("issues", filter=Q(issues__severity="WARNING")),
        ),
    })
    if roster:
        data = load_planning_data(year, month)
        ctx.update({
            "stats": _coverage_stats(roster, data),
            "panel": _issues_panel(roster),
            "entry_count": RosterEntry.objects.filter(roster=roster).count(),
            "assignment_count": RosterAssignment.objects.filter(roster=roster).count(),
            "backup_count": RosterAssignment.objects.filter(roster=roster, source="BACKUP").count(),
        })
    return render(request, "roster/dashboard.html", ctx)


@require_POST
def generate_view(request, year, month):
    _get_roster(year, month)   # validates the month
    back = f"{reverse('home')}?year={year}&month={month}"
    exists = Roster.objects.filter(year=year, month=month).exists()
    if exists and request.POST.get("confirm") != "yes":
        messages.error(request, "Tick the confirmation box before regenerating an existing roster.")
        return redirect(back)
    try:
        summary = generate_roster(year, month, user=_user(request))
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    messages.success(
        request,
        f"Roster generated (version {summary.roster.version}): {summary.errors} errors, "
        f"{summary.warnings} warnings, {summary.infos} info.",
    )
    return redirect("company", year=year, month=month)


# ---------------------------------------------------------------------------
# Roster views
# ---------------------------------------------------------------------------

def company_view(request, year, month):
    return _scoped_page(
        request, year, month, "company", "Company roster", "All pods, brands and processes",
        lambda roster: Employee.objects.filter(is_active=True).select_related("pod").order_by("pod__name", "code"),
        None,
    )


def pod_view(request, year, month, pod_id):
    pod = get_object_or_404(Pod, pk=pod_id)
    bp_ids = set(
        ProcessAllocation.objects.filter(role__in=CORE_ROLES, employee__pod=pod)
        .values_list("brand_process_id", flat=True)
    )
    lead = pod.lead.name if pod.lead else "not set"
    return _scoped_page(
        request, year, month, "pod", pod.name, f"Pod lead: {lead}",
        lambda roster: Employee.objects.filter(is_active=True, pod=pod).select_related("pod").order_by("code"),
        bp_ids,
    )


def brand_view(request, year, month, brand_id):
    brand = get_object_or_404(Brand, pk=brand_id)
    bps = BrandProcess.objects.filter(brand=brand).select_related("process")
    bp_ids = {bp.id for bp in bps}
    processes = ", ".join(bp.process.name for bp in bps)

    def employees(roster):
        ids = set(ProcessAllocation.objects.filter(
            brand_process__brand=brand, role__in=CORE_ROLES,
        ).values_list("employee_id", flat=True))
        ids |= set(RosterAssignment.objects.filter(
            roster=roster, brand_process__brand=brand,
        ).values_list("employee_id", flat=True))
        return Employee.objects.filter(pk__in=ids, is_active=True).select_related("pod").order_by("name")

    return _scoped_page(request, year, month, "brand", brand.name, f"Processes: {processes}",
                        employees, bp_ids)


def process_view(request, year, month, process_id):
    process = get_object_or_404(Process, pk=process_id)
    bp_ids = set(BrandProcess.objects.filter(process=process).values_list("id", flat=True))

    def employees(roster):
        ids = set(ProcessAllocation.objects.filter(
            brand_process__process=process, role__in=CORE_ROLES,
        ).values_list("employee_id", flat=True))
        ids |= set(RosterAssignment.objects.filter(
            roster=roster, brand_process__process=process,
        ).values_list("employee_id", flat=True))
        return Employee.objects.filter(pk__in=ids, is_active=True).select_related("pod").order_by("name")

    return _scoped_page(request, year, month, "process", process.name,
                        f"{len(bp_ids)} brands run this process", employees, bp_ids)


def employee_view(request, year, month, employee_id):
    employee = get_object_or_404(Employee.objects.select_related("pod"), pk=employee_id)
    roster = _get_roster(year, month)
    ctx = _nav(year, month)
    ctx.update({"scope": "employee", "title": employee.name, "roster": roster, "employee": employee})
    if roster is None:
        return render(request, "roster/no_roster.html", ctx)

    data = load_planning_data(year, month)
    first, last = data.dates[0], data.dates[-1]
    entries = {e.date: e for e in RosterEntry.objects.filter(roster=roster, employee=employee)}
    by_day = defaultdict(list)
    for a in RosterAssignment.objects.filter(roster=roster, employee=employee).select_related(
        "shift", "brand_process__brand", "brand_process__process",
    ):
        by_day[a.date].append(a)
    issue_map = {
        (employee.id, d): sev for (emp_id, d), sev in _issue_cell_map(roster).items() if emp_id == employee.id
    }
    holiday_names = dict(Holiday.objects.filter(date__range=(first, last)).values_list("date", "name"))

    weeks, counts = [], defaultdict(int)
    for week in calendar.Calendar(firstweekday=0).monthdatescalendar(year, month):
        row = []
        for d in week:
            if d.month != month:
                row.append(None)
                continue
            cell = _cell(d, entries.get(d), by_day.get(d, []), issue_map.get((employee.id, d), ""))
            cell["holiday"] = holiday_names.get(d, "")
            counts[cell["status"]] += 1
            row.append(cell)
        weeks.append(row)

    credits = list(CompOffCredit.objects.filter(employee=employee).order_by("expires_on"))
    balance = sum(
        (c.credit_value for c in credits if c.status == "AVAILABLE" and c.expires_on >= first), 0,
    )
    ctx.update({
        "weekday_names": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "weeks": weeks,
        "stats": {
            "work": counts["WORK"], "weekoff": counts["WEEKOFF"], "holiday": counts["HOLIDAY"],
            "leave": counts["LEAVE"], "compoff": counts["COMPOFF"],
            "backup_days": sum(1 for items in by_day.values() if any(a.source == "BACKUP" for a in items)),
        },
        "allocations": ProcessAllocation.objects.filter(employee=employee).select_related(
            "brand_process__brand", "brand_process__process",
        ).order_by("role", "priority"),
        "leaves": Leave.objects.filter(employee=employee, start_date__lte=last, end_date__gte=first),
        "redemptions": CompOffRedemption.objects.filter(employee=employee, date__range=(first, last)),
        "credits": credits,
        "balance": balance,
        "issues": Issue.objects.filter(roster=roster, employee=employee),
    })
    return render(request, "roster/employee.html", ctx)


def issues_view(request, year, month):
    roster = _get_roster(year, month)
    ctx = _nav(year, month)
    ctx.update({"scope": "issues", "title": "Issues", "roster": roster})
    if roster is None:
        return render(request, "roster/no_roster.html", ctx)

    base = Issue.objects.filter(roster=roster)
    qs = base.select_related("employee", "brand_process__brand", "brand_process__process")
    severity = request.GET.get("severity", "")
    issue_type = request.GET.get("type", "")
    employee_id = request.GET.get("employee", "")
    if severity in SEVERITY_RANK:
        qs = qs.filter(severity=severity)
    if issue_type:
        qs = qs.filter(issue_type=issue_type)
    if employee_id.isdigit():
        qs = qs.filter(employee_id=int(employee_id))

    items = sorted(qs, key=lambda i: (SEVERITY_RANK.get(i.severity, 9), i.date or date.min, i.issue_type))
    ctx.update({
        "issues": items[:500],
        "total": len(items),
        "severity": severity,
        "issue_type": issue_type,
        "employee_id": employee_id,
        "type_counts": base.values("issue_type", "severity").annotate(n=Count("id")).order_by("severity", "issue_type"),
        "type_names": base.values_list("issue_type", flat=True).distinct().order_by("issue_type"),
        "employees": Employee.objects.filter(is_active=True).order_by("name"),
    })
    return render(request, "roster/issues.html", ctx)


# ---------------------------------------------------------------------------
# Manual editing (JSON endpoints used by static/js/app.js)
# ---------------------------------------------------------------------------

def _json_error(message, status=400):
    return JsonResponse({"ok": False, "error": message}, status=status)


def _roster_for_edit(year, month):
    if not (1 <= month <= 12 and 1900 <= year <= 2200):
        return None
    return Roster.objects.filter(year=year, month=month).first()


@require_GET
def edit_cell(request, year, month):
    roster = _roster_for_edit(year, month)
    if roster is None:
        return _json_error("No roster exists for this month.", 404)
    try:
        info = build_cell_info(
            roster, int(request.GET["employee"]), date.fromisoformat(request.GET["date"]),
        )
    except (KeyError, ValueError):
        return _json_error("An employee and a valid date are required.")
    except EditError as exc:
        return _json_error(str(exc))
    return JsonResponse({"ok": True, **info})


@require_POST
def edit_preview(request, year, month):
    roster = _roster_for_edit(year, month)
    if roster is None:
        return _json_error("No roster exists for this month.", 404)
    try:
        edit = parse_edit(roster, json.loads(request.body))
        result = preview_edit(roster, edit)
    except (ValueError, EditError) as exc:
        return _json_error(str(exc))
    return JsonResponse({"ok": True, **result})


@require_POST
def edit_apply(request, year, month):
    roster = _roster_for_edit(year, month)
    if roster is None:
        return _json_error("No roster exists for this month.", 404)
    try:
        payload = json.loads(request.body)
        edit = parse_edit(roster, payload)
        result = preview_edit(roster, edit)
    except (ValueError, EditError) as exc:
        return _json_error(str(exc))

    if result["new_errors"] and not payload.get("force"):
        return JsonResponse({"ok": False, "needs_confirmation": True, **result}, status=409)

    findings = save_edit(roster, edit, user=_user(request))
    return JsonResponse({
        "ok": True, "saved": True,
        "errors": sum(1 for f in findings if str(f.severity) == "ERROR"),
        "warnings": sum(1 for f in findings if str(f.severity) == "WARNING"),
    })