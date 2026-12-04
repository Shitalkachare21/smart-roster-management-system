from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from roster.engine.compoff import RuleInfo
from roster.engine.demand import LeaveInfo, RedemptionInfo, WeeklyOffInfo, month_dates
from roster.engine.generator import generate, generate_roster, project_credits, solve_off_days
from roster.engine.validator import validate
from roster.models import Issue, Roster, RosterAssignment, RosterEntry

from .test_validator import make_bp, make_data, make_emp

from roster.engine.state import AssignmentInfo

DAYS = month_dates(2027, 1)
SUNDAYS = {d for d in DAYS if d.weekday() == 6}
JAN1 = date(2027, 1, 1)
JAN5 = date(2027, 1, 5)
JAN11 = date(2027, 1, 11)
JAN12 = date(2027, 1, 12)
FULL_WEEKS = [DAYS[i:i + 7] for i, d in enumerate(DAYS) if d.weekday() == 0 and i + 6 < len(DAYS)]


def longest_work_run(days, rest):
    best = run = 0
    for d in days:
        if d in rest:
            run = 0
        else:
            run += 1
            best = max(best, run)
    return best


def errors_of(findings):
    return [f for f in findings if f.severity == "ERROR"]


class SolveOffDaysTests(SimpleTestCase):
    def test_prefers_cheap_days_and_respects_run_limit(self):
        off_cost = {d: (10 if d.weekday() == 6 else 100) for d in DAYS}
        work_cost = {d: 0 for d in DAYS}
        offs = solve_off_days(DAYS, {}, off_cost, work_cost, 1, 6)
        self.assertEqual(offs, SUNDAYS)

    def test_forced_rest_removes_the_need_for_an_off(self):
        off_cost = {d: 50 for d in DAYS}
        work_cost = {d: 0 for d in DAYS}
        offs = solve_off_days(DAYS, {JAN5: "REST"}, off_cost, work_cost, 1, 6)
        self.assertEqual(len(offs), 3)
        self.assertFalse(offs & set(FULL_WEEKS[0]))

    def test_fixed_weekly_offs_mean_no_extra_offs(self):
        forced = {d: "WEEKOFF" for d in SUNDAYS}
        off_cost = {d: 50 for d in DAYS}
        work_cost = {d: 0 for d in DAYS}
        self.assertEqual(solve_off_days(DAYS, forced, off_cost, work_cost, 1, 6), set())

    def test_hard_rules_hold_for_awkward_costs(self):
        off_cost = {d: (d.day * 37) % 90 + 10 for d in DAYS}
        work_cost = {d: (d.day * 11) % 30 for d in DAYS}
        forced = {date(2027, 1, 14): "REST"}
        offs = solve_off_days(DAYS, forced, off_cost, work_cost, 1, 6)
        rest = offs | {date(2027, 1, 14)}
        self.assertLessEqual(longest_work_run(DAYS, rest), 6)
        for week in FULL_WEEKS:
            self.assertTrue(any(d in rest for d in week))


