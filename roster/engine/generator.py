from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction

from roster.models import AuditLog, Roster, RosterAssignment, RosterEntry

from .compoff import compute_credit
from .demand import Role, build_demand, employee_is_needed, load_planning_data
from .state import AssignmentInfo, RosterState
from .validator import ValidationConfig, shifts_overlap, validate_roster

CORE_ROLES = (Role.PRIMARY, Role.SHARED)

# Penalty points. The solver picks the plan with the smallest total.
BASE_OFF = 30          # cost of giving up a working day
IDLE_WORK = 80         # cost of working a day when none of your processes operate
PREF_MISS = 25         # cost of an off day that is not on a preferred weekday
TIGHT = 8              # small cost for leaving coverage with little slack
GAP_BACKUPABLE = 80    # coverage gap that a backup could fill
GAP = 400              # coverage gap with no backup available
BACKUP_NEEDED = 150    # a backup taking a day off when they are needed
EXTRA = 500            # more weekly offs than expected in a week
RUN_BREAK = 3000       # too many consecutive working days
SHORT = 10000          # fewer rest days than required in a week


# ---------------------------------------------------------------------------
# Weekly-off solver for ONE employee
# ---------------------------------------------------------------------------

def solve_off_days(days, forced, off_cost, work_cost, k, max_run):
    """Pick the cheapest set of weekly-off days for one employee.

    days:      all dates of the month, in order
    forced:    {date: 'REST' | 'WEEKOFF' | 'WORK'} for days already decided
               ('REST' = leave/holiday/comp-off, 'WEEKOFF' = fixed weekly off)
    off_cost:  {date: penalty for taking a weekly off that day} (free days)
    work_cost: {date: penalty for working that day} (free days)
    k:         rest days required in every full Monday-Sunday week
    max_run:   maximum consecutive working days
    Returns the set of dates chosen as WEEKOFF.
    """
    if not days:
        return set()

    weeks = {}
    for d in days:
        weeks.setdefault(d - timedelta(days=d.weekday()), []).append(d)

    # per week: (is full week, minimum offs I must add, maximum offs I may add)
    info = {}
    for monday, ds in weeks.items():
        forced_rest = sum(1 for d in ds if forced.get(d) in ("REST", "WEEKOFF"))
        forced_off = sum(1 for d in ds if forced.get(d) == "WEEKOFF")
        info[monday] = (len(ds) == 7, max(0, k - forced_rest), max(0, k - forced_off))

    layers = []
    current = {(0, 0): (0, None, False)}   # (run, offs_this_week) -> (cost, previous, took_off)
    for d in days:
        monday = d - timedelta(days=d.weekday())
        full, need, allowed = info[monday]
        status = forced.get(d)
        nxt = {}
        for (run, c), (cost, _prev, _off) in current.items():
            moves = []   # (new_run, new_c, extra_cost, took_off)
            if status in ("REST", "WEEKOFF"):
                moves.append((0, c, 0, False))
            else:
                step = 0 if status == "WORK" else work_cost.get(d, 0)
                new_run = run + 1
                if new_run > max_run:
                    step += RUN_BREAK
                    new_run = max_run
                moves.append((new_run, c, step, False))
                if status != "WORK":
                    moves.append((0, c + 1, off_cost.get(d, 0), True))
            for new_run, new_c, add, took_off in moves:
                key = (new_run, new_c)
                total = cost + add
                if key not in nxt or total < nxt[key][0]:
                    nxt[key] = (total, (run, c), took_off)

        if d == weeks[monday][-1]:   # last day of this week: settle the weekly rule
            settled = {}
            for (run, c), (cost, prev, took_off) in nxt.items():
                penalty = 0
                if full:
                    penalty = max(0, need - c) * SHORT + max(0, c - allowed) * EXTRA
                key = (run, 0)
                total = cost + penalty
                if key not in settled or total < settled[key][0]:
                    settled[key] = (total, prev, took_off)
            nxt = settled

        layers.append(nxt)
        current = nxt

    state = min(current, key=lambda s: current[s][0])
    offs = set()
    for i in range(len(days) - 1, -1, -1):
        _cost, prev, took_off = layers[i][state]
        if took_off:
            offs.add(days[i])
        state = prev
    return offs


