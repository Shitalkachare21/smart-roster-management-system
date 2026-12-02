from django.core.exceptions import ValidationError
from django.db import models

from rules.models import CompOffRule


class WeeklyOffRule(models.Model):
    employee = models.OneToOneField(
        'organization.Employee', on_delete=models.CASCADE, related_name='weekly_off_rule',
    )
    preferred_weekdays = models.CharField(
        max_length=20, blank=True,
        help_text="Comma-separated: 0=Mon, 1=Tue ... 6=Sun. Example: 6 or 5,6",
    )
    is_fixed = models.BooleanField(
        default=False,
        help_text="Ticked = mandatory fixed weekly off. Unticked = just a preference.",
    )

    def weekday_list(self):
        return [int(x) for x in self.preferred_weekdays.split(',') if x.strip().isdigit()]

    def clean(self):
        for part in self.preferred_weekdays.split(','):
            part = part.strip()
            if part and (not part.isdigit() or int(part) > 6):
                raise ValidationError("Use numbers 0 to 6 separated by commas.")

    def __str__(self):
        return f"{self.employee.name}: {self.preferred_weekdays or 'no preference'}"


class Leave(models.Model):
    """Leave of any kind EXCEPT comp-off (comp-off taken is CompOffRedemption)."""

    class LeaveType(models.TextChoices):
        PLANNED = 'PLANNED', 'Planned'
        SICK = 'SICK', 'Sick'
        OTHER = 'OTHER', 'Other'

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    employee = models.ForeignKey('organization.Employee', on_delete=models.CASCADE, related_name='leaves')
    start_date = models.DateField()
    end_date = models.DateField()
    leave_type = models.CharField(max_length=10, choices=LeaveType.choices, default=LeaveType.PLANNED)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-start_date']

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError("End date cannot be before start date.")

    def __str__(self):
        return f"{self.employee.name}: {self.start_date} to {self.end_date} ({self.status})"


class CompOffCredit(models.Model):
    """Comp-off EARNED."""

    class Status(models.TextChoices):
        AVAILABLE = 'AVAILABLE', 'Available'
        USED = 'USED', 'Used'
        EXPIRED = 'EXPIRED', 'Expired'
        CANCELLED = 'CANCELLED', 'Cancelled'

    class Source(models.TextChoices):
        ROSTER = 'ROSTER', 'Earned from roster'
        MANUAL = 'MANUAL', 'Added manually'

    employee = models.ForeignKey('organization.Employee', on_delete=models.CASCADE, related_name='comp_off_credits')
    earned_on = models.DateField()
    day_type = models.CharField(max_length=20, choices=CompOffRule.DayType.choices)
    credit_value = models.DecimalField(max_digits=3, decimal_places=1, default=1)
    expires_on = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.AVAILABLE)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)
    roster_assignment = models.ForeignKey(
        'roster.RosterAssignment', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='comp_off_credits',
    )
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-earned_on']

    def __str__(self):
        return f"{self.employee.name}: {self.credit_value} earned {self.earned_on} ({self.status})"


class CompOffRedemption(models.Model):
    """Comp-off TAKEN (consumes a credit)."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    employee = models.ForeignKey('organization.Employee', on_delete=models.CASCADE, related_name='comp_off_redemptions')
    date = models.DateField()
    credit = models.ForeignKey(
        CompOffCredit, null=True, blank=True,
        on_delete=models.PROTECT, related_name='redemptions',
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-date']

    def __str__(self):
        return f"{self.employee.name}: comp-off on {self.date} ({self.status})"