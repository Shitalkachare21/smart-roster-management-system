import calendar
from dataclasses import dataclass, field
from datetime import date

from availability.models import CompOffCredit, CompOffRedemption, Leave, WeeklyOffRule
from organization.models import BrandProcess, Employee, ProcessAllocation, Shift
from rules.models import CompOffRule, CoverageOverride, Holiday

from .compoff import CreditInfo, RuleInfo

CalendarType = BrandProcess.CalendarType
Role = ProcessAllocation.Role


# ---------- Pure functions (no database) ----------

def month_dates(year, month):
    days_in_month = calendar.monthrange(year, month)[1]
    return [date(year, month, day) for day in range(1, days_in_month + 1)]


def is_operating(calendar_type, d, holidays):
    """Does a brand-process with this calendar type operate on date d?"""
    if calendar_type == CalendarType.ALL_365:
        return True
    if calendar_type not in (CalendarType.NO_HOLIDAYS, CalendarType.NO_SUN_HOLIDAYS):
        raise ValueError(f"Unknown calendar type: {calendar_type}")
    if d in holidays:
        return False
    if calendar_type == CalendarType.NO_SUN_HOLIDAYS and d.weekday() == 6:
        return False
    return True


# ---------- Plain data holders ----------

@dataclass
class BPInfo:
    id: int
    brand: str
    process: str
    calendar_type: str
    min_coverage: int
    shift_id: int
    dedicated_shift: bool = False
    weekday_min: dict = field(default_factory=dict)  # weekday number -> minimum
    date_min: dict = field(default_factory=dict)     # specific date -> minimum

    @property
    def label(self):
        return f"{self.brand} - {self.process}"

    def operates_on(self, d, holidays):
        return is_operating(self.calendar_type, d, holidays)

    def required_on(self, d, holidays):
        """People needed on date d (0 if the process is closed that day).

        Priority: specific date override > weekday override > default minimum.
        """
        if not self.operates_on(d, holidays):
            return 0
        if d in self.date_min:
            return self.date_min[d]
        if d.weekday() in self.weekday_min:
            return self.weekday_min[d.weekday()]
        return self.min_coverage


@dataclass
class EmpInfo:
    id: int
    code: str
    name: str
    pod_id: int
    weekly_offs_per_week: int
    max_consecutive_days: int
    comp_off_eligible: bool


@dataclass
class Allocation:
    employee_id: int
    bp_id: int
    role: str
    priority: int


@dataclass
class LeaveInfo:  # NEW
    employee_id: int
    start: date
    end: date


@dataclass
class RedemptionInfo:  # NEW
    id: int
    employee_id: int
    date: date
    credit_id: int = None


@dataclass
class WeeklyOffInfo:  # NEW
    weekdays: list      # 0=Mon ... 6=Sun
    is_fixed: bool


@dataclass
class PlanningData:
    year: int
    month: int
    holidays: set
    bps: dict           # bp_id -> BPInfo
    employees: dict     # employee_id -> EmpInfo
    allocations: list   # list of Allocation
    comp_off_rules: dict  # (bp_id or None, day_type) -> RuleInfo
    leaves: list = field(default_factory=list)            # NEW: approved leaves in the month
    redemptions: list = field(default_factory=list)       # NEW: approved comp-off days in the month
    credits: dict = field(default_factory=dict)           # NEW: employee_id -> [CreditInfo]
    weekly_off_rules: dict = field(default_factory=dict)  # NEW: employee_id -> WeeklyOffInfo
    shifts: dict = field(default_factory=dict)            # NEW: shift_id -> (start_time, end_time)

    @property
    def dates(self):
        return month_dates(self.year, self.month)

    def allocations_for_employee(self, employee_id, roles=None):
        return [
            a for a in self.allocations
            if a.employee_id == employee_id and (roles is None or a.role in roles)
        ]

    def allocations_for_bp(self, bp_id, roles=None):
        found = [
            a for a in self.allocations
            if a.bp_id == bp_id and (roles is None or a.role in roles)
        ]
        return sorted(found, key=lambda a: a.priority)

    def on_leave(self, employee_id, d):  # NEW
        return any(
            lv.employee_id == employee_id and lv.start <= d <= lv.end
            for lv in self.leaves
        )


