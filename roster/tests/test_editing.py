import json
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from organization.models import Employee
from roster.engine.generator import generate_roster
from roster.models import AuditLog, Issue, Roster, RosterAssignment, RosterEntry


class EditingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        cls.roster = generate_roster(2027, 1).roster
        cls.kabir = Employee.objects.get(code="E004")   # sole resource for FitFuel CS (365 days)
        entry = RosterEntry.objects.filter(
            roster=cls.roster, employee=cls.kabir, status="WORK",
        ).order_by("date").first()
        cls.work_day = entry.date

    def url(self, name):
        return reverse(name, args=[2027, 1])

    def post(self, name, payload):
        return self.client.post(
            self.url(name), data=json.dumps(payload), content_type="application/json",
        )

    def payload(self, **extra):
        data = {"employee": self.kabir.pk, "date": self.work_day.isoformat(), "status": "WORK"}
        data.update(extra)
        return data

    def test_cell_info(self):
        response = self.client.get(self.url("edit-cell"), {
            "employee": self.kabir.pk, "date": self.work_day.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        info = response.json()
        self.assertTrue(info["ok"])
        self.assertEqual(info["employee"]["code"], "E004")
        self.assertEqual(info["status"], "WORK")
        self.assertTrue(info["editable"])
        self.assertTrue(any(option["selected"] for option in info["options"]))

    def test_preview_of_an_unchanged_day_shows_no_new_issues(self):
        response = self.post("edit-preview", self.payload())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["new_issues"], [])

    def test_preview_flags_the_coverage_gap_a_leave_would_create(self):
        response = self.post("edit-preview", self.payload(status="LEAVE"))
        result = response.json()
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["new_errors"], 1)
        self.assertIn("NO_COVERAGE", {issue["type"] for issue in result["new_issues"]})

    def test_apply_needs_confirmation_when_new_errors_appear(self):
        response = self.post("edit-apply", self.payload(status="LEAVE"))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json()["needs_confirmation"])
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=self.work_day)
        self.assertEqual(entry.status, "WORK")

    def test_apply_with_force_saves_and_revalidates(self):
        response = self.post("edit-apply", self.payload(status="LEAVE", force=True))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["saved"])
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=self.work_day)
        self.assertEqual(entry.status, "LEAVE")
        self.assertTrue(entry.is_manual)
        self.assertFalse(RosterAssignment.objects.filter(
            roster=self.roster, employee=self.kabir, date=self.work_day,
        ).exists())
        self.assertTrue(Issue.objects.filter(
            roster=self.roster, issue_type="NO_COVERAGE", date=self.work_day,
        ).exists())
        self.assertEqual(AuditLog.objects.filter(roster=self.roster, action="EDIT_CELL").count(), 1)

    def test_locking_a_day(self):
        before = list(RosterAssignment.objects.filter(
            roster=self.roster, employee=self.kabir, date=self.work_day,
        ).values_list("brand_process_id", "source"))
        response = self.post("edit-apply", self.payload(lock=True))
        self.assertEqual(response.status_code, 200)
        entry = RosterEntry.objects.get(roster=self.roster, employee=self.kabir, date=self.work_day)
        self.assertTrue(entry.is_locked)
        after = list(RosterAssignment.objects.filter(
            roster=self.roster, employee=self.kabir, date=self.work_day,
        ).values_list("brand_process_id", "source"))
        self.assertEqual(sorted(before), sorted(after))      # existing assignments are not rewritten
        self.assertTrue(all(
            a.is_locked for a in RosterAssignment.objects.filter(
                roster=self.roster, employee=self.kabir, date=self.work_day,
            )
        ))

    def test_changing_a_fixed_weekly_off_to_work_is_flagged(self):
        meera = Employee.objects.get(code="E005")           # fixed Sunday off
        payload = {"employee": meera.pk, "date": "2027-01-03", "status": "WORK"}
        result = self.post("edit-preview", payload).json()
        types = {issue["type"] for issue in result["new_issues"]}
        self.assertIn("FIXED_OFF_VIOLATED", types)
        self.assertGreaterEqual(result["new_errors"], 1)
        saved = self.post("edit-apply", dict(payload, force=True))
        self.assertEqual(saved.status_code, 200)
        entry = RosterEntry.objects.get(roster=self.roster, employee=meera, date="2027-01-03")
        self.assertEqual(entry.status, "WORK")

    def test_published_rosters_cannot_be_edited(self):
        Roster.objects.filter(pk=self.roster.pk).update(status="PUBLISHED")
        response = self.post("edit-preview", self.payload())
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_bad_requests_are_rejected(self):
        self.assertEqual(self.post("edit-preview", self.payload(date="2027-02-01")).status_code, 400)
        self.assertEqual(self.post("edit-preview", self.payload(status="NOPE")).status_code, 400)
        self.assertEqual(self.post("edit-preview", {"employee": 999999, "date": "2027-01-05", "status": "WORK"}).status_code, 400)
        self.assertEqual(self.post("edit-preview", self.payload(assignments=[{"bp_id": 999999}])).status_code, 400)

    def test_locked_day_survives_regeneration(self):
        self.post("edit-apply", self.payload(status="LEAVE", lock=True, force=True))
        summary = generate_roster(2027, 1)
        self.assertEqual(summary.roster.version, 2)
        entry = RosterEntry.objects.get(roster=summary.roster, employee=self.kabir, date=self.work_day)
        self.assertEqual(entry.status, "LEAVE")
        self.assertTrue(entry.is_locked)
        self.assertTrue(entry.is_manual)
        self.assertFalse(RosterAssignment.objects.filter(
            roster=summary.roster, employee=self.kabir, date=self.work_day,
        ).exists())

    def test_locked_working_day_keeps_its_assignments(self):
        cell = dict(roster=self.roster, employee=self.kabir, date=self.work_day)
        before = sorted(RosterAssignment.objects.filter(**cell).values_list("brand_process_id", "shift_id"))
        self.post("edit-apply", self.payload(lock=True))
        summary = generate_roster(2027, 1)
        after_qs = RosterAssignment.objects.filter(
            roster=summary.roster, employee=self.kabir, date=self.work_day,
        )
        self.assertEqual(before, sorted(after_qs.values_list("brand_process_id", "shift_id")))
        self.assertTrue(all(a.is_locked for a in after_qs))

    def test_unlocked_manual_edits_are_discarded_by_regeneration(self):
        self.post("edit-apply", self.payload(status="LEAVE", force=True))
        summary = generate_roster(2027, 1)
        entry = RosterEntry.objects.get(roster=summary.roster, employee=self.kabir, date=self.work_day)
        self.assertEqual(entry.status, "WORK")
        self.assertFalse(entry.is_manual)