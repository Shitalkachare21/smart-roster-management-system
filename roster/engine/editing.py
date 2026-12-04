from dataclasses import dataclass
from datetime import date

from django.db import transaction

from organization.models import BrandProcess, Employee, Shift
from roster.models import AuditLog, Roster, RosterAssignment, RosterEntry
from rules.models import Holiday

from .demand import Role, load_planning_data
from .state import AssignmentInfo, RosterState, load_roster_state
from .validator import validate, validate_roster

STATUSES = [
    ("WORK", "Working"),
    ("WEEKOFF", "Weekly off"),
    ("HOLIDAY", "Public holiday"),
    ("LEAVE", "Leave"),
    ("COMPOFF", "Comp-off"),
]
VALID_STATUSES = {code for code, _label in STATUSES}
CORE_ROLES = (Role.PRIMARY, Role.SHARED)


class EditError(Exception):
    """A problem with an edit request that is safe to show to the user."""


@dataclass
class CellEdit:
    employee_id: int
    date: date
    status: str
    assignments: list = None   # [(bp_id, shift_id)]; None means "use the default assignments"
    lock: bool = False


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _parse_assignments(raw):
    wanted = {}
    for item in raw:
        try:
            bp_id = int(item["bp_id"])
            raw_shift = item.get("shift_id")
            shift_id = int(raw_shift) if raw_shift not in (None, "") else None
        except (KeyError, TypeError, ValueError, AttributeError):
            raise EditError("One of the assignments is invalid.")
        wanted[bp_id] = shift_id

    bps = {
        bp.id: bp for bp in BrandProcess.objects.filter(
            pk__in=list(wanted), is_active=True, brand__is_active=True,
        )
    }
    shift_ids = {s for s in wanted.values() if s is not None}
    valid_shifts = set(Shift.objects.filter(pk__in=shift_ids).values_list("pk", flat=True))

    result = []
    for bp_id, shift_id in wanted.items():
        if bp_id not in bps:
            raise EditError("An assignment refers to an unknown brand-process.")
        if shift_id is None:
            shift_id = bps[bp_id].default_shift_id
        elif shift_id not in valid_shifts:
            raise EditError("An assignment refers to an unknown shift.")
        result.append((bp_id, shift_id))
    return sorted(result)


def parse_edit(roster, payload):
    """Turn a JSON payload into a CellEdit, or raise EditError."""
    if roster.status != Roster.Status.DRAFT:
        raise EditError("This roster is published and cannot be edited.")
    if not isinstance(payload, dict):
        raise EditError("Invalid request.")
    try:
        employee_id = int(payload["employee"])
        d = date.fromisoformat(str(payload["date"]))
    except (KeyError, TypeError, ValueError):
        raise EditError("An employee and a date are required.")
    if (d.year, d.month) != (roster.year, roster.month):
        raise EditError("That date is outside this roster's month.")

    status = str(payload.get("status", "")).upper()
    if status not in VALID_STATUSES:
        raise EditError("Choose a valid status.")
    if not Employee.objects.filter(pk=employee_id, is_active=True).exists():
        raise EditError("Unknown employee.")

    assignments = None
    raw = payload.get("assignments")
    if raw is not None:
        if not isinstance(raw, list):
            raise EditError("Invalid assignments.")
        assignments = _parse_assignments(raw)
    return CellEdit(employee_id, d, status, assignments, bool(payload.get("lock")))


# ---------------------------------------------------------------------------
# Applying an edit to an in-memory roster (used for the impact preview)
# ---------------------------------------------------------------------------

def default_assignments(data, employee_id, d):
    """The employee's primary/shared processes that operate on date d, in their default shift."""
    out = []
    for al in data.allocations_for_employee(employee_id, roles=CORE_ROLES):
        bp = data.bps.get(al.bp_id)
        if bp is not None and bp.operates_on(d, data.holidays):
            out.append((bp.id, bp.shift_id))
    return sorted(out)


