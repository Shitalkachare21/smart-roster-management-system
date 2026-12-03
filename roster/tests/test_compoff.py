from datetime import date, timedelta
from decimal import Decimal

from django.test import SimpleTestCase

from roster.engine.compoff import (
    CreditInfo, RuleInfo, available_balance, classify_day_type,
    compute_credit, pick_credit_for_redemption, usable_credits,
)

HOLIDAY = date(2026, 12, 25)   # Friday
HOLIDAYS = {HOLIDAY}
SUNDAY = date(2026, 12, 6)
TUESDAY = date(2026, 12, 8)

RULES = {
    (None, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.0"), 60),
    (None, "SUNDAY"): RuleInfo(False, Decimal("1.0"), 60),
    (None, "WEEKLY_OFF"): RuleInfo(True, Decimal("1.0"), 60),
    (10, "PUBLIC_HOLIDAY"): RuleInfo(True, Decimal("1.5"), 90),   # premium client
    (20, "PUBLIC_HOLIDAY"): RuleInfo(False, Decimal("1.0"), 60),  # no comp-off by contract
}


class ClassifyDayTypeTests(SimpleTestCase):
    def test_holiday(self):
        self.assertEqual(classify_day_type(HOLIDAY, HOLIDAYS), "PUBLIC_HOLIDAY")

    def test_sunday(self):
        self.assertEqual(classify_day_type(SUNDAY, HOLIDAYS), "SUNDAY")

    def test_ordinary_day(self):
        self.assertIsNone(classify_day_type(TUESDAY, HOLIDAYS))

    def test_worked_weekoff(self):
        self.assertEqual(classify_day_type(TUESDAY, HOLIDAYS, worked_on_weekoff=True), "WEEKLY_OFF")

    def test_holiday_beats_weekoff(self):
        self.assertEqual(
            classify_day_type(HOLIDAY, HOLIDAYS, worked_on_weekoff=True), "PUBLIC_HOLIDAY",
        )


class ComputeCreditTests(SimpleTestCase):
    def test_global_holiday_rule(self):
        result = compute_credit(True, [99], HOLIDAY, HOLIDAYS, RULES)
        self.assertEqual(result.credit_value, Decimal("1.0"))
        self.assertEqual(result.expires_on, HOLIDAY + timedelta(days=60))

    def test_brand_process_rule_overrides_global(self):
        result = compute_credit(True, [10], HOLIDAY, HOLIDAYS, RULES)
        self.assertEqual(result.credit_value, Decimal("1.5"))
        self.assertEqual(result.expires_on, HOLIDAY + timedelta(days=90))

    def test_override_can_switch_credit_off(self):
        self.assertIsNone(compute_credit(True, [20], HOLIDAY, HOLIDAYS, RULES))

    def test_highest_eligible_credit_wins(self):
        result = compute_credit(True, [20, 10, 99], HOLIDAY, HOLIDAYS, RULES)
        self.assertEqual(result.credit_value, Decimal("1.5"))

    def test_ineligible_employee_earns_nothing(self):
        self.assertIsNone(compute_credit(False, [99], HOLIDAY, HOLIDAYS, RULES))

    def test_sunday_work_earns_nothing_by_default(self):
        self.assertIsNone(compute_credit(True, [99], SUNDAY, HOLIDAYS, RULES))

    def test_ordinary_day_earns_nothing(self):
        self.assertIsNone(compute_credit(True, [99], TUESDAY, HOLIDAYS, RULES))

    def test_working_a_weekly_off_earns_credit(self):
        result = compute_credit(True, [99], TUESDAY, HOLIDAYS, RULES, worked_on_weekoff=True)
        self.assertEqual(result.day_type, "WEEKLY_OFF")
        self.assertEqual(result.credit_value, Decimal("1.0"))


class CreditBalanceTests(SimpleTestCase):
    TODAY = date(2026, 12, 10)

    def credits(self):
        return [
            CreditInfo(1, Decimal("1.0"), date(2026, 12, 20), "AVAILABLE"),
            CreditInfo(2, Decimal("1.0"), date(2026, 12, 15), "AVAILABLE"),
            CreditInfo(3, Decimal("1.0"), date(2026, 12, 5), "AVAILABLE"),   # expired
            CreditInfo(4, Decimal("1.0"), date(2026, 12, 30), "USED"),
            CreditInfo(5, Decimal("0.5"), date(2026, 12, 30), "AVAILABLE"),  # half credit
        ]

    def test_available_balance_ignores_expired_and_used(self):
        self.assertEqual(available_balance(self.credits(), self.TODAY), Decimal("2.5"))

    def test_usable_credits_sorted_by_expiry(self):
        ids = [c.id for c in usable_credits(self.credits(), self.TODAY)]
        self.assertEqual(ids, [2, 1])

    def test_pick_credit_takes_earliest_expiring(self):
        self.assertEqual(pick_credit_for_redemption(self.credits(), self.TODAY).id, 2)

    def test_no_usable_credit(self):
        self.assertIsNone(pick_credit_for_redemption([], self.TODAY))