from datetime import date, time
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from roster.engine.compoff import CreditInfo, RuleInfo
from roster.engine.demand import (
    Allocation, BPInfo, EmpInfo, LeaveInfo, PlanningData, RedemptionInfo,
    WeeklyOffInfo, load_planning_data, month_dates,
)
from roster.engine.state import AssignmentInfo, RosterState
from roster.engine.validator import shifts_overlap, validate, validate_roster
from roster.models import Issue, Roster

JAN = month_dates(2027, 1)
SHIFTS = {1: (time(9, 0), time(18, 0)), 2: (time(14, 0), time(22, 0)), 3: (time(6, 0), time(14, 0))}
JAN3 = date(2027, 1, 3)    # Sunday
JAN5 = date(2027, 1, 5)    # Tuesday
JAN6 = date(2027, 1, 6)
JAN10 = date(2027, 1, 10)  # Sunday


def make_emp(i, **kw):
    return EmpInfo(
        id=i, code=f"E{i}", name=f"Emp{i}", pod_id=1,
        weekly_offs_per_week=kw.get("offs", 1),
        max_consecutive_days=kw.get("max_consec", 6),
        comp_off_eligible=kw.get("eligible", True),
    )


def make_bp(i, cal="ALL_365", min_cov=1, shift_id=1, dedicated=False):
    return BPInfo(
        id=i, brand=f"Brand{i}", process="CS", calendar_type=cal,
        min_coverage=min_cov, shift_id=shift_id, dedicated_shift=dedicated,
    )


def make_data(bps, emps, allocs, **extra):
    return PlanningData(
        year=2027, month=1, holidays=extra.get("holidays", set()),
        bps={b.id: b for b in bps}, employees={e.id: e for e in emps},
        allocations=[Allocation(*a) for a in allocs],
        comp_off_rules=extra.get("rules", {}),
        leaves=extra.get("leaves", []), redemptions=extra.get("redemptions", []),
        credits=extra.get("credits", {}),
        weekly_off_rules=extra.get("weekly_off_rules", {}), shifts=SHIFTS,
    )


def auto_state(data, overrides=None):
    """Everyone works every day unless overridden, covering all core processes that operate."""
    overrides = overrides or {}
    state = RosterState()
    for emp in data.employees.values():
        for d in JAN:
            status = overrides.get((emp.id, d), "WORK")
            state.entries[(emp.id, d)] = status
            if status != "WORK":
                continue
            for al in data.allocations_for_employee(emp.id, roles=("PRIMARY", "SHARED")):
                bp = data.bps[al.bp_id]
                if bp.operates_on(d, data.holidays):
                    state.assignments.append(AssignmentInfo(emp.id, bp.id, d, bp.shift_id))
    return state


def on(findings, issue_type, d):
    return [f for f in findings if f.issue_type == issue_type and f.date == d]


def of_type(findings, issue_type):
    return [f for f in findings if f.issue_type == issue_type]


class ShiftOverlapTests(SimpleTestCase):
    def test_overlapping(self):
        self.assertTrue(shifts_overlap(SHIFTS[1], SHIFTS[2]))

    def test_touching_shifts_do_not_overlap(self):
        self.assertFalse(shifts_overlap(SHIFTS[3], SHIFTS[2]))

    def test_overnight_shift(self):
        night = (time(22, 0), time(6, 0))
        self.assertFalse(shifts_overlap(night, SHIFTS[2]))
        self.assertTrue(shifts_overlap(night, (time(21, 0), time(23, 0))))


