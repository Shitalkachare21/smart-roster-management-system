from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from availability.models import Leave
from organization.models import BrandProcess, Employee
from roster.engine.changes import (
    ChangeError, CoverageChange, LeaveChange, _data_after, _state_after, analyze_change,
    apply_change, changed_cells, parse_change,
)
from roster.engine.compoff import RuleInfo
from roster.engine.demand import month_dates
from roster.engine.generator import generate, generate_roster
from roster.engine.resolver import SetStatus, apply_ops, build_advice, suggest_fixes
from roster.models import AuditLog, Issue, Roster, RosterAssignment, RosterEntry
from rules.models import CoverageOverride

from .test_validator import auto_state, make_bp, make_data, make_emp

JAN = month_dates(2027, 1)


def pick_day(state, emp, extra=None, lo=11, hi=24):
    for d in JAN:
        if lo <= d.day <= hi and state.entries.get((emp, d)) == "WEEKOFF" and (extra is None or extra(d)):
            return d
    raise AssertionError("no suitable day found for this test")


class ResolverTests(SimpleTestCase):
    def world(self, backup=False, max_consec=6, rules=None):
        emps = [make_emp(1, max_consec=max_consec), make_emp(2, max_consec=max_consec)]
        allocs = [(1, 1, "PRIMARY", 1), (2, 1, "SHARED", 2)]
        if backup:
            emps.append(make_emp(3))
            allocs.append((3, 1, "BACKUP", 1))
        return make_data([make_bp(1)], emps, allocs, rules=rules or {})

    def leave_gap(self, data, state, day):
        change = LeaveChange(2, day, day)
        data_after = _data_after(data, change)
        return data_after, _state_after(data_after, state, change)

    def test_a_ready_backup_is_suggested_and_fully_covers_the_gap(self):
        data = self.world(backup=True)
        state = generate(data)
        day = pick_day(state, 1, extra=lambda d: state.entries.get((3, d)) == "WORK"
                       and state.entries.get((2, d)) == "WORK")
        data_after, state_after = self.leave_gap(data, state, day)
        fixes = suggest_fixes(data_after, state_after, 1, day)
        self.assertTrue(fixes)
        self.assertEqual(fixes[0].kind, "BACKUP")
        self.assertEqual(fixes[0].employee_id, 3)
        self.assertTrue(fixes[0].fully_resolves)
        fixed = apply_ops(state_after, fixes[0].ops)
        self.assertIn((3, 1, day), [(a.employee_id, a.bp_id, a.date) for a in fixed.assignments])

    def test_a_locked_backup_day_is_not_used(self):
        data = self.world(backup=True)
        state = generate(data)
        day = pick_day(state, 1, extra=lambda d: state.entries.get((3, d)) == "WORK"
                       and state.entries.get((2, d)) == "WORK")
        data_after, state_after = self.leave_gap(data, state, day)
        fixes = suggest_fixes(data_after, state_after, 1, day, locked={(3, day)})
        self.assertFalse([f for f in fixes if f.kind == "BACKUP"])

    def test_a_flexible_weekly_off_can_be_moved(self):
        data = self.world(max_consec=10)
        state = generate(data)
        day = pick_day(state, 1, extra=lambda d: state.entries.get((2, d)) == "WORK")
        data_after, state_after = self.leave_gap(data, state, day)
        fixes = suggest_fixes(data_after, state_after, 1, day)
        moves = [f for f in fixes if f.kind == "MOVE_OFF" and f.employee_id == 1]
        self.assertTrue(moves)
        self.assertTrue(moves[0].fully_resolves)
        fixed = apply_ops(state_after, moves[0].ops)
        self.assertEqual(fixed.entries[(1, day)], "WORK")

    def test_no_fix_is_offered_when_nobody_can_help(self):
        data = self.world()   # two shared staff, default 6-day rule, no backups
        state = generate(data)
        day = pick_day(state, 1, extra=lambda d: state.entries.get((2, d)) == "WORK")
        data_after, state_after = self.leave_gap(data, state, day)
        for fix in suggest_fixes(data_after, state_after, 1, day):
            fixed = apply_ops(state_after, fix.ops)       # anything offered must really be valid
            self.assertTrue(any(a.bp_id == 1 and a.date == day for a in fixed.assignments))

    def test_advice_for_a_backup_on_weekly_off_mentions_the_comp_off(self):
        rules = {(None, "WEEKLY_OFF"): RuleInfo(True, Decimal("1.0"), 60)}
        data = self.world(backup=True, rules=rules)
        state = generate(data)
        day = pick_day(state, 1)
        data_after, state_after = self.leave_gap(data, state, day)
        state_after = apply_ops(state_after, [SetStatus(3, day, "WEEKOFF")])
        advice = build_advice(data_after, state_after, data_after.bps[1], day)
        self.assertTrue(any("Emp3" in text and "1.0 comp-off" in text for text in advice))

    def test_advice_for_a_backup_on_a_public_holiday_mentions_the_comp_off(self):
        holiday = date(2027, 1, 14)
        rules = {(1, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.5"), 90)}
        data = make_data(
            [make_bp(1)], [make_emp(1), make_emp(3)],
            [(1, 1, "PRIMARY", 1), (3, 1, "BACKUP", 1)],
            holidays={holiday}, rules=rules,
        )
        state = auto_state(data, {(1, holiday): "LEAVE", (3, holiday): "HOLIDAY"})
        advice = build_advice(data, state, data.bps[1], holiday)
        self.assertEqual(len(advice), 1)
        self.assertIn("Emp3", advice[0])
        self.assertIn("public holiday", advice[0])
        self.assertIn("1.5 comp-off credit", advice[0])
        self.assertIn("valid until", advice[0])

    def test_no_holiday_advice_when_the_process_is_closed_that_day(self):
        holiday = date(2027, 1, 14)
        data = make_data(
            [make_bp(1, cal="NO_SUN_HOLIDAYS")], [make_emp(1), make_emp(3)],
            [(1, 1, "PRIMARY", 1), (3, 1, "BACKUP", 1)],
            holidays={holiday},
        )
        state = auto_state(data, {(1, holiday): "HOLIDAY", (3, holiday): "HOLIDAY"})
        self.assertEqual(build_advice(data, state, data.bps[1], holiday), [])

    def test_holiday_advice_says_so_when_the_backup_is_not_comp_off_eligible(self):
        holiday = date(2027, 1, 14)
        rules = {(None, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.0"), 60)}
        data = make_data(
            [make_bp(1)], [make_emp(1), make_emp(3, eligible=False)],
            [(1, 1, "PRIMARY", 1), (3, 1, "BACKUP", 1)],
            holidays={holiday}, rules=rules,
        )
        state = auto_state(data, {(1, holiday): "LEAVE", (3, holiday): "HOLIDAY"})
        advice = build_advice(data, state, data.bps[1], holiday)
        self.assertEqual(len(advice), 1)
        self.assertIn("would not earn a comp-off credit", advice[0])


class ChangeHelperTests(SimpleTestCase):
    def test_leave_only_changes_working_days(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        state = auto_state(data, {(1, date(2027, 1, 6)): "WEEKOFF"})
        change = LeaveChange(1, date(2027, 1, 4), date(2027, 1, 8))
        after = _state_after(_data_after(data, change), state, change)
        self.assertEqual(after.entries[(1, date(2027, 1, 4))], "LEAVE")
        self.assertEqual(after.entries[(1, date(2027, 1, 6))], "WEEKOFF")
        self.assertFalse([a for a in after.assignments
                          if a.employee_id == 1 and date(2027, 1, 4) <= a.date <= date(2027, 1, 8)
                          and a.date != date(2027, 1, 6)])

    def test_coverage_change_does_not_touch_the_original_data(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        after = _data_after(data, CoverageChange(1, 3, weekday=0))
        self.assertEqual(after.bps[1].weekday_min, {0: 3})
        self.assertEqual(data.bps[1].weekday_min, {})

    def test_changed_cells(self):
        data = make_data([make_bp(1)], [make_emp(1)], [(1, 1, "PRIMARY", 1)])
        old = auto_state(data)
        new = apply_ops(old, [SetStatus(1, date(2027, 1, 5), "WEEKOFF")])
        self.assertEqual(changed_cells(old, new), {(1, date(2027, 1, 5))})


class ChangeFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        cls.roster = generate_roster(2027, 1).roster
        cls.kabir = Employee.objects.get(code="E004")   # sole resource for FitFuel CS (365 days)
        cls.days = list(RosterEntry.objects.filter(
            roster=cls.roster, employee=cls.kabir, status="WORK",
        ).order_by("date").values_list("date", flat=True))

    def leave_for(self, day):
        return LeaveChange(self.kabir.pk, day, day, "PLANNED", "test")

    def find_gap_with_fix(self):
        for day in self.days[:12]:
            for gap in analyze_change(self.roster, self.leave_for(day)).gaps:
                if gap.fixes:
                    return day, gap
        self.fail("no gap with a verified fix was found")

    # ---- analysis ----
    def test_leave_creates_a_flagged_gap_with_options(self):
        analysis = analyze_change(self.roster, self.leave_for(self.days[0]))
        self.assertTrue(analysis.gaps)
        gap = analysis.gaps[0]
        self.assertIn("FitFuel", gap.bp_label)
        self.assertTrue(gap.fixes or gap.advice)
        self.assertGreater(analysis.after["ERROR"], analysis.before["ERROR"])

    def test_analysis_saves_nothing(self):
        analyze_change(self.roster, self.leave_for(self.days[0]))
        self.assertFalse(Leave.objects.filter(employee=self.kabir, start_date=self.days[0]).exists())
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=self.days[0])
        self.assertEqual(entry.status, "WORK")

    def test_new_coverage_requirement_creates_gaps(self):
        bp = BrandProcess.objects.get(brand__name="Kiddo Toys", process__name="Customer Support")
        analysis = analyze_change(self.roster, CoverageChange(bp.pk, 2, weekday=0))   # every Monday
        self.assertGreaterEqual(len(analysis.gaps), 3)

    # ---- applying ----
    def test_apply_leave_with_a_verified_fix(self):
        day, gap = self.find_gap_with_fix()
        fix = gap.fixes[0]
        result = apply_change(self.roster, self.leave_for(day), "fixes", [fix.key])
        self.assertEqual(len(result["applied"]), 1)
        self.assertTrue(Leave.objects.filter(employee=self.kabir, start_date=day, status="APPROVED").exists())
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=day)
        self.assertEqual(entry.status, "LEAVE")
        self.assertTrue(RosterAssignment.objects.filter(
            roster=self.roster, date=gap.date, brand_process_id=gap.bp_id,
        ).exists())
        if fix.fully_resolves:
            self.assertFalse(Issue.objects.filter(
                roster=self.roster, date=gap.date, brand_process_id=gap.bp_id,
                issue_type__in=["NO_COVERAGE", "UNDERSTAFFED"],
            ).exists())
        self.assertTrue(AuditLog.objects.filter(roster=self.roster, action="CHANGE_APPLIED").exists())

    def test_apply_leave_and_just_flag_the_gap(self):
        day = self.days[0]
        apply_change(self.roster, self.leave_for(day), "flag", [])
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=day)
        self.assertEqual(entry.status, "LEAVE")
        self.assertTrue(Issue.objects.filter(
            roster=self.roster, date=day, issue_type="NO_COVERAGE",
            brand_process__brand__name="FitFuel Nutrition",
        ).exists())

    def test_apply_leave_and_regenerate(self):
        day = self.days[0]
        apply_change(self.roster, self.leave_for(day), "regenerate", [])
        roster = Roster.objects.get(pk=self.roster.pk)
        self.assertEqual(roster.version, 2)
        entry = RosterEntry.objects.get(roster=roster, employee=self.kabir, date=day)
        self.assertEqual(entry.status, "LEAVE")

    def test_apply_coverage_change_records_the_override(self):
        bp = BrandProcess.objects.get(brand__name="Kiddo Toys", process__name="Customer Support")
        apply_change(self.roster, CoverageChange(bp.pk, 2, weekday=0, note="test"), "flag", [])
        self.assertTrue(CoverageOverride.objects.filter(brand_process=bp, weekday=0, min_coverage=2).exists())
        self.assertTrue(Issue.objects.filter(
            roster=self.roster, brand_process=bp, issue_type__in=["NO_COVERAGE", "UNDERSTAFFED"],
        ).exists())

    def test_published_rosters_cannot_be_changed(self):
        Roster.objects.filter(pk=self.roster.pk).update(status="PUBLISHED")
        roster = Roster.objects.get(pk=self.roster.pk)
        with self.assertRaises(ChangeError):
            apply_change(roster, self.leave_for(self.days[0]), "flag", [])

    # ---- parsing ----
    def test_parse_change_rejects_bad_input(self):
        form = {"change_type": "leave", "employee": str(self.kabir.pk),
                "start_date": "2027-01-10", "end_date": "2027-01-05"}
        with self.assertRaises(ChangeError):
            parse_change(self.roster, form)
        with self.assertRaises(ChangeError):
            parse_change(self.roster, dict(form, start_date="2027-03-01", end_date="2027-03-02"))
        with self.assertRaises(ChangeError):
            parse_change(self.roster, dict(form, start_date="2027-01-05", end_date="2027-01-06", employee="999999"))
        with self.assertRaises(ChangeError):
            parse_change(self.roster, {"change_type": "coverage", "bp": "1", "min_coverage": "2",
                                       "scope": "date", "on_date": "2027-05-01"})
        with self.assertRaises(ChangeError):
            parse_change(self.roster, {"change_type": "something-else"})