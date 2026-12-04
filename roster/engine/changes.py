import calendar
import copy
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db import transaction

from availability.models import Leave
from organization.models import BrandProcess, Employee
from roster.models import AuditLog, Roster, RosterAssignment, RosterEntry
from rules.models import CoverageOverride

from .demand import LeaveInfo, load_planning_data
from .editing import _counts, diff_findings
from .generator import generate_roster
from .resolver import COVERAGE_TYPES, apply_ops, build_advice, suggest_fixes
from .state import RosterState, load_roster_state
from .validator import validate, validate_roster

LEAVE_TYPES = {"PLANNED", "SICK", "OTHER"}
GENERAL_HINT = (
    "No automatic fix is safe for this gap. Consider changing the leave dates, arranging "
    "temporary cover from another pod, or recording a lower minimum for this day as a coverage change."
)


class ChangeError(Exception):
    """A problem with a change request that is safe to show to the user."""


@dataclass
class LeaveChange:
    employee_id: int
    start: date
    end: date
    leave_type: str = "PLANNED"
    reason: str = ""


@dataclass
class CoverageChange:
    bp_id: int
    min_coverage: int
    weekday: int = None
    on_date: date = None
    note: str = ""


@dataclass
class GapInfo:
    bp_id: int
    bp_label: str
    date: date
    required: int
    assigned: int
    message: str
    fixes: list
    advice: list


@dataclass
class ChangeAnalysis:
    description: str
    before: dict
    after: dict
    gaps: list
    other_new: list
    resolved: list
    notes: list = field(default_factory=list)

    @property
    def has_fixes(self):
        return any(g.fixes for g in self.gaps)


# ---------------------------------------------------------------------------
# Parsing and describing
# ---------------------------------------------------------------------------

def _month_bounds(roster):
    return (
        date(roster.year, roster.month, 1),
        date(roster.year, roster.month, calendar.monthrange(roster.year, roster.month)[1]),
    )


def parse_change(roster, form):
    """Turn submitted form values into a LeaveChange or CoverageChange, or raise ChangeError."""
    first, last = _month_bounds(roster)
    kind = form.get("change_type", "leave")

    if kind == "leave":
        try:
            employee_id = int(form["employee"])
            start = date.fromisoformat(form["start_date"])
            end = date.fromisoformat(form["end_date"])
        except (KeyError, ValueError):
            raise ChangeError("Choose an employee and a valid start and end date.")
        if end < start:
            raise ChangeError("The end date cannot be before the start date.")
        if end < first or start > last:
            raise ChangeError("The leave does not overlap this roster's month.")
        if not Employee.objects.filter(pk=employee_id, is_active=True).exists():
            raise ChangeError("Unknown employee.")
        leave_type = form.get("leave_type", "PLANNED")
        if leave_type not in LEAVE_TYPES:
            raise ChangeError("Choose a valid leave type.")
        return LeaveChange(employee_id, start, end, leave_type, form.get("reason", "")[:255])

    if kind == "coverage":
        try:
            bp_id = int(form["bp"])
            minimum = int(form["min_coverage"])
        except (KeyError, ValueError):
            raise ChangeError("Choose a brand-process and the minimum number of people.")
        if not 0 <= minimum <= 20:
            raise ChangeError("The minimum must be between 0 and 20.")
        if not BrandProcess.objects.filter(pk=bp_id, is_active=True, brand__is_active=True).exists():
            raise ChangeError("Unknown brand-process.")
        note = form.get("note", "")[:255]
        if form.get("scope", "weekday") == "date":
            try:
                on_date = date.fromisoformat(form["on_date"])
            except (KeyError, ValueError):
                raise ChangeError("Choose a valid date.")
            if not first <= on_date <= last:
                raise ChangeError("The date must be inside this roster's month.")
            return CoverageChange(bp_id, minimum, None, on_date, note)
        try:
            weekday = int(form["weekday"])
        except (KeyError, ValueError):
            raise ChangeError("Choose a weekday.")
        if not 0 <= weekday <= 6:
            raise ChangeError("Choose a weekday.")
        return CoverageChange(bp_id, minimum, weekday, None, note)

    raise ChangeError("Unknown change type.")


def describe_change(change):
    if isinstance(change, LeaveChange):
        name = Employee.objects.get(pk=change.employee_id).name
        if change.start == change.end:
            span = f"{change.start:%d %b %Y}"
        else:
            span = f"{change.start:%d %b} to {change.end:%d %b %Y}"
        return f"Approved {change.leave_type.lower()} leave for {name}: {span}."
    bp = BrandProcess.objects.select_related("brand", "process").get(pk=change.bp_id)
    when = f"{change.on_date:%d %b %Y}" if change.on_date else f"every {calendar.day_name[change.weekday]}"
    return f"New minimum for {bp}: {change.min_coverage} people on {when}."


