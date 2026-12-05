from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from .compoff import compute_credit
from .demand import Role
from .state import AssignmentInfo, RosterState
from .validator import ValidationConfig, shifts_overlap, validate

CORE_ROLES = (Role.PRIMARY, Role.SHARED)
COVERAGE_TYPES = {"NO_COVERAGE", "UNDERSTAFFED"}


# ---------------------------------------------------------------------------
# Small edit operations a fix is made of
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SetStatus:
    employee_id: int
    day: object
    status: str


@dataclass(frozen=True)
class SetAssignments:
    """Replace ALL assignments of one employee on one day. items = ((bp_id, shift_id, source), ...)."""
    employee_id: int
    day: object
    items: tuple


@dataclass
class Fix:
    key: str
    kind: str                 # "BACKUP" or "MOVE_OFF"
    description: str
    ops: list
    employee_id: int = None
    fully_resolves: bool = False
    new_warnings: int = 0


def apply_ops(state, ops):
    """Return a NEW RosterState with the operations applied. The original is not changed."""
    new = RosterState(entries=dict(state.entries), assignments=list(state.assignments))
    for op in ops:
        if isinstance(op, SetStatus):
            new.entries[(op.employee_id, op.day)] = op.status
        else:
            new.assignments = [
                a for a in new.assignments
                if not (a.employee_id == op.employee_id and a.date == op.day)
            ]
            for bp_id, shift_id, source in op.items:
                new.assignments.append(AssignmentInfo(op.employee_id, bp_id, op.day, shift_id, source))
    return new


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fmt(d):
    return d.strftime("%a %d %b")


def _name(data, employee_id):
    emp = data.employees.get(employee_id)
    return emp.name if emp else f"Employee #{employee_id}"


def _normalise(issue_type):
    return "COVERAGE" if issue_type in COVERAGE_TYPES else issue_type


def _keys(findings, severity):
    return {
        (_normalise(f.issue_type), f.date, f.bp_id, f.employee_id)
        for f in findings if str(f.severity) == severity
    }


def _can_take(data, existing, bp, max_brands):
    """Can an employee who already has `existing` assignments that day also cover `bp`?"""
    brands = {data.bps[a.bp_id].brand for a in existing if a.bp_id in data.bps} | {bp.brand}
    if len(brands) > max_brands:
        return False
    for a in existing:
        other = data.bps.get(a.bp_id)
        if other is None or not (bp.dedicated_shift or other.dedicated_shift):
            continue
        s1, s2 = data.shifts.get(bp.shift_id), data.shifts.get(a.shift_id)
        if s1 and s2 and shifts_overlap(s1, s2):
            return False
    return True


def _swap_days(data, state, emp, d, locked, counts, own_core, in_month):
    """Other days in the same Monday-Sunday week where `emp` could take the weekly off instead."""
    monday = d - timedelta(days=d.weekday())
    options = []
    for i in range(7):
        d2 = monday + timedelta(days=i)
        if d2 == d or d2 not in in_month:
            continue
        if state.entries.get((emp, d2)) != "WORK" or (emp, d2) in locked:
            continue
        slacks = []
        for bp_id in own_core:
            other = data.bps[bp_id]
            if other.operates_on(d2, data.holidays):
                slacks.append(counts[(bp_id, d2)] - 1 - other.required_on(d2, data.holidays))
        slack = min(slacks) if slacks else 99
        options.append((-slack, d2))
    options.sort()
    return [d2 for _slack, d2 in options]


# ---------------------------------------------------------------------------
# Candidate fixes and verification
# ---------------------------------------------------------------------------

