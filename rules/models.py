from django.core.exceptions import ValidationError
from django.db import models


class Holiday(models.Model):
    date = models.DateField(unique=True)
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ['date']

    def __str__(self):
        return f"{self.date} - {self.name}"


class CoverageOverride(models.Model):
    """Different minimum staffing on a weekday (every Friday) or a specific date."""

    class Weekday(models.IntegerChoices):
        MONDAY = 0, 'Monday'
        TUESDAY = 1, 'Tuesday'
        WEDNESDAY = 2, 'Wednesday'
        THURSDAY = 3, 'Thursday'
        FRIDAY = 4, 'Friday'
        SATURDAY = 5, 'Saturday'
        SUNDAY = 6, 'Sunday'

    brand_process = models.ForeignKey(
        'organization.BrandProcess', on_delete=models.CASCADE, related_name='coverage_overrides',
    )
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices, null=True, blank=True)
    date = models.DateField(null=True, blank=True)
    min_coverage = models.PositiveSmallIntegerField()
    note = models.CharField(max_length=255, blank=True)

    def clean(self):
        if (self.weekday is None) == (self.date is None):
            raise ValidationError("Set either a weekday or a specific date (not both, not neither).")

    def __str__(self):
        when = self.date if self.date else self.get_weekday_display()
        return f"{self.brand_process}: {self.min_coverage} on {when}"


class CompOffRule(models.Model):
    """Configurable comp-off eligibility. Empty brand_process = global default."""

    class DayType(models.TextChoices):
        PUBLIC_HOLIDAY = 'PUBLIC_HOLIDAY', 'Public holiday'
        SUNDAY = 'SUNDAY', 'Sunday'
        WEEKLY_OFF = 'WEEKLY_OFF', 'Weekly off'

    brand_process = models.ForeignKey(
        'organization.BrandProcess', null=True, blank=True,
        on_delete=models.CASCADE, related_name='comp_off_rules',
        help_text="Leave empty for the global default rule.",
    )
    day_type = models.CharField(max_length=20, choices=DayType.choices)
    earns_credit = models.BooleanField(default=True)
    credit_value = models.DecimalField(max_digits=3, decimal_places=1, default=1)
    expiry_days = models.PositiveSmallIntegerField(default=60)

    class Meta:
        unique_together = ('brand_process', 'day_type')

    def clean(self):
        if self.brand_process is None:
            clash = CompOffRule.objects.filter(
                brand_process__isnull=True, day_type=self.day_type,
            ).exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError("A global rule for this day type already exists.")

    def __str__(self):
        scope = self.brand_process if self.brand_process else 'GLOBAL'
        return f"{scope}: {self.day_type} -> {'earns' if self.earns_credit else 'no credit'}"