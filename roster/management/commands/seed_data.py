from datetime import date, time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from availability.models import CompOffCredit, CompOffRedemption, Leave, WeeklyOffRule
from organization.models import (
    Brand, BrandProcess, Employee, Pod, Process, ProcessAllocation, Shift,
)
from roster.models import Roster
from rules.models import CompOffRule, CoverageOverride, Holiday

C365 = BrandProcess.CalendarType.ALL_365
NH = BrandProcess.CalendarType.NO_HOLIDAYS
NSH = BrandProcess.CalendarType.NO_SUN_HOLIDAYS
PRIMARY = ProcessAllocation.Role.PRIMARY
SHARED = ProcessAllocation.Role.SHARED
BACKUP = ProcessAllocation.Role.BACKUP
DT = CompOffRule.DayType

SHIFTS = [
    ("General", time(9, 0), time(18, 0)),
    ("Morning", time(6, 0), time(14, 0)),
    ("Evening", time(14, 0), time(22, 0)),
]

PROCESSES = {
    "CS": "Customer Support",
    "ACC": "Abandoned Cart Conversion",
    "RET": "Retention",
    "NDR": "NDR Management",
}

PODS = ["Pod Alpha", "Pod Beta", "Pod Gamma"]

# (code, name, pod)
EMPLOYEES = [
    ("E001", "Rahul Verma", "Pod Alpha"),
    ("E002", "Aarav Mehta", "Pod Alpha"),
    ("E003", "Diya Nair", "Pod Alpha"),
    ("E004", "Kabir Singh", "Pod Alpha"),
    ("E005", "Meera Iyer", "Pod Alpha"),
    ("E006", "Rohan Das", "Pod Alpha"),
    ("E007", "Sana Khan", "Pod Alpha"),
    ("E008", "Tanvi Rao", "Pod Alpha"),
    ("E009", "Aditya Bose", "Pod Alpha"),
    ("E010", "Kavya Pillai", "Pod Alpha"),
    ("E011", "Sunita Rao", "Pod Beta"),
    ("E012", "Arjun Patel", "Pod Beta"),
    ("E013", "Ishita Verma", "Pod Beta"),
    ("E014", "Vikram Joshi", "Pod Beta"),
    ("E015", "Nisha Kapoor", "Pod Beta"),
    ("E016", "Neha Gupta", "Pod Beta"),
    ("E017", "Yash Malhotra", "Pod Beta"),
    ("E018", "Pooja Sharma", "Pod Beta"),
    ("E019", "Rajat Saxena", "Pod Beta"),
    ("E020", "Simran Kaur", "Pod Beta"),
    ("E021", "Tarun Mishra", "Pod Beta"),
    ("E022", "Manish Choudhury", "Pod Gamma"),
    ("E023", "Karan Bhatia", "Pod Gamma"),
    ("E024", "Anjali Reddy", "Pod Gamma"),
    ("E025", "Sameer Khan", "Pod Gamma"),
    ("E026", "Riya Desai", "Pod Gamma"),
    ("E027", "Dev Kulkarni", "Pod Gamma"),
    ("E028", "Lata Menon", "Pod Gamma"),
    ("E029", "Farhan Ali", "Pod Gamma"),
    ("E030", "Zoya Ansari", "Pod Gamma"),
    ("E031", "Harsh Vyas", "Pod Gamma"),
]

POD_LEADS = {"Pod Alpha": "E001", "Pod Beta": "E011", "Pod Gamma": "E022"}
FLOATERS = {
    "Pod Alpha": ["E009", "E010"],
    "Pod Beta": ["E019", "E020", "E021"],
    "Pod Gamma": ["E030", "E031"],
}
NOT_COMP_OFF_ELIGIBLE = ["E031"]

