from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from roster.models import Issue, RosterEntry

from .compoff import compute_credit, usable_credits
from .demand import Role, build_demand, load_planning_data
from .state import load_roster_state

ERROR = Issue.Severity.ERROR
WARNING = Issue.Severity.WARNING
INFO = Issue.Severity.INFO
SEVERITY_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

WORK = RosterEntry.Status.WORK
WEEKOFF = RosterEntry.Status.WEEKOFF
COMPOFF = RosterEntry.Status.COMPOFF

CORE_ROLES = (Role.PRIMARY, Role.SHARED)

STATUS_TEXT = {
    "WEEKOFF": "on weekly off",
    "LEAVE": "on approved leave",
    "HOLIDAY": "on a public holiday",
    "COMPOFF": "on comp-off",
    "WORK": "working but not assigned to it",
}


@dataclass
class Finding:
    severity: str
    issue_type: str
    message: str
    suggestion: str = ""
    date: Optional[date] = None
    bp_id: Optional[int] = None
    employee_id: Optional[int] = None


@dataclass
class ValidationConfig:
    max_brands_per_day: int = 3


# ---------- helpers ----------

def _fmt(d):
    return d.strftime("%a %d %b %Y")


def _name(data, employee_id):
    emp = data.employees.get(employee_id)
    return emp.name if emp else f"Employee #{employee_id}"


def _minutes(t):
    return t.hour * 60 + t.minute


def shifts_overlap(shift_a, shift_b):
    """Do two (start, end) shifts overlap? A shift ending at or before its start runs overnight."""
    a_start, a_end = _minutes(shift_a[0]), _minutes(shift_a[1])
    b_start, b_end = _minutes(shift_b[0]), _minutes(shift_b[1])
    if a_end <= a_start:
        a_end += 24 * 60
    if b_end <= b_start:
        b_end += 24 * 60
    return a_start < b_end and b_start < a_end


# ---------- individual checks ----------

def _check_missing_entries(data, state):
    out = []
    for emp in data.employees.values():
        for d in data.dates:
            if (emp.id, d) not in state.entries:
                out.append(Finding(
                    ERROR, "MISSING_ENTRY",
                    f"{emp.name} has no roster status on {_fmt(d)}.",
                    "Regenerate the roster or set a status manually.",
                    d, None, emp.id,
                ))
    return out


def _check_leave_and_compoff(data, state):
    out = []
    first, last = data.dates[0], data.dates[-1]

    for lv in data.leaves:
        d = max(lv.start, first)
        while d <= min(lv.end, last):
            if state.entries.get((lv.employee_id, d)) == WORK:
                out.append(Finding(
                    ERROR, "WORKING_ON_LEAVE",
                    f"{_name(data, lv.employee_id)} is scheduled to work on {_fmt(d)} "
                    f"but has approved leave.",
                    "Set the day to Leave, then re-check coverage.",
                    d, None, lv.employee_id,
                ))
            d += timedelta(days=1)

    used_ids = {r.credit_id for r in data.redemptions if r.credit_id}
    redeemed_days = {(r.employee_id, r.date) for r in data.redemptions}
    claims = []  # (date, employee_id, kind)

    for r in data.redemptions:
        name = _name(data, r.employee_id)
        if state.entries.get((r.employee_id, r.date)) == WORK:
            out.append(Finding(
                ERROR, "WORKING_ON_COMPOFF_DAY",
                f"{name} has an approved comp-off on {_fmt(r.date)} but is scheduled to work.",
                "Set the day to Comp-off, then re-check coverage.",
                r.date, None, r.employee_id,
            ))
        if r.credit_id:
            credit = next(
                (c for c in data.credits.get(r.employee_id, []) if c.id == r.credit_id), None,
            )
            if credit is None or credit.expires_on < r.date or credit.status in ("EXPIRED", "CANCELLED"):
                out.append(Finding(
                    ERROR, "COMPOFF_CREDIT_INVALID",
                    f"{name}'s comp-off on {_fmt(r.date)} uses a credit that is expired or cancelled.",
                    "Choose a different credit or cancel the comp-off.",
                    r.date, None, r.employee_id,
                ))
        else:
            claims.append((r.date, r.employee_id, "REDEMPTION"))

    for (emp_id, d), status in state.entries.items():
        if status == COMPOFF and (emp_id, d) not in redeemed_days:
            claims.append((d, emp_id, "ENTRY"))

    for d, emp_id, kind in sorted(claims):
        name = _name(data, emp_id)
        candidates = [
            c for c in usable_credits(data.credits.get(emp_id, []), d)
            if c.id not in used_ids
        ]
        if not candidates:
            out.append(Finding(
                ERROR, "COMPOFF_NO_CREDIT",
                f"{name} is on comp-off on {_fmt(d)} but has no available comp-off credit.",
                "Change the day to a different type of off, or add a credit first.",
                d, None, emp_id,
            ))
        else:
            used_ids.add(candidates[0].id)
            if kind == "ENTRY":
                out.append(Finding(
                    INFO, "COMPOFF_NOT_RECORDED",
                    f"{name}'s comp-off on {_fmt(d)} is not yet recorded as a redemption.",
                    "Approve a comp-off redemption so the credit is consumed.",
                    d, None, emp_id,
                ))
    return out