class CoverageTests(SimpleTestCase):
    def test_fully_covered(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        findings = validate(data, auto_state(data))
        self.assertEqual(of_type(findings, "NO_COVERAGE"), [])
        self.assertEqual(of_type(findings, "UNDERSTAFFED"), [])

    def test_no_coverage_when_only_employee_is_off(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        findings = validate(data, auto_state(data, {(1, JAN5): "WEEKOFF"}))
        found = on(findings, "NO_COVERAGE", JAN5)
        self.assertEqual(len(found), 1)
        self.assertIn("Emp1", found[0].message)
        self.assertIn("weekly off", found[0].message)

    def test_understaffed(self):
        data = make_data(
            [make_bp(1, min_cov=2)], [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 1, "SHARED", 2)],
        )
        findings = validate(data, auto_state(data, {(2, JAN6): "LEAVE"}))
        self.assertEqual(len(on(findings, "UNDERSTAFFED", JAN6)), 1)
        self.assertEqual(of_type(findings, "NO_COVERAGE"), [])

    def test_closed_day_needs_no_coverage(self):
        data = make_data([make_bp(1, cal="NO_SUN_HOLIDAYS")], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        findings = validate(data, auto_state(data, {(1, JAN3): "WEEKOFF"}))
        self.assertEqual(on(findings, "NO_COVERAGE", JAN3), [])

    def test_suggestion_names_moveable_off_and_ready_backup(self):
        data = make_data(
            [make_bp(1)], [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 1, "BACKUP", 1)],
        )
        findings = validate(data, auto_state(data, {(1, JAN5): "WEEKOFF"}))
        suggestion = on(findings, "NO_COVERAGE", JAN5)[0].suggestion
        self.assertIn("Move the weekly off of Emp1", suggestion)
        self.assertIn("Emp2", suggestion)

    def test_fixed_off_is_not_suggested_for_moving(self):
        data = make_data(
            [make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)],
            weekly_off_rules={1: WeeklyOffInfo([1], True)},
        )
        findings = validate(data, auto_state(data, {(1, JAN5): "WEEKOFF"}))
        self.assertNotIn("Move the weekly off", on(findings, "NO_COVERAGE", JAN5)[0].suggestion)