class GeneratorTests(SimpleTestCase):
    def test_single_employee_with_fixed_sunday_off(self):
        data = make_data(
            [make_bp(1, cal="NO_SUN_HOLIDAYS")], [make_emp(1)], [(1, 1, "PRIMARY", 1)],
            weekly_off_rules={1: WeeklyOffInfo([6], True)},
        )
        state = generate(data)
        for d in SUNDAYS:
            self.assertEqual(state.entries[(1, d)], "WEEKOFF")
        self.assertEqual(errors_of(validate(data, state)), [])

    def test_two_shared_staff_never_leave_a_gap(self):
        data = make_data(
            [make_bp(1)], [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 1, "SHARED", 2)],
        )
        state = generate(data)
        self.assertEqual(errors_of(validate(data, state)), [])

    def test_backup_covers_a_primary_weekly_off(self):
        data = make_data(
            [make_bp(1)], [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 1, "BACKUP", 1)],
        )
        state = generate(data)
        self.assertTrue(any(a.source == "BACKUP" for a in state.assignments))
        self.assertEqual(errors_of(validate(data, state)), [])

    def test_leave_without_backup_is_flagged_not_hidden(self):
        data = make_data(
            [make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)],
            leaves=[LeaveInfo(1, JAN11, JAN12)],
        )
        state = generate(data)
        self.assertEqual(state.entries[(1, JAN11)], "LEAVE")
        findings = validate(data, state)
        for d in (JAN11, JAN12):
            self.assertTrue(any(f.issue_type == "NO_COVERAGE" and f.date == d for f in findings))

    def test_holiday_is_off_only_when_the_process_is_closed(self):
        data = make_data(
            [make_bp(1, cal="NO_SUN_HOLIDAYS"), make_bp(2)],
            [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 2, "PRIMARY", 1)],
            holidays={JAN1},
        )
        state = generate(data)
        self.assertEqual(state.entries[(1, JAN1)], "HOLIDAY")
        self.assertEqual(state.entries[(2, JAN1)], "WORK")

    def test_approved_comp_off_is_respected(self):
        data = make_data(
            [make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)],
            redemptions=[RedemptionInfo(1, 1, JAN5, 1)],
        )
        self.assertEqual(generate(data).entries[(1, JAN5)], "COMPOFF")

    def test_locked_entries_are_kept(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        state = generate(data, locked_entries={(1, JAN5): "WEEKOFF"})
        self.assertEqual(state.entries[(1, JAN5)], "WEEKOFF")

    def test_locked_work_day_keeps_exactly_its_own_assignments(self):
        data = make_data(
            [make_bp(1), make_bp(2)], [make_emp(1), make_emp(2)],
            [(1, 1, "PRIMARY", 1), (2, 2, "PRIMARY", 1)],
        )
        locked = AssignmentInfo(1, 2, JAN5, 1, "MANUAL")   # employee 1 is locked onto process 2 only
        state = generate(
            data, locked_entries={(1, JAN5): "WORK"}, locked_assignments=[locked],
        )
        mine = [(a.bp_id, a.source) for a in state.assignments if a.employee_id == 1 and a.date == JAN5]
        self.assertEqual(mine, [(2, "MANUAL")])

    def test_projected_credits_for_holiday_work(self):
        rules = {(None, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.0"), 60)}
        data = make_data(
            [make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)],
            holidays={JAN1}, rules=rules,
        )
        credits = project_credits(data, generate(data))
        self.assertEqual([(c[0], c[1]) for c in credits], [(1, JAN1)])


class GenerateRosterTests(TestCase):
    """Runs the generator against the real sample data."""

    HARD_RULES = {
        "MISSING_ENTRY", "WORKING_ON_LEAVE", "WORKING_ON_COMPOFF_DAY", "FIXED_OFF_VIOLATED",
        "WEEKLY_OFF_MISSING", "MAX_CONSECUTIVE_DAYS", "ASSIGNMENT_ON_NON_WORK_DAY",
        "ASSIGNMENT_NOT_OPERATING", "SHIFT_OVERLAP", "COMPOFF_NO_CREDIT", "COMPOFF_CREDIT_INVALID",
    }

    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())

    def test_generate_january_2027(self):
        summary = generate_roster(2027, 1)
        roster = summary.roster
        self.assertEqual(RosterEntry.objects.filter(roster=roster).count(), 31 * 31)
        self.assertTrue(RosterAssignment.objects.filter(roster=roster).exists())
        self.assertEqual(Issue.objects.filter(roster=roster).count(), len(summary.findings))
        broken = {f.issue_type for f in summary.findings} & self.HARD_RULES
        self.assertEqual(broken, set())

    def test_generate_december_2026_respects_leave_and_handles_the_gap(self):
        summary = generate_roster(2026, 12)
        roster = summary.roster
        broken = {f.issue_type for f in summary.findings} & self.HARD_RULES
        self.assertEqual(broken, set())
        arjun = RosterEntry.objects.get(roster=roster, employee__code="E012", date=date(2026, 12, 28))
        self.assertEqual(arjun.status, "LEAVE")
        covered = RosterAssignment.objects.filter(
            roster=roster, date=date(2026, 12, 28),
            brand_process__brand__name="SpiceRoute Foods", source="BACKUP",
        ).exists()
        flagged = Issue.objects.filter(
            roster=roster, issue_type="NO_COVERAGE", date=date(2026, 12, 28),
            brand_process__brand__name="SpiceRoute Foods",
        ).exists()
        self.assertTrue(covered or flagged)

    def test_regenerating_bumps_version_and_published_rosters_are_protected(self):
        generate_roster(2027, 1)
        summary = generate_roster(2027, 1)
        self.assertEqual(summary.roster.version, 2)
        Roster.objects.filter(pk=summary.roster.pk).update(status="PUBLISHED")
        with self.assertRaises(ValueError):
            generate_roster(2027, 1)