def resolve_assignments(data, edit):
    if edit.status != "WORK":
        return []
    if edit.assignments is None:
        return default_assignments(data, edit.employee_id, edit.date)
    return edit.assignments


def apply_edit(state, edit, assignments):
    """Return a NEW RosterState with the edit applied. The original is not changed."""
    new = RosterState(entries=dict(state.entries), assignments=[])
    existing = {}
    for a in state.assignments:
        if a.employee_id == edit.employee_id and a.date == edit.date:
            existing[a.bp_id] = a
        else:
            new.assignments.append(a)

    new.entries[(edit.employee_id, edit.date)] = edit.status
    if edit.status == "WORK":
        for bp_id, shift_id in assignments:
            old = existing.get(bp_id)
            if old is not None and old.shift_id == shift_id:
                new.assignments.append(old)          # untouched assignment keeps its source
            else:
                new.assignments.append(
                    AssignmentInfo(edit.employee_id, bp_id, edit.date, shift_id, "MANUAL")
                )
    return new


# ---------------------------------------------------------------------------
# Impact preview
# ---------------------------------------------------------------------------

def _key(f):
    return (f.issue_type, f.date, f.bp_id, f.employee_id, f.message)


def diff_findings(before, after):
    before_map = {_key(f): f for f in before}
    after_map = {_key(f): f for f in after}
    new = [f for k, f in after_map.items() if k not in before_map]
    resolved = [f for k, f in before_map.items() if k not in after_map]
    return new, resolved


def _ser(f):
    return {
        "severity": str(f.severity),
        "type": f.issue_type,
        "date": f.date.isoformat() if f.date else None,
        "message": f.message,
        "suggestion": f.suggestion,
    }


def _counts(findings):
    out = {"ERROR": 0, "WARNING": 0, "INFO": 0}
    for f in findings:
        out[str(f.severity)] += 1
    return out


def preview_edit(roster, edit):
    """Validate the roster before and after the edit, without saving anything."""
    data = load_planning_data(roster.year, roster.month)
    state = load_roster_state(roster)
    before = validate(data, state)

    assignments = resolve_assignments(data, edit)
    after = validate(data, apply_edit(state, edit, assignments))
    new, resolved = diff_findings(before, after)

    return {
        "before": _counts(before),
        "after": _counts(after),
        "new_issues": [_ser(f) for f in new],
        "resolved_issues": [_ser(f) for f in resolved],
        "new_errors": sum(1 for f in new if str(f.severity) == "ERROR"),
        "new_warnings": sum(1 for f in new if str(f.severity) == "WARNING"),
        "assignments": [
            {"bp_id": bp_id, "label": data.bps[bp_id].label}
            for bp_id, _shift in assignments if bp_id in data.bps
        ],
    }


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------

@transaction.atomic
def save_edit(roster, edit, user=None):
    """Save the edit, keep untouched assignments as they are, re-validate, and log it."""
    data = load_planning_data(roster.year, roster.month)
    assignments = resolve_assignments(data, edit)

    entry, _created = RosterEntry.objects.get_or_create(
        roster=roster, employee_id=edit.employee_id, date=edit.date,
        defaults={"status": edit.status},
    )
    before_status = entry.status
    cell_assignments = RosterAssignment.objects.filter(
        roster=roster, employee_id=edit.employee_id, date=edit.date,
    )
    existing = {a.brand_process_id: a for a in cell_assignments}
    before_assignments = sorted((bp_id, a.shift_id) for bp_id, a in existing.items())

    entry.status = edit.status
    entry.is_manual = True
    entry.is_locked = edit.lock
    entry.save()

    wanted = dict(assignments) if edit.status == "WORK" else {}
    for bp_id, a in existing.items():
        if bp_id not in wanted:
            a.delete()
    for bp_id, shift_id in wanted.items():
        a = existing.get(bp_id)
        if a is None:
            RosterAssignment.objects.create(
                roster=roster, date=edit.date, employee_id=edit.employee_id,
                brand_process_id=bp_id, shift_id=shift_id, source="MANUAL",
                is_locked=edit.lock,
            )
        elif a.shift_id != shift_id:
            a.shift_id = shift_id
            a.source = "MANUAL"
            a.is_locked = edit.lock
            a.save()
        elif a.is_locked != edit.lock:
            a.is_locked = edit.lock
            a.save(update_fields=["is_locked"])

    AuditLog.objects.create(
        roster=roster, user=user, action="EDIT_CELL",
        details={
            "employee_id": edit.employee_id,
            "date": edit.date.isoformat(),
            "status_before": before_status,
            "status_after": edit.status,
            "assignments_before": [list(x) for x in before_assignments],
            "assignments_after": [list(x) for x in sorted(wanted.items())],
            "locked": edit.lock,
        },
    )
    return validate_roster(roster)