class AssignmentRuleTests(SimpleTestCase):
    def test_assignment_on_closed_process(self):
        data = make_data([make_bp(1, cal="NO_SUN_HOLIDAYS")], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        state = auto_state(data)
        state.assignments.append(AssignmentInfo(1, 1, JAN3, 1))
        self.assertEqual(len(on(validate(data, state), "ASSIGNMENT_NOT_OPERATING", JAN3)), 1)

    def test_assignment_on_non_work_day(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        state = auto_state(data, {(1, JAN5): "WEEKOFF"})
        state.assignments.append(AssignmentInfo(1, 1, JAN5, 1))
        self.assertEqual(len(on(validate(data, state), "ASSIGNMENT_ON_NON_WORK_DAY", JAN5)), 1)

    def test_dedicated_shift_overlap(self):
        data = make_data(
            [make_bp(1, shift_id=1, dedicated=True), make_bp(2, shift_id=2)],
            [make_emp(1)], [(1, 1, "PRIMARY", 1), (1, 2, "PRIMARY", 1)],
        )
        findings = validate(data, auto_state(data))
        self.assertEqual(len(on(findings, "SHIFT_OVERLAP", JAN5)), 1)

    def test_no_overlap_error_without_dedicated_shift(self):
        data = make_data(
            [make_bp(1, shift_id=1), make_bp(2, shift_id=2)],
            [make_emp(1)], [(1, 1, "PRIMARY", 1), (1, 2, "PRIMARY", 1)],
        )
        self.assertEqual(of_type(validate(data, auto_state(data)), "SHIFT_OVERLAP"), [])

    def test_too_many_brands(self):
        bps = [make_bp(i) for i in range(1, 5)]
        data = make_data(bps, [make_emp(1)], [(1, i, "PRIMARY", 1) for i in range(1, 5)])
        self.assertEqual(len(on(validate(data, auto_state(data)), "TOO_MANY_BRANDS", JAN5)), 1)

    def test_idle_day_for_core_employee_but_not_for_backup_only(self):
        data = make_data(
            [make_bp(1, cal="NO_SUN_HOLIDAYS")], [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 1, "BACKUP", 1)],
        )
        findings = validate(data, auto_state(data))
        self.assertEqual(len(on(findings, "IDLE_WORK_DAY", JAN3)), 1)
        self.assertEqual([f for f in of_type(findings, "IDLE_WORK_DAY") if f.employee_id == 2], [])


class LeaveAndPatternTests(SimpleTestCase):
    def one_person(self, **extra):
        return make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)], **extra)

    def test_working_during_approved_leave(self):
        data = self.one_person(leaves=[LeaveInfo(1, JAN10, date(2027, 1, 11))])
        self.assertEqual(len(of_type(validate(data, auto_state(data)), "WORKING_ON_LEAVE")), 2)

    def test_leave_applied_correctly(self):
        data = self.one_person(leaves=[LeaveInfo(1, JAN10, date(2027, 1, 11))])
        state = auto_state(data, {(1, JAN10): "LEAVE", (1, date(2027, 1, 11)): "LEAVE"})
        self.assertEqual(of_type(validate(data, state), "WORKING_ON_LEAVE"), [])

    def test_fixed_weekly_off_violated(self):
        data = self.one_person(weekly_off_rules={1: WeeklyOffInfo([6], True)})
        self.assertEqual(len(on(validate(data, auto_state(data)), "FIXED_OFF_VIOLATED", JAN3)), 1)

    def test_fixed_weekly_off_respected(self):
        data = self.one_person(weekly_off_rules={1: WeeklyOffInfo([6], True)})
        findings = validate(data, auto_state(data, {(1, JAN3): "WEEKOFF"}))
        self.assertEqual(on(findings, "FIXED_OFF_VIOLATED", JAN3), [])

    def test_preference_not_honoured_is_only_a_warning(self):
        data = self.one_person(weekly_off_rules={1: WeeklyOffInfo([6], False)})
        findings = validate(data, auto_state(data, {(1, JAN5): "WEEKOFF"}))
        found = on(findings, "PREFERENCE_NOT_HONOURED", JAN5)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, "WARNING")

    def test_preference_honoured(self):
        data = self.one_person(weekly_off_rules={1: WeeklyOffInfo([6], False)})
        findings = validate(data, auto_state(data, {(1, JAN10): "WEEKOFF"}))
        self.assertEqual(of_type(findings, "PREFERENCE_NOT_HONOURED"), [])

    def test_missing_weekly_off_in_each_full_week(self):
        data = self.one_person()
        self.assertEqual(len(of_type(validate(data, auto_state(data)), "WEEKLY_OFF_MISSING")), 4)

    def test_extra_weekly_off(self):
        data = self.one_person()
        findings = validate(data, auto_state(data, {(1, JAN5): "WEEKOFF", (1, JAN6): "WEEKOFF"}))
        self.assertEqual(len(of_type(findings, "EXTRA_WEEKOFF")), 1)

    def test_max_consecutive_days(self):
        data = self.one_person()
        findings = validate(data, auto_state(data))
        self.assertEqual(len(on(findings, "MAX_CONSECUTIVE_DAYS", date(2027, 1, 7))), 1)


