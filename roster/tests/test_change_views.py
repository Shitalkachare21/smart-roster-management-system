from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from availability.models import Leave
from organization.models import Employee
from roster.engine.generator import generate_roster
from roster.models import RosterEntry


class ChangeViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        cls.roster = generate_roster(2027, 1).roster
        cls.kabir = Employee.objects.get(code="E004")
        cls.day = RosterEntry.objects.filter(
            roster=cls.roster, employee=cls.kabir, status="WORK",
        ).order_by("date").first().date

    def form(self, **extra):
        data = {
            "change_type": "leave", "employee": self.kabir.pk,
            "start_date": self.day.isoformat(), "end_date": self.day.isoformat(),
            "leave_type": "PLANNED", "reason": "dentist",
        }
        data.update(extra)
        return data

    def test_changes_page_loads(self):
        response = self.client.get(reverse("changes", args=[2027, 1]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Roster changes")

    def test_analysing_a_leave_shows_the_gaps(self):
        response = self.client.post(reverse("changes", args=[2027, 1]), self.form())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Coverage gaps created")
        self.assertContains(response, "FitFuel")
        self.assertFalse(Leave.objects.filter(employee=self.kabir, start_date=self.day).exists())

    def test_invalid_input_shows_a_message(self):
        response = self.client.post(
            reverse("changes", args=[2027, 1]), self.form(end_date="2020-01-01"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cannot be before")

    def test_applying_a_change_records_it_and_redirects(self):
        response = self.client.post(
            reverse("changes-apply", args=[2027, 1]), self.form(mode="flag"),
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Leave.objects.filter(
            employee=self.kabir, start_date=self.day, status="APPROVED",
        ).exists())
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=self.day)
        self.assertEqual(entry.status, "LEAVE")

    def test_apply_requires_post(self):
        self.assertEqual(self.client.get(reverse("changes-apply", args=[2027, 1])).status_code, 405)

    def test_month_without_roster(self):
        response = self.client.get(reverse("changes", args=[2030, 5]))
        self.assertContains(response, "No roster for May 2030")