# (brand, pod, [ (process, calendar, min_coverage, shift, dedicated, [(emp, role, priority)]) ])
BRANDS = [
    # ---------------- Pod Alpha ----------------
    ("Glowbar Skincare", "Pod Alpha", [
        ("CS", NH, 1, "General", False, [("E002", PRIMARY, 1)]),
        ("ACC", NH, 1, "General", False, [("E002", PRIMARY, 1)]),
    ]),
    ("UrbanNest Furniture", "Pod Alpha", [
        ("CS", NSH, 1, "General", False, [("E003", PRIMARY, 1)]),
        ("NDR", NSH, 1, "General", False, [("E003", PRIMARY, 1)]),
    ]),
    ("FitFuel Nutrition", "Pod Alpha", [
        ("CS", C365, 1, "General", False, [("E004", PRIMARY, 1)]),
        ("ACC", NH, 1, "General", False, [("E004", PRIMARY, 1)]),
    ]),
    ("Kiddo Toys", "Pod Alpha", [
        ("CS", NSH, 1, "General", False, [("E005", PRIMARY, 1)]),
        ("RET", NSH, 1, "General", False, [("E005", PRIMARY, 1)]),
    ]),
    ("Zenith Wearables", "Pod Alpha", [
        ("CS", C365, 1, "Morning", False, [("E006", PRIMARY, 1), ("E007", SHARED, 2)]),
        ("ACC", NSH, 1, "General", False, [("E008", PRIMARY, 1)]),
        ("NDR", NSH, 1, "General", False, [("E008", PRIMARY, 1)]),
    ]),
    # ---------------- Pod Beta ----------------
    ("PetPals Supplies", "Pod Beta", [
        ("CS", NSH, 1, "General", False, [("E013", PRIMARY, 1)]),
        ("ACC", NSH, 1, "General", False, [("E013", PRIMARY, 1)]),
    ]),
    ("SpiceRoute Foods", "Pod Beta", [
        ("CS", NH, 1, "General", False, [("E012", PRIMARY, 1)]),
        ("NDR", NH, 1, "General", False, [("E012", PRIMARY, 1)]),
    ]),
    ("Nomad Luggage", "Pod Beta", [
        ("CS", NSH, 1, "General", False, [("E014", PRIMARY, 1)]),
        ("NDR", NSH, 1, "General", False, [("E014", PRIMARY, 1)]),
        ("RET", NSH, 1, "General", False, [("E014", PRIMARY, 1)]),
    ]),
    ("BrewHaus Coffee", "Pod Beta", [
        ("CS", NH, 1, "General", False, [("E015", PRIMARY, 1)]),
        ("RET", NSH, 1, "General", False, [("E015", PRIMARY, 1)]),
    ]),
    ("StyleKart Apparel", "Pod Beta", [
        ("CS", NH, 1, "General", False, [("E016", PRIMARY, 1), ("E017", SHARED, 2)]),
        ("ACC", NSH, 1, "General", False, [("E018", PRIMARY, 1)]),
        ("NDR", NSH, 1, "General", False, [("E018", PRIMARY, 1), ("E017", SHARED, 2)]),
    ]),
    # ---------------- Pod Gamma ----------------
    ("HomeBloom Decor", "Pod Gamma", [
        ("CS", NSH, 1, "General", False, [("E023", PRIMARY, 1)]),
        ("ACC", NSH, 1, "General", False, [("E023", PRIMARY, 1)]),
    ]),
    ("TechTrove Gadgets", "Pod Gamma", [
        ("CS", NH, 1, "General", False, [("E024", PRIMARY, 1)]),
        ("RET", NSH, 1, "General", False, [("E024", PRIMARY, 1)]),
    ]),
    ("GreenLeaf Organics", "Pod Gamma", [
        ("CS", NSH, 1, "General", False, [("E025", PRIMARY, 1)]),
        ("ACC", NSH, 1, "General", False, [("E025", PRIMARY, 1)]),
        ("NDR", NSH, 1, "General", False, [("E025", PRIMARY, 1)]),
    ]),
    ("Velvet Jewels", "Pod Gamma", [
        ("CS", NSH, 1, "Evening", True, [("E026", PRIMARY, 1)]),
        ("RET", NSH, 1, "Morning", False, [("E026", PRIMARY, 1)]),
    ]),
    ("Aurora Home Appliances", "Pod Gamma", [
        ("CS", NH, 2, "Evening", False,
         [("E027", PRIMARY, 1), ("E028", SHARED, 2), ("E029", SHARED, 3)]),
        ("ACC", NSH, 1, "General", False, [("E029", PRIMARY, 1)]),
    ]),
]

