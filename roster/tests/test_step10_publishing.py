import csv
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from availability.models import CompOffCredit
from organization.models import Employee
from roster.engine.generator import generate_roster
from roster.engine.publishing import PublishError, credit_note, publish_roster, readiness, unpublish_roster
from roster.models import AuditLog, Roster, RosterEntry


class PublishingEngineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        cls.roster = generate_roster(2027, 1).roster

    def fresh(self):
        return Roster.objects.get(pk=self.roster.pk)

    def test_readiness(self):
        ready = readiness(self.fresh())
        self.assertTrue(ready["can_publish"])
        self.assertEqual(ready["errors"], 0)
        self.assertIsInstance(ready["credits"], list)

    def test_publish_creates_the_projected_comp_off_credits(self):
        expected = len(readiness(self.fresh())["credits"])
        result = publish_roster(self.fresh())
        roster = self.fresh()
        self.assertEqual(roster.status, "PUBLISHED")
        self.assertIsNotNone(roster.published_at)
        made = CompOffCredit.objects.filter(source="ROSTER", note=credit_note(roster)).count()
        self.assertEqual(made, expected)
        self.assertEqual(result["credits_created"], made)
        self.assertTrue(AuditLog.objects.filter(roster=roster, action="PUBLISH").exists())
        with self.assertRaises(PublishError):
            publish_roster(roster)

    def test_errors_block_publishing_unless_accepted(self):
        RosterEntry.objects.filter(roster=self.roster, employee__code="E004", date=date(2027, 1, 5)).delete()
        with self.assertRaises(PublishError):
            publish_roster(self.fresh())
        self.assertEqual(self.fresh().status, "DRAFT")
        publish_roster(self.fresh(), accept_errors=True)
        self.assertEqual(self.fresh().status, "PUBLISHED")

    def test_unpublish_removes_the_credits_it_created(self):
        publish_roster(self.fresh())
        unpublish_roster(self.fresh())
        roster = self.fresh()
        self.assertEqual(roster.status, "DRAFT")
        self.assertIsNone(roster.published_at)
        self.assertFalse(CompOffCredit.objects.filter(source="ROSTER", note=credit_note(roster)).exists())

    def test_unpublish_is_blocked_when_a_credit_was_used(self):
        publish_roster(self.fresh())
        roster = self.fresh()
        CompOffCredit.objects.create(
            employee=Employee.objects.get(code="E004"), earned_on=date(2027, 1, 1),
            day_type="PUBLIC_HOLIDAY", credit_value=1, expires_on=date(2027, 3, 1),
            status="USED", source="ROSTER", note=credit_note(roster),
        )
        with self.assertRaises(PublishError):
            unpublish_roster(roster)


class PublishViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        cls.roster = generate_roster(2027, 1).roster

    def status(self):
        return Roster.objects.get(pk=self.roster.pk).status

    def test_publish_page(self):
        response = self.client.get(reverse("publish", args=[2027, 1]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Readiness check")

    def test_publish_and_unpublish_actions(self):
        self.client.post(reverse("publish-action", args=[2027, 1]))
        self.assertEqual(self.status(), "PUBLISHED")
        self.client.post(reverse("unpublish-action", args=[2027, 1]))
        self.assertEqual(self.status(), "DRAFT")

    def test_publish_with_errors_is_refused_until_accepted(self):
        RosterEntry.objects.filter(roster=self.roster, employee__code="E004", date=date(2027, 1, 5)).delete()
        url = reverse("publish-action", args=[2027, 1])
        self.client.post(url)
        self.assertEqual(self.status(), "DRAFT")
        self.client.post(url, {"accept_errors": "yes"})
        self.assertEqual(self.status(), "PUBLISHED")

    def test_published_roster_cannot_be_edited_from_the_editor(self):
        self.client.post(reverse("publish-action", args=[2027, 1]))
        response = self.client.post(
            reverse("edit-preview", args=[2027, 1]), data='{"employee": 1, "date": "2027-01-05", "status": "WORK"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def rows(self, kind):
        response = self.client.get(reverse("export", args=[2027, 1, kind]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/csv"))
        self.assertIn("attachment", response["Content-Disposition"])
        return list(csv.reader(StringIO(response.content.decode("utf-8-sig"))))

    def test_exports(self):
        grid = self.rows("roster")
        self.assertEqual(grid[0][:3], ["Code", "Employee", "Pod"])
        self.assertEqual(len(grid), 32)                         # header + 31 employees
        self.assertEqual(len(grid[0]), 3 + 31 + 2)
        self.assertEqual(self.rows("assignments")[0][0], "Date")
        coverage = self.rows("coverage")
        self.assertEqual(coverage[0][4:7], ["Required", "Assigned", "Status"])
        self.assertGreater(len(coverage), 100)
        self.assertEqual(self.rows("issues")[0][0], "Severity")

    def test_unknown_export_is_404(self):
        self.assertEqual(self.client.get(reverse("export", args=[2027, 1, "nope"])).status_code, 404)

    def test_audit_page(self):
        response = self.client.get(reverse("audit", args=[2027, 1]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "GENERATE")