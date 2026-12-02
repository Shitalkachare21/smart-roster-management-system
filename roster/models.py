from django.conf import settings
from django.db import models


class Roster(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        PUBLISHED = 'PUBLISHED', 'Published'

    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    version = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('year', 'month')
        ordering = ['-year', '-month']

    def __str__(self):
        return f"Roster {self.year}-{self.month:02d} v{self.version} ({self.status})"


class RosterEntry(models.Model):
    """Attendance layer: is this employee working, off, on leave... on this date?"""

    class Status(models.TextChoices):
        WORK = 'WORK', 'Working'
        WEEKOFF = 'WEEKOFF', 'Weekly off'
        HOLIDAY = 'HOLIDAY', 'Public holiday'
        LEAVE = 'LEAVE', 'Leave'
        COMPOFF = 'COMPOFF', 'Comp-off'

    roster = models.ForeignKey(Roster, on_delete=models.CASCADE, related_name='entries')
    employee = models.ForeignKey('organization.Employee', on_delete=models.CASCADE, related_name='roster_entries')
    date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices)
    is_manual = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)

    class Meta:
        unique_together = ('roster', 'employee', 'date')
        ordering = ['date', 'employee__name']

    def __str__(self):
        return f"{self.employee.name} {self.date}: {self.status}"


class RosterAssignment(models.Model):
    """Work layer: which brand-process, in which shift, an employee covers on a date."""

    class Source(models.TextChoices):
        GENERATED = 'GENERATED', 'Generated'
        MANUAL = 'MANUAL', 'Manual'
        BACKUP = 'BACKUP', 'Backup'

    roster = models.ForeignKey(Roster, on_delete=models.CASCADE, related_name='assignments')
    date = models.DateField()
    employee = models.ForeignKey('organization.Employee', on_delete=models.CASCADE, related_name='roster_assignments')
    brand_process = models.ForeignKey('organization.BrandProcess', on_delete=models.CASCADE, related_name='roster_assignments')
    shift = models.ForeignKey('organization.Shift', on_delete=models.PROTECT, related_name='roster_assignments')
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.GENERATED)
    is_locked = models.BooleanField(default=False)

    class Meta:
        unique_together = ('roster', 'date', 'employee', 'brand_process')
        ordering = ['date', 'brand_process']

    def __str__(self):
        return f"{self.date} {self.employee.name} -> {self.brand_process} [{self.shift.name}]"


class Issue(models.Model):
    class Severity(models.TextChoices):
        ERROR = 'ERROR', 'Error'
        WARNING = 'WARNING', 'Warning'
        INFO = 'INFO', 'Info'

    roster = models.ForeignKey(Roster, on_delete=models.CASCADE, related_name='issues')
    date = models.DateField(null=True, blank=True)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    issue_type = models.CharField(max_length=50)
    message = models.TextField()
    suggestion = models.TextField(blank=True)
    brand_process = models.ForeignKey('organization.BrandProcess', null=True, blank=True, on_delete=models.SET_NULL)
    employee = models.ForeignKey('organization.Employee', null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['date', 'severity']

    def __str__(self):
        return f"[{self.severity}] {self.issue_type}: {self.message[:60]}"


class AuditLog(models.Model):
    roster = models.ForeignKey(Roster, null=True, blank=True, on_delete=models.SET_NULL, related_name='audit_logs')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=100)
    details = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.timestamp:%Y-%m-%d %H:%M} {self.action}"