def _candidates(data, state, bp, d, locked):
    max_brands = ValidationConfig().max_brands_per_day
    assigned = set()
    counts = defaultdict(int)
    cell_items = defaultdict(list)
    for a in state.assignments:
        counts[(a.bp_id, a.date)] += 1
        cell_items[(a.employee_id, a.date)].append(a)
        if a.bp_id == bp.id and a.date == d:
            assigned.add(a.employee_id)

    backups = [al.employee_id for al in data.allocations_for_bp(bp.id, roles=(Role.BACKUP,))]
    core = [al.employee_id for al in data.allocations_for_bp(bp.id, roles=CORE_ROLES)]
    in_month = set(data.dates)

    # A. A backup who is already working that day simply takes on this process.
    for emp in backups:
        if emp in assigned or (emp, d) in locked or state.entries.get((emp, d)) != "WORK":
            continue
        existing = cell_items.get((emp, d), [])
        if not _can_take(data, existing, bp, max_brands):
            continue
        items = tuple((a.bp_id, a.shift_id, a.source) for a in existing) + ((bp.id, bp.shift_id, "BACKUP"),)
        yield Fix(
            key=f"BACKUP|{bp.id}|{d.isoformat()}|{emp}|",
            kind="BACKUP", employee_id=emp,
            description=f"Assign {_name(data, emp)} (backup, already working that day) "
                        f"to {bp.label} on {_fmt(d)}.",
            ops=[SetAssignments(emp, d, items)],
        )

    # B. Someone allocated to this process is on a flexible weekly off: move that off to another day.
    for emp in core + backups:
        if emp in assigned or (emp, d) in locked or state.entries.get((emp, d)) != "WEEKOFF":
            continue
        rule = data.weekly_off_rules.get(emp)
        if rule and rule.is_fixed and d.weekday() in rule.weekdays:
            continue
        own_core = [
            al.bp_id for al in data.allocations_for_employee(emp, roles=CORE_ROLES)
            if al.bp_id in data.bps
        ]
        items = [
            (b, data.bps[b].shift_id, "GENERATED")
            for b in own_core if data.bps[b].operates_on(d, data.holidays)
        ]
        if bp.id not in {item[0] for item in items}:
            items.append((bp.id, bp.shift_id, "BACKUP"))
        for d2 in _swap_days(data, state, emp, d, locked, counts, own_core, in_month)[:3]:
            yield Fix(
                key=f"MOVE_OFF|{bp.id}|{d.isoformat()}|{emp}|{d2.isoformat()}",
                kind="MOVE_OFF", employee_id=emp,
                description=f"Move {_name(data, emp)}'s weekly off from {_fmt(d)} to {_fmt(d2)}, "
                            f"then assign them to {bp.label} on {_fmt(d)}.",
                ops=[
                    SetStatus(emp, d, "WORK"),
                    SetAssignments(emp, d, tuple(items)),
                    SetStatus(emp, d2, "WEEKOFF"),
                    SetAssignments(emp, d2, ()),
                ],
            )


def suggest_fixes(data, state, bp_id, d, locked=frozenset(), max_fixes=4, max_checks=8):
    """Verified fixes for a coverage gap on one brand-process and day.

    Every candidate is applied to a copy of the roster and run through the full validator.
    A candidate is only offered if it introduces no NEW mandatory-rule (ERROR) issue.
    """
    bp = data.bps.get(bp_id)
    if bp is None:
        return []
    base = validate(data, state)
    base_errors = _keys(base, "ERROR")
    base_warnings = _keys(base, "WARNING")

    fixes, checks = [], 0
    for fix in _candidates(data, state, bp, d, locked):
        if len(fixes) >= max_fixes or checks >= max_checks:
            break
        checks += 1
        after = validate(data, apply_ops(state, fix.ops))
        if _keys(after, "ERROR") - base_errors:
            continue
        fix.fully_resolves = not any(
            f.issue_type in COVERAGE_TYPES and f.bp_id == bp_id and f.date == d for f in after
        )
        fix.new_warnings = len(_keys(after, "WARNING") - base_warnings)
        fixes.append(fix)
    return fixes


def build_advice(data, state, bp, d):
    """Options that need a human decision (they cannot be applied automatically).

    Covers people allocated to this process who are on a weekly off, or on a public holiday
    while this process is open. The advice says what comp-off credit they would earn.
    """
    advice = []
    for al in data.allocations_for_bp(bp.id, roles=(Role.BACKUP,) + CORE_ROLES):
        emp = data.employees.get(al.employee_id)
        if emp is None:
            continue
        status = state.entries.get((emp.id, d))
        if status == "WEEKOFF":
            reason, worked_on_weekoff = "is on weekly off", True
            closing = (
                "This needs their agreement and has to be entered by hand in the roster editor, "
                "where the weekly-off rule will be flagged."
            )
        elif status == "HOLIDAY" and bp.operates_on(d, data.holidays):
            reason, worked_on_weekoff = "is on the public holiday", False
            closing = "This needs their agreement and has to be entered by hand in the roster editor."
        else:
            continue

        credit = compute_credit(
            emp.comp_off_eligible, [bp.id], d, data.holidays, data.comp_off_rules,
            worked_on_weekoff=worked_on_weekoff,
        )
        if credit:
            outcome = (
                f"would earn {credit.credit_value} comp-off credit "
                f"(valid until {credit.expires_on:%d %b %Y})"
            )
        else:
            outcome = "would not earn a comp-off credit under the configured rules"
        advice.append(f"{emp.name} {reason}. Asking them to work {_fmt(d)} {outcome}. {closing}")
    return advice