# ---------------------------------------------------------------------------
# The generator
# ---------------------------------------------------------------------------

def generate(data, locked_entries=None, locked_assignments=None):
    """Build a RosterState for the month described by `data`.

    locked_entries:     optional {(employee_id, date): status} that must not change.
    locked_assignments: optional list of AssignmentInfo for those locked days. They are kept
                        exactly as given and no other assignments are added to a locked day.
    """
    locked_entries = locked_entries or {}
    locked_assignments = locked_assignments or []
    dates = data.dates
    demand = build_demand(data)
    state = RosterState()
    forced = defaultdict(dict)
    redemption_days = {(r.employee_id, r.date) for r in data.redemptions}

    # Who is allocated where
    core_staff = defaultdict(list)       # bp_id -> [employee_id]
    core_bps = defaultdict(list)         # employee_id -> [bp_id]
    backup_staff = defaultdict(list)     # bp_id -> [(priority, employee_id)]
    backup_bps = defaultdict(list)       # employee_id -> [bp_id]
    backup_priority = {}
    for al in data.allocations:
        if al.role in CORE_ROLES:
            core_staff[al.bp_id].append(al.employee_id)
            core_bps[al.employee_id].append(al.bp_id)
        else:
            backup_staff[al.bp_id].append((al.priority, al.employee_id))
            backup_bps[al.employee_id].append(al.bp_id)
            backup_priority[al.employee_id] = min(
                backup_priority.get(al.employee_id, 99), al.priority,
            )
    for staff in backup_staff.values():
        staff.sort()

    # ---- Pass 1: lock what is already decided ----
    for emp in data.employees.values():
        rule = data.weekly_off_rules.get(emp.id)
        fixed_days = rule.weekdays if rule and rule.is_fixed else []
        for d in dates:
            key = (emp.id, d)
            if key in locked_entries:
                status = locked_entries[key]
                state.entries[key] = status
                forced[emp.id][d] = (
                    "WORK" if status == "WORK" else "WEEKOFF" if status == "WEEKOFF" else "REST"
                )
                continue
            if data.on_leave(emp.id, d):
                status = "LEAVE"
            elif key in redemption_days:
                status = "COMPOFF"
            elif d in data.holidays and not employee_is_needed(data, emp.id, d):
                status = "HOLIDAY"
            elif d.weekday() in fixed_days:
                status = "WEEKOFF"
            else:
                continue
            state.entries[key] = status
            forced[emp.id][d] = "WEEKOFF" if status == "WEEKOFF" else "REST"

    def can_work(emp_id, d):
        return state.entries.get((emp_id, d)) in (None, "WORK")

    avail, bk_avail = {}, {}
    for bp_id, d in demand:
        avail[(bp_id, d)] = sum(1 for e in core_staff[bp_id] if can_work(e, d))
        bk_avail[(bp_id, d)] = sum(1 for _p, e in backup_staff[bp_id] if can_work(e, d))

    def base_cost(emp_id, d, prefs):
        cost = BASE_OFF + (d.weekday() - emp_id) % 7   # tiny spread so everyone doesn't pick the same weekday
        if prefs and d.weekday() not in prefs:
            cost += PREF_MISS
        return cost

    def preferred_days(emp_id):
        rule = data.weekly_off_rules.get(emp_id)
        return rule.weekdays if rule and not rule.is_fixed else []

    def record(emp_id, offs):
        for d in dates:
            if d in forced[emp_id]:
                continue
            if d in offs:
                state.entries[(emp_id, d)] = "WEEKOFF"
                for bp_id in core_bps.get(emp_id, []):
                    if (bp_id, d) in avail:
                        avail[(bp_id, d)] -= 1
            else:
                state.entries[(emp_id, d)] = "WORK"

    # ---- Pass 2a: weekly offs for people who own processes (most constrained first) ----
    def criticality(emp_id):
        return sum(1.0 / len(core_staff[bp_id]) for bp_id in core_bps[emp_id])

    core_emps = sorted(
        (e for e in data.employees if core_bps.get(e)),
        key=lambda e: (-criticality(e), e),
    )
    for emp_id in core_emps:
        emp = data.employees[emp_id]
        prefs = preferred_days(emp_id)
        off_cost, work_cost = {}, {}
        for d in dates:
            if d in forced[emp_id]:
                continue
            cost = base_cost(emp_id, d, prefs)
            needed = False
            for bp_id in core_bps[emp_id]:
                if (bp_id, d) not in demand:
                    continue
                needed = True
                remaining = avail[(bp_id, d)] - 1
                required = demand[(bp_id, d)]
                if remaining < required:
                    shortfall = required - remaining
                    backupable = bk_avail[(bp_id, d)] >= shortfall
                    cost += (GAP_BACKUPABLE if backupable else GAP) * shortfall
                elif remaining - required < 2:
                    cost += (2 - (remaining - required)) * TIGHT
            off_cost[d] = cost
            work_cost[d] = 0 if needed else IDLE_WORK
        offs = solve_off_days(
            dates, forced[emp_id], off_cost, work_cost,
            emp.weekly_offs_per_week, emp.max_consecutive_days,
        )
        record(emp_id, offs)

    # ---- Pass 2b: weekly offs for floaters and leads (they avoid days they are needed as backup) ----
    gap = {key: max(0, demand[key] - avail[key]) for key in demand}
    bk_work = defaultdict(int)
    others = sorted(
        (e for e in data.employees if not core_bps.get(e)),
        key=lambda e: (backup_priority.get(e, 99), e),
    )
    for emp_id in others:
        emp = data.employees[emp_id]
        prefs = preferred_days(emp_id)
        off_cost, work_cost = {}, {}
        for d in dates:
            if d in forced[emp_id]:
                continue
            needed_as_backup = sum(
                1 for bp_id in backup_bps.get(emp_id, [])
                if gap.get((bp_id, d), 0) - bk_work[(bp_id, d)] > 0
            )
            off_cost[d] = base_cost(emp_id, d, prefs) + min(needed_as_backup, 2) * BACKUP_NEEDED
            work_cost[d] = 0
        offs = solve_off_days(
            dates, forced[emp_id], off_cost, work_cost,
            emp.weekly_offs_per_week, emp.max_consecutive_days,
        )
        record(emp_id, offs)
        for d in dates:
            if state.entries.get((emp_id, d)) != "WORK":
                continue
            for bp_id in backup_bps.get(emp_id, []):
                if gap.get((bp_id, d), 0) - bk_work[(bp_id, d)] > 0:
                    bk_work[(bp_id, d)] += 1

    # ---- Pass 3: assign work ----
    by_emp_day = defaultdict(list)
    assigned = defaultdict(set)
    max_brands = ValidationConfig().max_brands_per_day

    def add(emp_id, bp_id, d, source, shift_id=None):
        if shift_id is None:
            shift_id = data.bps[bp_id].shift_id
        a = AssignmentInfo(emp_id, bp_id, d, shift_id, source)
        state.assignments.append(a)
        by_emp_day[(emp_id, d)].append(a)
        assigned[(bp_id, d)].add(emp_id)


    def can_take(emp_id, bp_id, d):
        bp = data.bps[bp_id]
        existing = by_emp_day[(emp_id, d)]
        brands = {data.bps[a.bp_id].brand for a in existing} | {bp.brand}
        if len(brands) > max_brands:
            return False
        for a in existing:
            other = data.bps[a.bp_id]
            if not (bp.dedicated_shift or other.dedicated_shift):
                continue
            s1, s2 = data.shifts.get(bp.shift_id), data.shifts.get(a.shift_id)
            if s1 and s2 and shifts_overlap(s1, s2):
                return False
        return True

    for a in locked_assignments:
        if (a.employee_id, a.date) in locked_entries and a.bp_id in data.bps:
            add(a.employee_id, a.bp_id, a.date, a.source, a.shift_id)

    ordered = sorted(demand, key=lambda key: (key[1], key[0]))
    for bp_id, d in ordered:
        for emp_id in core_staff[bp_id]:
            if (emp_id, d) in locked_entries:
                continue   # a locked day keeps exactly the assignments it was saved with
            if state.entries.get((emp_id, d)) == "WORK":
                add(emp_id, bp_id, d, "GENERATED")

    # ---- Pass 4: backup fill (only backups who are already working that day) ----
    for bp_id, d in ordered:
        required = demand[(bp_id, d)]
        while len(assigned[(bp_id, d)]) < required:
            best = None
            for priority, emp_id in backup_staff[bp_id]:
                if emp_id in assigned[(bp_id, d)]:
                    continue
                if (emp_id, d) in locked_entries:
                    continue   # never add extra work to a locked day
                if state.entries.get((emp_id, d)) != "WORK":
                    continue
                if not can_take(emp_id, bp_id, d):
                    continue
                key = (len(by_emp_day[(emp_id, d)]), priority, emp_id)
                if best is None or key < best:
                    best = key
            if best is None:
                break   # unresolved: the validator will report it
            add(best[2], bp_id, d, "BACKUP")

    return state


