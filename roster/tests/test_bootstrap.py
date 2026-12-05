import os
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from organization.models import Employee
from roster.models import Roster


class BootstrapDemoTests(TestCase):
    def run_command(self):
        out = StringIO()
        call_command("bootstrap_demo", stdout=out)
        return out.getvalue()

    def test_prepares_data_and_rosters_and_is_safe_to_rerun(self):
        self.run_command()
        self.assertEqual(Employee.objects.count(), 31)
        self.assertEqual(Roster.objects.count(), 2)
        versions = list(Roster.objects.order_by("year", "month").values_list("version", flat=True))
        output = self.run_command()
        self.assertIn("already", output)
        self.assertEqual(Roster.objects.count(), 2)
        self.assertEqual(list(Roster.objects.order_by("year", "month").values_list("version", flat=True)), versions)

    def test_creates_the_admin_user_from_the_environment_once(self):
        env = {"DJANGO_SUPERUSER_USERNAME": "demo_admin", "DJANGO_SUPERUSER_PASSWORD": "a-strong-pass-123"}
        with mock.patch.dict(os.environ, env):
            self.run_command()
            self.run_command()
        users = get_user_model().objects.filter(username="demo_admin")
        self.assertEqual(users.count(), 1)
        self.assertTrue(users.first().is_superuser)