def _check_coverage(data, state):
    out = []
    assigned = defaultdict(set)
    for a in state.assignments:
        assigned[(a.bp_id, a.date)].add(a.employee_id)

    demand = build_demand(data)
    for (bp_id, d), required in sorted(demand.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if required == 0:
            continue
        here = assigned.get((bp_id, d), set())
        count = len(here)
        if count >= required:
            continue

        bp = data.bps[bp_id]
        reasons, movable = [], []
        for al in data.allocations_for_bp(bp_id, roles=CORE_ROLES):
            if al.employee_id in here:
                continue
            status = state.entries.get((al.employee_id, d))
            if status is None:
                continue
            name = _name(data, al.employee_id)
            reasons.append(f"{name} is {STATUS_TEXT.get(status, status)}")
            rule = data.weekly_off_rules.get(al.employee_id)
            if status == WEEKOFF and not (rule and rule.is_fixed):
                movable.append(name)

        backups_ready, backups_off = [], []
        for al in data.allocations_for_bp(bp_id, roles=(Role.BACKUP,)):
            if al.employee_id in here:
                continue
            status = state.entries.get((al.employee_id, d))
            if status == WORK:
                backups_ready.append(_name(data, al.employee_id))
            elif status == WEEKOFF:
                backups_off.append(_name(data, al.employee_id))

        tips = []
        if movable:
            tips.append(f"Move the weekly off of {', '.join(movable)} to another day")
        if backups_ready:
            tips.append(f"Assign a backup who is already working: {', '.join(backups_ready)}")
        elif backups_off:
            tips.append(
                f"Ask a backup on weekly off to work ({', '.join(backups_off)}); "
                f"they may earn a comp-off"
            )
        if not reasons:
            tips.append("Allocate at least one employee to this process")
        if not tips:
            tips.append("Find a backup resource for this day")

        message = f"{bp.label} needs {required} on {_fmt(d)} but has {count}."
        if reasons:
            message += " " + "; ".join(reasons) + "."
        out.append(Finding(
            ERROR, "NO_COVERAGE" if count == 0 else "UNDERSTAFFED",
            message, ". ".join(tips) + ".", d, bp_id, None,
        ))
    return out


def _check_assignments(data, state, config):
    out = []
    by_emp_day = defaultdict(list)

    for a in state.assignments:
        by_emp_day[(a.employee_id, a.date)].append(a)
        name = _name(data, a.employee_id)
        bp = data.bps.get(a.bp_id)
        label = bp.label if bp else f"process #{a.bp_id}"

        status = state.entries.get((a.employee_id, a.date))
        if status != WORK:
            what = STATUS_TEXT.get(status, "not on the roster") if status else "not on the roster"
            out.append(Finding(
                ERROR, "ASSIGNMENT_ON_NON_WORK_DAY",
                f"{name} is assigned to {label} on {_fmt(a.date)} but is {what}.",
                "Remove the assignment or change the employee's day to Working.",
                a.date, a.bp_id, a.employee_id,
            ))
        if bp is None or not bp.operates_on(a.date, data.holidays):
            out.append(Finding(
                ERROR, "ASSIGNMENT_NOT_OPERATING",
                f"{name} is assigned to {label} on {_fmt(a.date)}, but that process is closed that day.",
                "Remove the assignment.",
                a.date, a.bp_id, a.employee_id,
            ))

    for (emp_id, d), items in by_emp_day.items():
        name = _name(data, emp_id)
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                bpa, bpb = data.bps.get(a.bp_id), data.bps.get(b.bp_id)
                if bpa is None or bpb is None or a.bp_id == b.bp_id:
                    continue
                if not (bpa.dedicated_shift or bpb.dedicated_shift):
                    continue
                sa, sb = data.shifts.get(a.shift_id), data.shifts.get(b.shift_id)
                if sa and sb and shifts_overlap(sa, sb):
                    out.append(Finding(
                        ERROR, "SHIFT_OVERLAP",
                        f"{name} is covering {bpa.label} and {bpb.label} on {_fmt(d)} "
                        f"at overlapping times, and at least one needs a dedicated shift.",
                        "Give one of the processes to a different employee.",
                        d, a.bp_id, emp_id,
                    ))
        brands = {data.bps[a.bp_id].brand for a in items if a.bp_id in data.bps}
        if len(brands) > config.max_brands_per_day:
            out.append(Finding(
                WARNING, "TOO_MANY_BRANDS",
                f"{name} covers {len(brands)} brands on {_fmt(d)} "
                f"(recommended maximum is {config.max_brands_per_day}).",
                "Spread the brands across more people.",
                d, None, emp_id,
            ))

    core_ids = {al.employee_id for al in data.allocations if al.role in CORE_ROLES}
    for (emp_id, d), status in state.entries.items():
        if status == WORK and emp_id in core_ids and (emp_id, d) not in by_emp_day:
            out.append(Finding(
                WARNING, "IDLE_WORK_DAY",
                f"{_name(data, emp_id)} is working on {_fmt(d)} but none of their processes operate.",
                "Consider giving a weekly off on this day instead.",
                d, None, emp_id,
            ))
    return out


def _check_weekly_patterns(data, state):
    out = []
    dates = data.dates
    for emp in data.employees.values():
        rule = data.weekly_off_rules.get(emp.id)
        statuses = [state.entries.get((emp.id, d)) for d in dates]

        # Full Monday-Sunday weeks inside the month
        for idx, d0 in enumerate(dates):
            if d0.weekday() != 0 or idx + 6 >= len(dates):
                continue
            week = dates[idx: idx + 7]
            week_status = [state.entries.get((emp.id, d)) for d in week]
            if None in week_status:
                continue
            rest = sum(1 for s in week_status if s != WORK)
            weekoffs = [d for d, s in zip(week, week_status) if s == WEEKOFF]
            required = emp.weekly_offs_per_week
            if rest < required:
                out.append(Finding(
                    ERROR, "WEEKLY_OFF_MISSING",
                    f"{emp.name} has only {rest} rest day(s) in the week starting {_fmt(d0)}; "
                    f"{required} required.",
                    "Give a weekly off on a day with spare coverage.",
                    d0, None, emp.id,
                ))
            if len(weekoffs) > required:
                out.append(Finding(
                    WARNING, "EXTRA_WEEKOFF",
                    f"{emp.name} has {len(weekoffs)} weekly offs in the week starting "
                    f"{_fmt(d0)}; {required} expected.",
                    "Check whether the extra off is intentional.",
                    d0, None, emp.id,
                ))
            if rule and not rule.is_fixed and rule.weekdays and weekoffs:
                if not any(d.weekday() in rule.weekdays for d in weekoffs):
                    out.append(Finding(
                        WARNING, "PREFERENCE_NOT_HONOURED",
                        f"{emp.name}'s weekly off in the week of {_fmt(d0)} is not on a preferred day.",
                        "Move it to a preferred day if coverage allows.",
                        weekoffs[0], None, emp.id,
                    ))

        # Fixed (mandatory) weekly off
        if rule and rule.is_fixed:
            for d, s in zip(dates, statuses):
                if d.weekday() in rule.weekdays and s == WORK:
                    out.append(Finding(
                        ERROR, "FIXED_OFF_VIOLATED",
                        f"{emp.name} has a fixed weekly off on {d.strftime('%A')}s "
                        f"but is working on {_fmt(d)}.",
                        "Change to Weekly off, or update the fixed rule if it has changed.",
                        d, None, emp.id,
                    ))

        # Maximum consecutive working days
        run = 0
        for d, s in zip(dates, statuses):
            if s == WORK:
                run += 1
                if run == emp.max_consecutive_days + 1:
                    out.append(Finding(
                        ERROR, "MAX_CONSECUTIVE_DAYS",
                        f"{emp.name} works more than {emp.max_consecutive_days} days in a row "
                        f"(from {_fmt(d - timedelta(days=run - 1))}).",
                        "Insert a weekly off before this day.",
                        d, None, emp.id,
                    ))
            else:
                run = 0
    return out


def _check_holiday_work(data, state):
    out = []
    by_emp_day = defaultdict(list)
    for a in state.assignments:
        if a.date in data.holidays:
            by_emp_day[(a.employee_id, a.date)].append(a)

    for (emp_id, d), items in by_emp_day.items():
        if state.entries.get((emp_id, d)) != WORK:
            continue
        emp = data.employees.get(emp_id)
        if emp is None:
            continue
        result = compute_credit(
            emp.comp_off_eligible, [a.bp_id for a in items], d, data.holidays, data.comp_off_rules,
        )
        if result:
            out.append(Finding(
                INFO, "COMPOFF_EARNED",
                f"{emp.name} works on a public holiday ({_fmt(d)}) and will earn "
                f"{result.credit_value} comp-off credit (expires {_fmt(result.expires_on)}).",
                "", d, None, emp_id,
            ))
        elif not emp.comp_off_eligible:
            out.append(Finding(
                WARNING, "COMPOFF_NOT_ELIGIBLE",
                f"{emp.name} works on a public holiday ({_fmt(d)}) but is not eligible for comp-off.",
                "Confirm this is intended, or schedule an eligible employee.",
                d, None, emp_id,
            ))
        else:
            out.append(Finding(
                INFO, "NO_COMPOFF_CREDIT",
                f"{emp.name} works on a public holiday ({_fmt(d)}); the configured rules give no comp-off.",
                "", d, None, emp_id,
            ))
    return out


# ---------- public API ----------

def validate(data, state, config=None):
    """Check a roster. Returns a sorted list of Finding objects."""
    config = config or ValidationConfig()
    if not state.entries and not state.assignments:
        return [Finding(
            ERROR, "EMPTY_ROSTER", "This roster has no schedule yet.",
            "Generate the roster first.",
        )]

    findings = []
    findings += _check_missing_entries(data, state)
    findings += _check_leave_and_compoff(data, state)
    findings += _check_coverage(data, state)
    findings += _check_assignments(data, state, config)
    findings += _check_weekly_patterns(data, state)
    findings += _check_holiday_work(data, state)
    findings.sort(key=lambda f: (SEVERITY_ORDER[f.severity], f.date or date.min, f.issue_type))
    return findings


def save_issues(roster, findings):
    Issue.objects.filter(roster=roster).delete()
    Issue.objects.bulk_create([
        Issue(
            roster=roster, date=f.date, severity=f.severity, issue_type=f.issue_type,
            message=f.message, suggestion=f.suggestion,
            brand_process_id=f.bp_id, employee_id=f.employee_id,
        )
        for f in findings
    ])


def validate_roster(roster):
    """Load a roster from the database, validate it, store the issues, return them."""
    data = load_planning_data(roster.year, roster.month)
    state = load_roster_state(roster)
    findings = validate(data, state)
    save_issues(roster, findings)
    return findings