from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from roster.engine.demand import (
    BPInfo, PlanningData, build_demand, employee_is_needed,
    is_operating, load_planning_data,
)

HOLIDAYS = {date(2027, 1, 1)}   # a Friday
SUNDAY = date(2027, 1, 3)
TUESDAY = date(2027, 1, 5)


class OperatingCalendarTests(SimpleTestCase):
    def test_365_operates_every_day(self):
        for d in (date(2027, 1, 1), SUNDAY, TUESDAY):
            self.assertTrue(is_operating("ALL_365", d, HOLIDAYS))

    def test_no_holidays_calendar(self):
        self.assertTrue(is_operating("NO_HOLIDAYS", SUNDAY, HOLIDAYS))
        self.assertFalse(is_operating("NO_HOLIDAYS", date(2027, 1, 1), HOLIDAYS))

    def test_no_sundays_or_holidays_calendar(self):
        self.assertFalse(is_operating("NO_SUN_HOLIDAYS", SUNDAY, HOLIDAYS))
        self.assertFalse(is_operating("NO_SUN_HOLIDAYS", date(2027, 1, 1), HOLIDAYS))
        self.assertTrue(is_operating("NO_SUN_HOLIDAYS", TUESDAY, HOLIDAYS))

    def test_unknown_calendar_type_raises(self):
        with self.assertRaises(ValueError):
            is_operating("SOMETHING_ELSE", TUESDAY, HOLIDAYS)


class RequiredCoverageTests(SimpleTestCase):
    def make_bp(self, calendar_type="ALL_365"):
        return BPInfo(
            id=1, brand="B", process="CS", calendar_type=calendar_type,
            min_coverage=1, shift_id=1,
            weekday_min={4: 2},                 # Fridays need 2
            date_min={date(2027, 1, 15): 3},    # a special Friday needs 3
        )

    def test_default_minimum(self):
        self.assertEqual(self.make_bp().required_on(TUESDAY, HOLIDAYS), 1)

    def test_weekday_override(self):
        self.assertEqual(self.make_bp().required_on(date(2027, 1, 8), HOLIDAYS), 2)

    def test_date_override_beats_weekday_override(self):
        self.assertEqual(self.make_bp().required_on(date(2027, 1, 15), HOLIDAYS), 3)

    def test_closed_day_requires_nobody(self):
        bp = self.make_bp("NO_SUN_HOLIDAYS")
        self.assertEqual(bp.required_on(SUNDAY, HOLIDAYS), 0)


class BuildDemandTests(SimpleTestCase):
    def test_operating_days_in_a_month(self):
        bp = BPInfo(id=1, brand="B", process="CS", calendar_type="NO_SUN_HOLIDAYS",
                    min_coverage=1, shift_id=1)
        data = PlanningData(year=2027, month=1, holidays=HOLIDAYS, bps={1: bp},
                            employees={}, allocations=[], comp_off_rules={})
        demand = build_demand(data)
        # January 2027: 31 days - 5 Sundays - 1 holiday (Fri 1 Jan) = 25
        self.assertEqual(len(demand), 25)
        self.assertNotIn((1, SUNDAY), demand)


class SeededDataTests(TestCase):
    """Runs the engine against the real sample data."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        cls.data = load_planning_data(2027, 1)

    def bp(self, brand, process):
        return next(
            b for b in self.data.bps.values()
            if b.brand == brand and b.process == process
        )

    def emp(self, code):
        return next(e for e in self.data.employees.values() if e.code == code)

    def test_loaded_counts(self):
        self.assertEqual(len(self.data.bps), 34)
        self.assertEqual(len(self.data.employees), 31)

    def test_zenith_cs_runs_on_holidays_and_needs_two_on_fridays(self):
        bp = self.bp("Zenith Wearables", "Customer Support")
        self.assertTrue(bp.operates_on(date(2027, 1, 1), self.data.holidays))
        self.assertEqual(bp.required_on(date(2027, 1, 8), self.data.holidays), 2)
        self.assertEqual(bp.required_on(date(2027, 1, 5), self.data.holidays), 1)

    def test_kiddo_cs_closed_on_sundays_and_holidays(self):
        bp = self.bp("Kiddo Toys", "Customer Support")
        self.assertFalse(bp.operates_on(date(2027, 1, 3), self.data.holidays))
        self.assertFalse(bp.operates_on(date(2027, 1, 26), self.data.holidays))
        self.assertTrue(bp.operates_on(date(2027, 1, 4), self.data.holidays))

    def test_spiceroute_runs_sundays_but_not_holidays(self):
        bp = self.bp("SpiceRoute Foods", "Customer Support")
        self.assertTrue(bp.operates_on(date(2027, 1, 3), self.data.holidays))
        self.assertFalse(bp.operates_on(date(2027, 1, 1), self.data.holidays))

    def test_glowbar_acc_date_override(self):
        bp = self.bp("Glowbar Skincare", "Abandoned Cart Conversion")
        self.assertEqual(bp.required_on(date(2027, 1, 15), self.data.holidays), 2)
        self.assertEqual(bp.required_on(date(2027, 1, 12), self.data.holidays), 1)

    def test_employee_is_needed(self):
        meera = self.emp("E005").id    # Kiddo Toys, closed Sundays
        kabir = self.emp("E004").id    # FitFuel CS, 365 days
        floater = self.emp("E009").id  # backup only
        self.assertFalse(employee_is_needed(self.data, meera, date(2027, 1, 3)))
        self.assertTrue(employee_is_needed(self.data, meera, date(2027, 1, 4)))
        self.assertTrue(employee_is_needed(self.data, kabir, date(2027, 1, 1)))
        self.assertFalse(employee_is_needed(self.data, floater, date(2027, 1, 4)))