def _change_dict(change):
    if isinstance(change, LeaveChange):
        return {
            "type": "leave", "employee_id": change.employee_id,
            "start": change.start.isoformat(), "end": change.end.isoformat(),
            "leave_type": change.leave_type,
        }
    return {
        "type": "coverage", "bp_id": change.bp_id, "min_coverage": change.min_coverage,
        "weekday": change.weekday,
        "on_date": change.on_date.isoformat() if change.on_date else None,
    }


# ---------------------------------------------------------------------------
# Applying a change IN MEMORY (nothing is saved)
# ---------------------------------------------------------------------------

def _data_after(data, change):
    after = copy.deepcopy(data)
    if isinstance(change, LeaveChange):
        after.leaves.append(LeaveInfo(change.employee_id, change.start, change.end))
        return after
    bp = after.bps.get(change.bp_id)
    if bp is None:
        raise ChangeError("That brand-process is not active.")
    if change.on_date is not None:
        bp.date_min[change.on_date] = change.min_coverage
    else:
        bp.weekday_min[change.weekday] = change.min_coverage
    return after


def _state_after(data_after, state, change):
    """Leave only turns WORKING days into leave; weekly offs and holidays stay as they are."""
    new = RosterState(entries=dict(state.entries), assignments=list(state.assignments))
    if isinstance(change, LeaveChange):
        first, last = data_after.dates[0], data_after.dates[-1]
        d = max(change.start, first)
        while d <= min(change.end, last):
            if new.entries.get((change.employee_id, d)) == "WORK":
                new.entries[(change.employee_id, d)] = "LEAVE"
                new.assignments = [
                    a for a in new.assignments
                    if not (a.employee_id == change.employee_id and a.date == d)
                ]
            d += timedelta(days=1)
    return new


def locked_cells(roster):
    return set(
        RosterEntry.objects.filter(roster=roster, is_locked=True).values_list("employee_id", "date")
    )


def changed_cells(old, new):
    """(employee_id, date) pairs whose status or assignments differ between two states."""
    cells = {key for key in set(old.entries) | set(new.entries) if old.entries.get(key) != new.entries.get(key)}

    def group(state):
        grouped = defaultdict(set)
        for a in state.assignments:
            grouped[(a.employee_id, a.date)].add((a.bp_id, a.shift_id, a.source))
        return grouped

    old_g, new_g = group(old), group(new)
    for key in set(old_g) | set(new_g):
        if old_g.get(key, set()) != new_g.get(key, set()):
            cells.add(key)
    return cells


# ---------------------------------------------------------------------------
# Impact analysis
# ---------------------------------------------------------------------------

def analyze_change(roster, change):
    """Show what the change would do to the roster, with verified fixes. Saves nothing."""
    data = load_planning_data(roster.year, roster.month)
    state = load_roster_state(roster)
    before = validate(data, state)

    data_after = _data_after(data, change)
    state_after = _state_after(data_after, state, change)
    after = validate(data_after, state_after)
    new, resolved = diff_findings(before, after)
    locked = locked_cells(roster)

    assigned = defaultdict(set)
    for a in state_after.assignments:
        assigned[(a.bp_id, a.date)].add(a.employee_id)

    gaps, other, seen = [], [], set()
    for f in new:
        if f.issue_type in COVERAGE_TYPES and f.bp_id and f.date:
            key = (f.bp_id, f.date)
            if key in seen:
                continue
            seen.add(key)
            bp = data_after.bps[f.bp_id]
            fixes = suggest_fixes(data_after, state_after, f.bp_id, f.date, locked)
            advice = build_advice(data_after, state_after, bp, f.date)
            if not fixes:
                advice.append(GENERAL_HINT)
            gaps.append(GapInfo(
                bp_id=f.bp_id, bp_label=bp.label, date=f.date,
                required=bp.required_on(f.date, data_after.holidays),
                assigned=len(assigned.get(key, ())), message=f.message,
                fixes=fixes, advice=advice,
            ))
        else:
            other.append(f)
    gaps.sort(key=lambda g: (g.date, g.bp_label))

    notes = []
    if isinstance(change, LeaveChange):
        first, last = data_after.dates[0], data_after.dates[-1]
        worked, d = 0, max(change.start, first)
        while d <= min(change.end, last):
            if state.entries.get((change.employee_id, d)) == "WORK":
                worked += 1
                if (change.employee_id, d) in locked:
                    notes.append(f"{d:%a %d %b} was a locked working day. The approved leave overrides the lock.")
            d += timedelta(days=1)
        if worked == 0:
            notes.append(
                "The employee is already off on every one of these days (weekly off, holiday or leave), "
                "so the roster itself does not change."
            )
    if change.__class__ is CoverageChange and change.on_date is None and not gaps:
        notes.append("The brand-process already has enough people assigned on every matching day.")

    return ChangeAnalysis(
        description=describe_change(change),
        before=_counts(before), after=_counts(after),
        gaps=gaps, other_new=other, resolved=resolved, notes=notes,
    )


