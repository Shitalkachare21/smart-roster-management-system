import csv
from collections import defaultdict
from datetime import date
from io import StringIO

from organization.models import Employee
from roster.models import Issue, RosterAssignment, RosterEntry

from .demand import load_planning_data, month_dates

CODES = {"WORK": "W", "WEEKOFF": "O", "HOLIDAY": "H", "LEAVE": "L", "COMPOFF": "C"}
SEVERITY_RANK = {"ERROR": 0, "WARNING": 1, "INFO": 2}


def roster_grid(roster):
    dates = month_dates(roster.year, roster.month)
    entries = {(e.employee_id, e.date): e.status for e in RosterEntry.objects.filter(roster=roster)}
    rows = [
        ["Code", "Employee", "Pod"] + [f"{d.day} {d.strftime('%a')}" for d in dates]
        + ["Working days", "Weekly offs"]
    ]
    employees = Employee.objects.filter(is_active=True).select_related("pod").order_by("pod__name", "code")
    for emp in employees:
        statuses = [entries.get((emp.id, d), "") for d in dates]
        rows.append(
            [emp.code, emp.name, emp.pod.name if emp.pod else ""]
            + [CODES.get(s, "") for s in statuses]
            + [statuses.count("WORK"), statuses.count("WEEKOFF")]
        )
    return rows


def assignments(roster):
    rows = [[
        "Date", "Weekday", "Employee code", "Employee", "Pod", "Brand", "Process",
        "Shift", "Shift start", "Shift end", "Source",
    ]]
    qs = RosterAssignment.objects.filter(roster=roster).select_related(
        "employee__pod", "shift", "brand_process__brand", "brand_process__process",
    ).order_by("date", "brand_process__brand__name", "brand_process__process__name", "employee__name")
    for a in qs:
        rows.append([
            a.date.isoformat(), a.date.strftime("%a"), a.employee.code, a.employee.name,
            a.employee.pod.name if a.employee.pod else "", a.brand_process.brand.name,
            a.brand_process.process.name, a.shift.name, a.shift.start_time.strftime("%H:%M"),
            a.shift.end_time.strftime("%H:%M"), a.get_source_display(),
        ])
    return rows


def coverage(roster):
    data = load_planning_data(roster.year, roster.month)
    names = defaultdict(list)
    for a in RosterAssignment.objects.filter(roster=roster).select_related("employee"):
        names[(a.brand_process_id, a.date)].append(
            a.employee.name + (" (backup)" if a.source == "BACKUP" else "")
        )
    rows = [["Date", "Weekday", "Brand", "Process", "Required", "Assigned", "Status", "Assigned employees"]]
    bps = sorted(data.bps.values(), key=lambda b: b.label)
    for d in data.dates:
        for bp in bps:
            if not bp.operates_on(d, data.holidays):
                continue
            required = bp.required_on(d, data.holidays)
            people = names.get((bp.id, d), [])
            rows.append([
                d.isoformat(), d.strftime("%a"), bp.brand, bp.process, required, len(people),
                "OK" if len(people) >= required else "SHORT", "; ".join(people),
            ])
    return rows


def issues(roster):
    rows = [["Severity", "Type", "Date", "Employee", "Brand - process", "Message", "Suggestion"]]
    qs = Issue.objects.filter(roster=roster).select_related(
        "employee", "brand_process__brand", "brand_process__process",
    )
    for i in sorted(qs, key=lambda i: (SEVERITY_RANK.get(i.severity, 9), i.date or date.min, i.issue_type)):
        rows.append([
            i.severity, i.issue_type, i.date.isoformat() if i.date else "",
            i.employee.name if i.employee else "",
            str(i.brand_process) if i.brand_process else "", i.message, i.suggestion,
        ])
    return rows


EXPORTS = {
    "roster": ("Roster grid (one row per employee)", roster_grid),
    "assignments": ("Daily assignments (who covers what, in which shift)", assignments),
    "coverage": ("Daily coverage per brand-process", coverage),
    "issues": ("Validation issues", issues),
}


def build_csv(rows):
    """CSV text with a byte-order mark so Excel opens it correctly."""
    buffer = StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return "\ufeff" + buffer.getvalue()