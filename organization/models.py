from django.db import models


class Shift(models.Model):
    name = models.CharField(max_length=50, unique=True)
    start_time = models.TimeField()
    end_time = models.TimeField(help_text="If earlier than the start time, the shift runs overnight.")

    class Meta:
        ordering = ['start_time']

    def __str__(self):
        return f"{self.name} ({self.start_time:%H:%M}-{self.end_time:%H:%M})"


class Pod(models.Model):
    name = models.CharField(max_length=100, unique=True)
    lead = models.ForeignKey(
        'Employee', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='led_pods',
    )

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Employee(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=100)
    pod = models.ForeignKey(
        Pod, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='employees',
    )
    is_active = models.BooleanField(default=True)
    weekly_offs_per_week = models.PositiveSmallIntegerField(default=1)
    max_consecutive_days = models.PositiveSmallIntegerField(default=6)
    comp_off_eligible = models.BooleanField(
        default=True,
        help_text="If unticked, this employee never earns comp-off credits.",
    )

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.code})"


class Brand(models.Model):
    name = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Process(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name_plural = 'processes'
        ordering = ['name']

    def __str__(self):
        return self.name


class BrandProcess(models.Model):
    """One process of one brand. This is the unit that needs coverage."""

    class CalendarType(models.TextChoices):
        ALL_365 = 'ALL_365', '365 days (incl. Sundays and public holidays)'
        NO_HOLIDAYS = 'NO_HOLIDAYS', 'Every day except public holidays'
        NO_SUN_HOLIDAYS = 'NO_SUN_HOLIDAYS', 'Except Sundays and public holidays'

    brand = models.ForeignKey(Brand, on_delete=models.CASCADE, related_name='brand_processes')
    process = models.ForeignKey(Process, on_delete=models.PROTECT, related_name='brand_processes')
    calendar_type = models.CharField(
        max_length=20, choices=CalendarType.choices, default=CalendarType.NO_HOLIDAYS,
    )
    min_coverage = models.PositiveSmallIntegerField(
        default=1, help_text="Minimum employees needed on every operating day.",
    )
    default_shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name='brand_processes')
    dedicated_shift = models.BooleanField(
        default=False,
        help_text="If ticked, an employee cannot cover another process at overlapping times.",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ('brand', 'process')
        ordering = ['brand__name', 'process__name']

    def __str__(self):
        return f"{self.brand} - {self.process}"


class ProcessAllocation(models.Model):
    """Who is ELIGIBLE to work on a brand-process (not who works on a given date)."""

    class Role(models.TextChoices):
        PRIMARY = 'PRIMARY', 'Primary'
        SHARED = 'SHARED', 'Shared'
        BACKUP = 'BACKUP', 'Backup'

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='allocations')
    brand_process = models.ForeignKey(BrandProcess, on_delete=models.CASCADE, related_name='allocations')
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.PRIMARY)
    priority = models.PositiveSmallIntegerField(default=1, help_text="Lower number = preferred first.")

    class Meta:
        unique_together = ('employee', 'brand_process')
        ordering = ['brand_process', 'priority']

    def __str__(self):
        return f"{self.employee.name} -> {self.brand_process} ({self.role})"