# ---------------------------------------------------------------------------
# Applying a change for real
# ---------------------------------------------------------------------------

def _store_change(change):
    """Record the change in the master data so regeneration and validation respect it."""
    if isinstance(change, LeaveChange):
        Leave.objects.get_or_create(
            employee_id=change.employee_id, start_date=change.start, end_date=change.end,
            leave_type=change.leave_type, status=Leave.Status.APPROVED,
            defaults={"reason": change.reason or "Added from the Changes page"},
        )
        return
    CoverageOverride.objects.update_or_create(
        brand_process_id=change.bp_id, weekday=change.weekday, date=change.on_date,
        defaults={"min_coverage": change.min_coverage, "note": change.note or "Added from the Changes page"},
    )


def _persist(roster, old, new):
    for emp_id, d in sorted(changed_cells(old, new), key=lambda c: (c[1], c[0])):
        status = new.entries.get((emp_id, d))
        if status is None:
            continue
        entry, _created = RosterEntry.objects.get_or_create(
            roster=roster, employee_id=emp_id, date=d, defaults={"status": status},
        )
        entry.status = status
        entry.is_manual = True
        entry.save()

        existing = {
            a.brand_process_id: a for a in RosterAssignment.objects.filter(
                roster=roster, employee_id=emp_id, date=d,
            )
        }
        wanted = {a.bp_id: a for a in new.assignments if a.employee_id == emp_id and a.date == d}
        for bp_id, a in existing.items():
            if bp_id not in wanted:
                a.delete()
        for bp_id, w in wanted.items():
            a = existing.get(bp_id)
            if a is None:
                RosterAssignment.objects.create(
                    roster=roster, date=d, employee_id=emp_id, brand_process_id=bp_id,
                    shift_id=w.shift_id, source=w.source, is_locked=entry.is_locked,
                )
            elif a.shift_id != w.shift_id or a.source != w.source:
                a.shift_id = w.shift_id
                a.source = w.source
                a.save()


def _parse_fix_key(key):
    parts = key.split("|")
    try:
        return int(parts[1]), date.fromisoformat(parts[2])
    except (IndexError, ValueError):
        return None


@transaction.atomic
def apply_change(roster, change, mode, fix_keys, user=None):
    """Apply a change. mode: 'flag' (change only), 'fixes' (change + chosen fixes), 'regenerate'."""
    if roster.status != Roster.Status.DRAFT:
        raise ChangeError("This roster is published and cannot be changed.")
    if mode not in ("flag", "fixes", "regenerate"):
        raise ChangeError("Choose how the change should be applied.")

    data = load_planning_data(roster.year, roster.month)
    state = load_roster_state(roster)
    data_after = _data_after(data, change)
    state_after = _state_after(data_after, state, change)
    locked = locked_cells(roster)
    summary_text = describe_change(change)

    _store_change(change)

    if mode == "regenerate":
        summary = generate_roster(roster.year, roster.month, user=user)
        AuditLog.objects.create(
            roster=summary.roster, user=user, action="CHANGE_APPLIED",
            details={"summary": summary_text, "mode": mode, "change": _change_dict(change),
                     "fixes_applied": [], "fixes_skipped": []},
        )
        return {
            "message": f"{summary_text} The month was regenerated (version {summary.roster.version}): "
                       f"{summary.errors} errors, {summary.warnings} warnings.",
            "applied": [], "skipped": [], "errors": summary.errors, "warnings": summary.warnings,
        }

    final = state_after
    applied, skipped = [], []
    if mode == "fixes":
        for key in fix_keys:
            parsed = _parse_fix_key(key)
            if parsed is None:
                skipped.append(key)
                continue
            bp_id, d = parsed
            match = next(
                (f for f in suggest_fixes(data_after, final, bp_id, d, locked) if f.key == key), None,
            )
            if match is None:
                skipped.append(key)       # no longer valid after an earlier fix was applied
                continue
            final = apply_ops(final, match.ops)
            applied.append(match.description)

    _persist(roster, state, final)
    findings = validate_roster(roster)
    errors = sum(1 for f in findings if str(f.severity) == "ERROR")
    warnings = sum(1 for f in findings if str(f.severity) == "WARNING")
    AuditLog.objects.create(
        roster=roster, user=user, action="CHANGE_APPLIED",
        details={"summary": summary_text, "mode": mode, "change": _change_dict(change),
                 "fixes_applied": applied, "fixes_skipped": skipped},
    )
    message = f"{summary_text} {len(applied)} fix(es) applied"
    if skipped:
        message += f", {len(skipped)} skipped because they were no longer valid"
    message += f". The roster now has {errors} errors and {warnings} warnings."
    return {"message": message, "applied": applied, "skipped": skipped,
            "errors": errors, "warnings": warnings}