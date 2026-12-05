from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from availability.models import CompOffCredit, CompOffRedemption, Leave
from availability.services import balances, expire_credits
from organization.models import Employee
from roster.engine.generator import generate_roster

from decimal import Decimal


class LeaveScreenTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        generate_roster(2027, 1)
        cls.employee = Employee.objects.get(code="E004")

    def data(self, **extra):
        values = {
            "employee": self.employee.pk, "start_date": "2027-01-13", "end_date": "2027-01-14",
            "leave_type": "PLANNED", "status": "APPROVED", "reason": "family event",
        }
        values.update(extra)
        return values

    def test_list_page_links_to_the_impact_check(self):
        response = self.client.get(reverse("leaves"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Leave management")
        self.assertContains(response, "/roster/2027/1/changes/?")

    def test_creating_an_approved_leave_points_to_the_roster_change_flow(self):
        response = self.client.post(reverse("leave-new"), self.data(), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Leave.objects.filter(
            employee=self.employee, start_date=date(2027, 1, 13), status="APPROVED",
        ).exists())
        self.assertContains(response, "does not reflect this leave yet")
        self.assertContains(response, "Check the impact and fix any gaps")

    def test_end_before_start_is_rejected(self):
        response = self.client.post(reverse("leave-new"), self.data(end_date="2027-01-10"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "End date cannot be before start date.")
        self.assertFalse(Leave.objects.filter(reason="family event").exists())

    def test_approve_edit_and_delete(self):
        leave = Leave.objects.create(
            employee=self.employee, start_date=date(2027, 1, 20), end_date=date(2027, 1, 20), status="PENDING",
        )
        self.client.post(reverse("leave-status", args=[leave.pk, "approve"]))
        leave.refresh_from_db()
        self.assertEqual(leave.status, "APPROVED")
        self.client.post(reverse("leave-edit", args=[leave.pk]), self.data(
            start_date="2027-01-21", end_date="2027-01-22", status="REJECTED",
        ))
        leave.refresh_from_db()
        self.assertEqual((leave.start_date, leave.status), (date(2027, 1, 21), "REJECTED"))
        self.client.post(reverse("leave-delete", args=[leave.pk]))
        self.assertFalse(Leave.objects.filter(pk=leave.pk).exists())

    def test_unknown_status_action_is_404(self):
        leave = Leave.objects.create(
            employee=self.employee, start_date=date(2027, 1, 20), end_date=date(2027, 1, 20),
        )
        self.assertEqual(self.client.post(reverse("leave-status", args=[leave.pk, "nope"])).status_code, 404)

    def test_changes_page_is_prefilled_from_the_leave_list_link(self):
        response = self.client.get(reverse("changes", args=[2027, 1]), {
            "change_type": "leave", "employee": self.employee.pk,
            "start_date": "2027-01-13", "end_date": "2027-01-13",
        })
        self.assertContains(response, 'value="2027-01-13"')


class CompOffScreenTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.employee = Employee.objects.create(code="T001", name="Test Person")

    def credit(self, **extra):
        values = dict(
            employee=self.employee, earned_on=self.today - timedelta(days=5), day_type="PUBLIC_HOLIDAY",
            credit_value=1, expires_on=self.today + timedelta(days=30), status="AVAILABLE", source="MANUAL",
        )
        values.update(extra)
        return CompOffCredit.objects.create(**values)

    def test_overview_page(self):
        self.credit()
        response = self.client.get(reverse("compoff"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Comp-off credits and redemptions")
        self.assertContains(response, "Test Person")

    def test_adding_a_credit_sets_the_expiry(self):
        self.client.post(reverse("credit-new"), {
            "employee": self.employee.pk, "earned_on": self.today.isoformat(),
            "day_type": "PUBLIC_HOLIDAY", "credit_value": "1.0", "expiry_days": "45", "note": "opening balance",
        })
        credit = CompOffCredit.objects.get(employee=self.employee)
        self.assertEqual(credit.expires_on, self.today + timedelta(days=45))
        self.assertEqual((credit.source, credit.status), ("MANUAL", "AVAILABLE"))

    def test_request_without_a_credit_is_refused(self):
        response = self.client.post(reverse("redemption-new"), {
            "employee": self.employee.pk, "date": (self.today + timedelta(days=10)).isoformat(), "note": "",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "no available comp-off credit")
        self.assertFalse(CompOffRedemption.objects.exists())

    def request_day(self, days=10):
        self.client.post(reverse("redemption-new"), {
            "employee": self.employee.pk, "date": (self.today + timedelta(days=days)).isoformat(), "note": "",
        })
        return CompOffRedemption.objects.get(employee=self.employee)

    def test_approve_uses_the_credit_and_cancel_returns_it(self):
        credit = self.credit()
        redemption = self.request_day()
        self.assertEqual(redemption.status, "PENDING")
        self.client.post(reverse("redemption-action", args=[redemption.pk, "approve"]))
        redemption.refresh_from_db()
        credit.refresh_from_db()
        self.assertEqual(redemption.status, "APPROVED")
        self.assertEqual(redemption.credit_id, credit.pk)
        self.assertEqual(credit.status, "USED")
        self.client.post(reverse("redemption-action", args=[redemption.pk, "cancel"]))
        credit.refresh_from_db()
        self.assertEqual(credit.status, "AVAILABLE")
        self.assertFalse(CompOffRedemption.objects.filter(pk=redemption.pk).exists())

    def test_rejecting_an_approved_request_releases_the_credit(self):
        credit = self.credit()
        redemption = self.request_day()
        self.client.post(reverse("redemption-action", args=[redemption.pk, "approve"]))
        self.client.post(reverse("redemption-action", args=[redemption.pk, "reject"]))
        redemption.refresh_from_db()
        credit.refresh_from_db()
        self.assertEqual(redemption.status, "REJECTED")
        self.assertIsNone(redemption.credit_id)
        self.assertEqual(credit.status, "AVAILABLE")

    def test_approval_fails_when_the_only_credit_expires_first(self):
        self.credit(expires_on=self.today + timedelta(days=12))
        redemption = self.request_day(days=10)
        CompOffCredit.objects.update(expires_on=self.today + timedelta(days=5))
        self.client.post(reverse("redemption-action", args=[redemption.pk, "approve"]))
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, "PENDING")

    def test_cancel_credit(self):
        credit = self.credit()
        self.client.post(reverse("credit-cancel", args=[credit.pk]))
        credit.refresh_from_db()
        self.assertEqual(credit.status, "CANCELLED")

    def test_expiry_and_balances(self):
        self.credit(expires_on=self.today - timedelta(days=1))
        live = self.credit(expires_on=self.today + timedelta(days=10), credit_value=Decimal("1.5"))
        self.assertEqual(expire_credits(), 1)
        rows = balances()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["balance"], live.credit_value)
        self.assertEqual(rows[0]["expiring_soon"], live.credit_value)