class CompOffValidationTests(SimpleTestCase):
    def one_person(self, **extra):
        emp = make_emp(1, eligible=extra.pop("eligible", True))
        return make_data([make_bp(1)], [emp], [(1, 1, "PRIMARY", 1)], **extra)

    def test_comp_off_without_credit(self):
        data = self.one_person()
        findings = validate(data, auto_state(data, {(1, JAN5): "COMPOFF"}))
        self.assertEqual(len(on(findings, "COMPOFF_NO_CREDIT", JAN5)), 1)

    def test_comp_off_with_available_credit(self):
        credits = {1: [CreditInfo(1, Decimal("1.0"), date(2027, 2, 1), "AVAILABLE")]}
        data = self.one_person(credits=credits)
        findings = validate(data, auto_state(data, {(1, JAN5): "COMPOFF"}))
        self.assertEqual(of_type(findings, "COMPOFF_NO_CREDIT"), [])
        self.assertEqual(len(of_type(findings, "COMPOFF_NOT_RECORDED")), 1)

    def test_approved_redemption_without_credit(self):
        data = self.one_person(redemptions=[RedemptionInfo(1, 1, JAN5, None)])
        findings = validate(data, auto_state(data, {(1, JAN5): "COMPOFF"}))
        self.assertEqual(len(on(findings, "COMPOFF_NO_CREDIT", JAN5)), 1)

    def test_approved_redemption_with_valid_credit(self):
        credits = {1: [CreditInfo(1, Decimal("1.0"), date(2027, 2, 1), "USED")]}
        data = self.one_person(credits=credits, redemptions=[RedemptionInfo(1, 1, JAN5, 1)])
        findings = validate(data, auto_state(data, {(1, JAN5): "COMPOFF"}))
        self.assertEqual(of_type(findings, "COMPOFF_NO_CREDIT"), [])
        self.assertEqual(of_type(findings, "COMPOFF_CREDIT_INVALID"), [])

    def test_redemption_with_expired_credit(self):
        credits = {1: [CreditInfo(1, Decimal("1.0"), date(2027, 1, 1), "USED")]}
        data = self.one_person(credits=credits, redemptions=[RedemptionInfo(1, 1, JAN5, 1)])
        findings = validate(data, auto_state(data, {(1, JAN5): "COMPOFF"}))
        self.assertEqual(len(on(findings, "COMPOFF_CREDIT_INVALID", JAN5)), 1)

    def test_working_on_approved_comp_off_day(self):
        credits = {1: [CreditInfo(1, Decimal("1.0"), date(2027, 2, 1), "USED")]}
        data = self.one_person(credits=credits, redemptions=[RedemptionInfo(1, 1, JAN5, 1)])
        findings = validate(data, auto_state(data))
        self.assertEqual(len(on(findings, "WORKING_ON_COMPOFF_DAY", JAN5)), 1)

    def test_holiday_work_earns_credit(self):
        rules = {(None, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.0"), 60)}
        data = self.one_person(holidays={date(2027, 1, 1)}, rules=rules)
        findings = validate(data, auto_state(data))
        self.assertEqual(len(of_type(findings, "COMPOFF_EARNED")), 1)

    def test_holiday_work_by_ineligible_employee_warns(self):
        rules = {(None, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.0"), 60)}
        data = self.one_person(holidays={date(2027, 1, 1)}, rules=rules, eligible=False)
        findings = validate(data, auto_state(data))
        self.assertEqual(len(of_type(findings, "COMPOFF_NOT_ELIGIBLE")), 1)

    def test_holiday_work_with_no_credit_rule(self):
        rules = {(None, "PUBLIC_HOLIDAY"): RuleInfo(False, Decimal("1.0"), 60)}
        data = self.one_person(holidays={date(2027, 1, 1)}, rules=rules)
        findings = validate(data, auto_state(data))
        self.assertEqual(len(of_type(findings, "NO_COMPOFF_CREDIT")), 1)


class SeededDataTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())

    def test_empty_roster_is_reported_and_saved(self):
        roster = Roster.objects.create(year=2027, month=1)
        findings = validate_roster(roster)
        self.assertEqual([f.issue_type for f in findings], ["EMPTY_ROSTER"])
        self.assertEqual(Issue.objects.filter(roster=roster).count(), 1)

    def test_loader_reads_availability_data(self):
        data = load_planning_data(2027, 1)
        self.assertEqual(len(data.leaves), 2)          # two APPROVED January leaves
        self.assertEqual(len(data.redemptions), 0)     # the sample comp-off is in December
        self.assertEqual(len(data.credits), 4)         # four employees hold credits
        self.assertEqual(len(data.weekly_off_rules), 21)
        self.assertEqual(len(data.shifts), 3)