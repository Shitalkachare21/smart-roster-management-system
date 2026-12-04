from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from organization.models import Brand, Employee, Pod, Process
from roster.engine.generator import generate_roster
from roster.models import Roster


class ViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_data", stdout=StringIO())
        generate_roster(2027, 1)

    def test_dashboard(self):
        response = self.client.get(reverse("home"), {"year": 2027, "month": 1})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "January 2027")
        self.assertContains(response, "coverage met")

    def test_company_view(self):
        response = self.client.get(reverse("company", args=[2027, 1]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rahul Verma")
        self.assertContains(response, "Daily coverage")
        self.assertContains(response, "editable-cell")

    def test_pod_view(self):
        pod = Pod.objects.get(name="Pod Alpha")
        response = self.client.get(reverse("pod", args=[2027, 1, pod.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pod Alpha")
        self.assertContains(response, "Aarav Mehta")

    def test_brand_view(self):
        brand = Brand.objects.get(name="Zenith Wearables")
        response = self.client.get(reverse("brand", args=[2027, 1, brand.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Zenith Wearables")
        self.assertContains(response, "Rohan Das")

    def test_process_view(self):
        process = Process.objects.get(name="Customer Support")
        response = self.client.get(reverse("process", args=[2027, 1, process.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Customer Support")

    def test_employee_view(self):
        employee = Employee.objects.get(code="E005")
        response = self.client.get(reverse("employee", args=[2027, 1, employee.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Meera Iyer")
        self.assertContains(response, "Allocations")

    def test_issues_view(self):
        response = self.client.get(reverse("issues", args=[2027, 1]), {"severity": "WARNING"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Issues for January 2027")

    def test_month_without_roster_offers_generation(self):
        response = self.client.get(reverse("company", args=[2030, 5]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No roster for May 2030")

    def test_invalid_month_is_404(self):
        self.assertEqual(self.client.get(reverse("company", args=[2027, 13])).status_code, 404)

    def test_generate_requires_post(self):
        self.assertEqual(self.client.get(reverse("generate", args=[2027, 1])).status_code, 405)

    def test_regenerating_needs_confirmation(self):
        url = reverse("generate", args=[2027, 1])
        self.client.post(url)
        self.assertEqual(Roster.objects.get(year=2027, month=1).version, 1)
        response = self.client.post(url, {"confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Roster.objects.get(year=2027, month=1).version, 2)

    def test_generating_a_new_month(self):
        response = self.client.post(reverse("generate", args=[2027, 2]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Roster.objects.filter(year=2027, month=2).exists())