def project_credits(data, state):
    """Comp-off credits that working this roster would earn: [(employee_id, date, CreditResult)]."""
    bps_by_emp_day = defaultdict(list)
    for a in state.assignments:
        bps_by_emp_day[(a.employee_id, a.date)].append(a.bp_id)
    out = []
    for (emp_id, d), bp_ids in sorted(bps_by_emp_day.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if state.entries.get((emp_id, d)) != "WORK":
            continue
        emp = data.employees.get(emp_id)
        if emp is None:
            continue
        result = compute_credit(emp.comp_off_eligible, bp_ids, d, data.holidays, data.comp_off_rules)
        if result:
            out.append((emp_id, d, result))
    return out


# ---------------------------------------------------------------------------
# Saving to the database
# ---------------------------------------------------------------------------

@dataclass
class GenerationSummary:
    roster: Roster
    findings: list
    projected_credits: list

    def _count(self, severity):
        return sum(1 for f in self.findings if f.severity == severity)

    @property
    def errors(self):
        return self._count("ERROR")

    @property
    def warnings(self):
        return self._count("WARNING")

    @property
    def infos(self):
        return self._count("INFO")


@transaction.atomic
def generate_roster(year, month, user=None):
    """Generate (or regenerate) the DRAFT roster for a month, validate it, and save everything.

    Days that were locked in the editor are kept exactly as they were.
    """
    roster, created = Roster.objects.get_or_create(year=year, month=month)
    if roster.status == Roster.Status.PUBLISHED:
        raise ValueError("This roster is published. Unpublish it before regenerating.")

    locked_entries, locked_assignments = {}, []
    if not created:
        roster.version += 1
        roster.save()
        locked_entries = {
            (e.employee_id, e.date): e.status
            for e in RosterEntry.objects.filter(roster=roster, is_locked=True)
        }
        locked_assignments = [
            AssignmentInfo(a.employee_id, a.brand_process_id, a.date, a.shift_id, a.source)
            for a in RosterAssignment.objects.filter(roster=roster, is_locked=True)
        ]

    data = load_planning_data(year, month)
    state = generate(data, locked_entries=locked_entries, locked_assignments=locked_assignments)
    kept = {key for key in locked_entries if key in state.entries}

    RosterEntry.objects.filter(roster=roster).delete()
    RosterAssignment.objects.filter(roster=roster).delete()
    RosterEntry.objects.bulk_create([
        RosterEntry(
            roster=roster, employee_id=emp_id, date=d, status=status,
            is_manual=(emp_id, d) in kept, is_locked=(emp_id, d) in kept,
        )
        for (emp_id, d), status in sorted(state.entries.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ])
    RosterAssignment.objects.bulk_create([
        RosterAssignment(
            roster=roster, date=a.date, employee_id=a.employee_id, brand_process_id=a.bp_id,
            shift_id=a.shift_id, source=a.source,
            is_locked=(a.employee_id, a.date) in kept,
        )
        for a in state.assignments
    ])

    findings = validate_roster(roster)
    summary = GenerationSummary(roster, findings, project_credits(data, state))
    AuditLog.objects.create(
        roster=roster, user=user, action="GENERATE",
        details={
            "version": roster.version, "errors": summary.errors,
            "warnings": summary.warnings, "assignments": len(state.assignments),
            "locked_days_kept": len(kept),
        },
    )
    return summary