# employee -> (preferred weekdays 0=Mon..6=Sun, is_fixed)
WEEKLY_OFFS = {
    "E002": ("6", False), "E003": ("6", False), "E004": ("2,3", False),
    "E005": ("6", True), "E006": ("1", False), "E007": ("3", False),
    "E008": ("6", True), "E012": ("1", False), "E013": ("6", False),
    "E014": ("6", True), "E015": ("0,1", False), "E016": ("5", False),
    "E017": ("2", False), "E018": ("6", True), "E023": ("6", False),
    "E024": ("2", False), "E025": ("6", True), "E026": ("6", False),
    "E027": ("1", False), "E028": ("2", False), "E029": ("6", True),
}

HOLIDAYS = [
    (date(2026, 12, 25), "Christmas"),
    (date(2027, 1, 1), "New Year's Day"),
    (date(2027, 1, 14), "Makar Sankranti"),
    (date(2027, 1, 26), "Republic Day"),
]


class Command(BaseCommand):
    help = "Load realistic sample data (15 brands, 31 employees)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true",
            help="Delete ALL existing master data and rosters first.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if options["reset"]:
            self._reset()
        elif Employee.objects.exists():
            self.stderr.write("Data already exists. Run again with --reset to replace it.")
            return

        shifts = {n: Shift.objects.create(name=n, start_time=s, end_time=e) for n, s, e in SHIFTS}
        processes = {k: Process.objects.create(name=v) for k, v in PROCESSES.items()}
        pods = {n: Pod.objects.create(name=n) for n in PODS}

        emps = {}
        for code, name, pod in EMPLOYEES:
            emps[code] = Employee.objects.create(
                code=code, name=name, pod=pods[pod],
                comp_off_eligible=code not in NOT_COMP_OFF_ELIGIBLE,
            )
        for pod_name, code in POD_LEADS.items():
            pods[pod_name].lead = emps[code]
            pods[pod_name].save()

        # Brands, brand-processes and primary/shared allocations
        bp_lookup = {}
        bps_by_pod = {n: [] for n in PODS}
        for brand_name, pod_name, specs in BRANDS:
            brand = Brand.objects.create(name=brand_name)
            for proc, cal, min_cov, shift, dedicated, people in specs:
                bp = BrandProcess.objects.create(
                    brand=brand, process=processes[proc], calendar_type=cal,
                    min_coverage=min_cov, default_shift=shifts[shift],
                    dedicated_shift=dedicated,
                )
                bp_lookup[(brand_name, proc)] = bp
                bps_by_pod[pod_name].append(bp)
                for code, role, priority in people:
                    ProcessAllocation.objects.create(
                        employee=emps[code], brand_process=bp, role=role, priority=priority,
                    )

        # Backup allocations: floaters first, pod lead last
        for pod_name, bps in bps_by_pod.items():
            for bp in bps:
                for i, code in enumerate(FLOATERS[pod_name], start=1):
                    ProcessAllocation.objects.create(
                        employee=emps[code], brand_process=bp, role=BACKUP, priority=i,
                    )
                ProcessAllocation.objects.create(
                    employee=emps[POD_LEADS[pod_name]], brand_process=bp, role=BACKUP, priority=9,
                )
        # One floater who also backs up a brand in another pod
        for proc in ("CS", "NDR"):
            ProcessAllocation.objects.create(
                employee=emps["E010"], brand_process=bp_lookup[("SpiceRoute Foods", proc)],
                role=BACKUP, priority=5,
            )

        # Weekly-off rules
        for code, (days, fixed) in WEEKLY_OFFS.items():
            WeeklyOffRule.objects.create(employee=emps[code], preferred_weekdays=days, is_fixed=fixed)

        # Holidays
        for d, name in HOLIDAYS:
            Holiday.objects.create(date=d, name=name)

        # Special-day coverage
        CoverageOverride.objects.create(
            brand_process=bp_lookup[("Zenith Wearables", "CS")], weekday=4,
            min_coverage=2, note="Friday peak: two agents required",
        )
        CoverageOverride.objects.create(
            brand_process=bp_lookup[("Glowbar Skincare", "ACC")], date=date(2027, 1, 15),
            min_coverage=2, note="Winter sale peak day",
        )

        # Comp-off rules: global defaults, then brand-process overrides
        for day_type, earns in ((DT.PUBLIC_HOLIDAY, True), (DT.SUNDAY, False), (DT.WEEKLY_OFF, True)):
            CompOffRule.objects.create(
                brand_process=None, day_type=day_type, earns_credit=earns,
                credit_value=Decimal("1.0"), expiry_days=60,
            )
        CompOffRule.objects.create(
            brand_process=bp_lookup[("FitFuel Nutrition", "CS")], day_type=DT.PUBLIC_HOLIDAY,
            earns_credit=True, credit_value=Decimal("1.5"), expiry_days=90,
        )
        CompOffRule.objects.create(
            brand_process=bp_lookup[("Zenith Wearables", "CS")], day_type=DT.PUBLIC_HOLIDAY,
            earns_credit=False, credit_value=Decimal("1.0"), expiry_days=60,
        )

        # Leaves
        for code, start, end, status in [
            ("E012", date(2026, 12, 28), date(2026, 12, 30), Leave.Status.APPROVED),
            ("E016", date(2027, 1, 11), date(2027, 1, 12), Leave.Status.APPROVED),
            ("E005", date(2027, 1, 18), date(2027, 1, 19), Leave.Status.APPROVED),
            ("E024", date(2027, 1, 20), date(2027, 1, 20), Leave.Status.PENDING),
        ]:
            Leave.objects.create(
                employee=emps[code], start_date=start, end_date=end,
                leave_type=Leave.LeaveType.PLANNED, status=status,
                reason="Sample data",
            )

        # Comp-off credits earned (opening balances) and one taken
        def make_credit(code, earned, day_type, status):
            return CompOffCredit.objects.create(
                employee=emps[code], earned_on=earned, day_type=day_type,
                credit_value=Decimal("1.0"), expires_on=earned + timedelta(days=60),
                status=status, source=CompOffCredit.Source.MANUAL,
                note="Opening balance (sample data)",
            )

        make_credit("E004", date(2026, 11, 8), DT.PUBLIC_HOLIDAY, CompOffCredit.Status.AVAILABLE)
        make_credit("E012", date(2026, 11, 26), DT.WEEKLY_OFF, CompOffCredit.Status.AVAILABLE)
        make_credit("E008", date(2026, 11, 22), DT.WEEKLY_OFF, CompOffCredit.Status.AVAILABLE)
        used = make_credit("E025", date(2026, 11, 15), DT.WEEKLY_OFF, CompOffCredit.Status.USED)
        CompOffRedemption.objects.create(
            employee=emps["E025"], date=date(2026, 12, 14), credit=used,
            status=CompOffRedemption.Status.APPROVED, note="Sample data",
        )

        self._summary()

    def _reset(self):
        Roster.objects.all().delete()
        CompOffRedemption.objects.all().delete()
        CompOffCredit.objects.all().delete()
        Leave.objects.all().delete()
        WeeklyOffRule.objects.all().delete()
        ProcessAllocation.objects.all().delete()
        CoverageOverride.objects.all().delete()
        CompOffRule.objects.all().delete()
        BrandProcess.objects.all().delete()
        Brand.objects.all().delete()
        Process.objects.all().delete()
        Employee.objects.all().delete()
        Pod.objects.all().delete()
        Shift.objects.all().delete()
        Holiday.objects.all().delete()

    def _summary(self):
        single = 0
        brands = Brand.objects.all()
        for brand in brands:
            staff = set(
                ProcessAllocation.objects.filter(brand_process__brand=brand)
                .exclude(role=BACKUP).values_list("employee_id", flat=True)
            )
            if len(staff) == 1:
                single += 1
        total = brands.count()
        self.stdout.write(self.style.SUCCESS("Sample data loaded."))
        self.stdout.write(f"Pods: {Pod.objects.count()}")
        self.stdout.write(f"Employees: {Employee.objects.count()}")
        self.stdout.write(f"Brands: {total}  (single-employee: {single}, {single * 100 // total}%)")
        self.stdout.write(f"Brand-processes: {BrandProcess.objects.count()}")
        self.stdout.write(f"Allocations: {ProcessAllocation.objects.count()}")
        self.stdout.write(f"Holidays: {Holiday.objects.count()}  Leaves: {Leave.objects.count()}")
        self.stdout.write(
            f"Comp-off rules: {CompOffRule.objects.count()}  "
            f"credits: {CompOffCredit.objects.count()}  "
            f"redemptions: {CompOffRedemption.objects.count()}"
        )