import os

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand

from organization.models import Employee
from roster.engine.generator import generate_roster
from roster.models import Roster

DEMO_MONTHS = [(2026, 12), (2027, 1)]


class Command(BaseCommand):
    help = "Prepare a demo site: sample data, draft rosters and an optional admin user. Safe to re-run."

    def handle(self, *args, **options):
        if Employee.objects.exists():
            self.stdout.write("Sample data already present; leaving it untouched.")
        else:
            call_command("seed_data", stdout=self.stdout)

        for year, month in DEMO_MONTHS:
            if Roster.objects.filter(year=year, month=month).exists():
                self.stdout.write(f"Roster {year}-{month:02d} already exists; leaving it untouched.")
                continue
            summary = generate_roster(year, month)
            self.stdout.write(
                f"Generated roster {year}-{month:02d}: {summary.errors} errors, "
                f"{summary.warnings} warnings, {summary.infos} info."
            )

        username = os.environ.get("DJANGO_SUPERUSER_USERNAME")
        password = os.environ.get("DJANGO_SUPERUSER_PASSWORD")
        if username and password:
            User = get_user_model()
            if User.objects.filter(username=username).exists():
                self.stdout.write(f"Admin user '{username}' already exists.")
            else:
                User.objects.create_superuser(
                    username=username, email=os.environ.get("DJANGO_SUPERUSER_EMAIL", ""), password=password,
                )
                self.stdout.write(f"Created admin user '{username}'.")
        self.stdout.write(self.style.SUCCESS("Demo site is ready."))