# ---------------------------------------------------------------------------
# Data for the edit dialog
# ---------------------------------------------------------------------------

def build_cell_info(roster, employee_id, d):
    try:
        employee = Employee.objects.select_related("pod").get(pk=employee_id, is_active=True)
    except Employee.DoesNotExist:
        raise EditError("Unknown employee.")
    if (d.year, d.month) != (roster.year, roster.month):
        raise EditError("That date is outside this roster's month.")

    data = load_planning_data(roster.year, roster.month)
    entry = RosterEntry.objects.filter(roster=roster, employee=employee, date=d).first()
    current = {
        a.brand_process_id: a for a in RosterAssignment.objects.filter(
            roster=roster, employee=employee, date=d,
        )
    }
    roles = {al.bp_id: al.role for al in data.allocations_for_employee(employee.id)}

    notes = []
    holiday = Holiday.objects.filter(date=d).first()
    if holiday:
        notes.append(f"Public holiday: {holiday.name}.")
    if data.on_leave(employee.id, d):
        notes.append("This employee has approved leave on this date.")
    if any(r.employee_id == employee.id and r.date == d for r in data.redemptions):
        notes.append("An approved comp-off is booked for this date.")
    rule = data.weekly_off_rules.get(employee.id)
    if rule and rule.is_fixed and d.weekday() in rule.weekdays:
        notes.append("This is a fixed weekly-off day for this employee.")

    def sort_key(bp):
        role = roles.get(bp.id)
        rank = 0 if role in CORE_ROLES else 1 if role else 2
        return (rank, bp.label)

    options = []
    for bp in sorted(data.bps.values(), key=sort_key):
        role = roles.get(bp.id, "")
        operates = bp.operates_on(d, data.holidays)
        cur = current.get(bp.id)
        options.append({
            "bp_id": bp.id,
            "label": bp.label,
            "role": str(role),
            "operates": operates,
            "required": bp.required_on(d, data.holidays),
            "shift_id": cur.shift_id if cur else bp.shift_id,
            "selected": cur is not None,
            "suggested": operates and role in CORE_ROLES,
        })

    return {
        "employee": {
            "id": employee.id, "name": employee.name, "code": employee.code,
            "pod": employee.pod.name if employee.pod else "",
        },
        "date": d.isoformat(),
        "date_label": d.strftime("%A %d %B %Y"),
        "status": entry.status if entry else "WORK",
        "is_manual": bool(entry and entry.is_manual),
        "is_locked": bool(entry and entry.is_locked),
        "editable": roster.status == Roster.Status.DRAFT,
        "statuses": [{"code": c, "label": label} for c, label in STATUSES],
        "shifts": [
            {"id": sid, "label": f"{name} ({start:%H:%M}-{end:%H:%M})"}
            for sid, name, start, end in Shift.objects.order_by("start_time").values_list(
                "id", "name", "start_time", "end_time",
            )
        ],
        "options": options,
        "notes": notes,
    }