from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError

from roster.engine.demand import month_dates
from roster.engine.generator import generate_roster
from roster.models import RosterAssignment, RosterEntry

SYMBOLS = {"WORK": ".", "WEEKOFF": "O", "HOLIDAY": "H", "LEAVE": "L", "COMPOFF": "C"}


class Command(BaseCommand):
    help = "Generate a monthly roster. Example: python manage.py generate_roster 2027 1 --grid"

    def add_arguments(self, parser):
        parser.add_argument("year", type=int)
        parser.add_argument("month", type=int)
        parser.add_argument("--grid", action="store_true", help="Print the company roster as a text grid.")
        parser.add_argument("--show", type=int, default=10, help="How many errors to print.")

    def handle(self, *args, **options):
        year, month = options["year"], options["month"]
        if not 1 <= month <= 12:
            raise CommandError("Month must be between 1 and 12.")

        summary = generate_roster(year, month)
        roster = summary.roster
        total = RosterAssignment.objects.filter(roster=roster).count()
        backups = RosterAssignment.objects.filter(roster=roster, source="BACKUP").count()

        self.stdout.write(self.style.SUCCESS(f"Roster {year}-{month:02d} v{roster.version} generated."))
        self.stdout.write(f"Daily entries: {RosterEntry.objects.filter(roster=roster).count()}")
        self.stdout.write(f"Assignments: {total} (backup assignments: {backups})")
        self.stdout.write(
            f"Issues: {summary.errors} errors, {summary.warnings} warnings, {summary.infos} info"
        )
        self.stdout.write(f"Projected comp-off credits: {len(summary.projected_credits)}")

        errors = [f for f in summary.findings if f.severity == "ERROR"]
        if errors:
            self.stdout.write("")
            self.stdout.write(f"First {min(len(errors), options['show'])} errors:")
            for f in errors[: options["show"]]:
                self.stdout.write(f"  - {f.message}")

        if options["grid"]:
            self._print_grid(roster, year, month)

    def _print_grid(self, roster, year, month):
        dates = month_dates(year, month)
        rows = defaultdict(dict)
        names = {}
        for e in RosterEntry.objects.filter(roster=roster).select_related("employee"):
            rows[e.employee.code][e.date] = SYMBOLS.get(e.status, "?")
            names[e.employee.code] = e.employee.name

        self.stdout.write("")
        self.stdout.write("Legend: . working  O weekly off  H public holiday  L leave  C comp-off")
        pad = 24
        self.stdout.write(" " * pad + "".join(str(d.day % 10) for d in dates))
        self.stdout.write(" " * pad + "".join("MTWTFSS"[d.weekday()] for d in dates))
        for code in sorted(rows):
            label = f"{code} {names[code]}"[: pad - 1].ljust(pad)
            self.stdout.write(label + "".join(rows[code].get(d, " ") for d in dates))