# ---------- Logic on top of the data ----------

def build_demand(data):
    """Return {(bp_id, date): people_required} for every OPERATING day of the month."""
    demand = {}
    for d in data.dates:
        for bp in data.bps.values():
            if bp.operates_on(d, data.holidays):
                demand[(bp.id, d)] = bp.required_on(d, data.holidays)
    return demand


def employee_is_needed(data, employee_id, d):
    """True if any of the employee's PRIMARY/SHARED processes operates on date d.

    Backup-only people (floaters) are never 'needed' on their own account.
    """
    core_roles = (Role.PRIMARY, Role.SHARED)
    for alloc in data.allocations_for_employee(employee_id, roles=core_roles):
        bp = data.bps.get(alloc.bp_id)
        if bp is not None and bp.operates_on(d, data.holidays):
            return True
    return False


# ---------- Database loader (one pass) ----------

def load_planning_data(year, month):
    holidays = set(Holiday.objects.values_list("date", flat=True))
    dates = month_dates(year, month)
    first, last = dates[0], dates[-1]

    bps = {}
    bp_qs = (
        BrandProcess.objects.filter(is_active=True, brand__is_active=True)
        .select_related("brand", "process")
    )
    for bp in bp_qs:
        bps[bp.id] = BPInfo(
            id=bp.id,
            brand=bp.brand.name,
            process=bp.process.name,
            calendar_type=bp.calendar_type,
            min_coverage=bp.min_coverage,
            shift_id=bp.default_shift_id,
            dedicated_shift=bp.dedicated_shift,
        )

    for ov in CoverageOverride.objects.filter(brand_process_id__in=list(bps)):
        info = bps[ov.brand_process_id]
        if ov.date is not None:
            info.date_min[ov.date] = ov.min_coverage
        else:
            info.weekday_min[ov.weekday] = ov.min_coverage

    employees = {
        e.id: EmpInfo(
            id=e.id, code=e.code, name=e.name, pod_id=e.pod_id,
            weekly_offs_per_week=e.weekly_offs_per_week,
            max_consecutive_days=e.max_consecutive_days,
            comp_off_eligible=e.comp_off_eligible,
        )
        for e in Employee.objects.filter(is_active=True)
    }
    emp_ids = list(employees)

    allocations = [
        Allocation(a.employee_id, a.brand_process_id, a.role, a.priority)
        for a in ProcessAllocation.objects.filter(
            brand_process_id__in=list(bps), employee_id__in=emp_ids,
        )
    ]

    comp_off_rules = {
        (r.brand_process_id, r.day_type): RuleInfo(r.earns_credit, r.credit_value, r.expiry_days)
        for r in CompOffRule.objects.all()
    }

    leaves = [
        LeaveInfo(lv.employee_id, lv.start_date, lv.end_date)
        for lv in Leave.objects.filter(
            status=Leave.Status.APPROVED, start_date__lte=last, end_date__gte=first,
            employee_id__in=emp_ids,
        )
    ]

    redemptions = [
        RedemptionInfo(r.id, r.employee_id, r.date, r.credit_id)
        for r in CompOffRedemption.objects.filter(
            status=CompOffRedemption.Status.APPROVED, date__range=(first, last),
            employee_id__in=emp_ids,
        )
    ]

    credits = {}
    for c in CompOffCredit.objects.filter(employee_id__in=emp_ids):
        credits.setdefault(c.employee_id, []).append(
            CreditInfo(c.id, c.credit_value, c.expires_on, c.status)
        )

    weekly_off_rules = {
        w.employee_id: WeeklyOffInfo(w.weekday_list(), w.is_fixed)
        for w in WeeklyOffRule.objects.filter(employee_id__in=emp_ids)
    }

    shifts = {s.id: (s.start_time, s.end_time) for s in Shift.objects.all()}

    return PlanningData(
        year=year, month=month, holidays=holidays, bps=bps,
        employees=employees, allocations=allocations, comp_off_rules=comp_off_rules,
        leaves=leaves, redemptions=redemptions, credits=credits,
        weekly_off_rules=weekly_off_rules, shifts=shifts,
    )