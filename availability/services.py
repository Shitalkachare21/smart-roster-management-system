from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from roster.models import Roster

from .models import CompOffCredit, CompOffRedemption


def months_between(start, end):
    """[(year, month), ...] from the month of `start` to the month of `end`, inclusive."""
    year, month, out = start.year, start.month, []
    while (year, month) <= (end.year, end.month):
        out.append((year, month))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


def draft_rosters_for(start, end):
    found = []
    for year, month in months_between(start, end):
        roster = Roster.objects.filter(year=year, month=month, status=Roster.Status.DRAFT).first()
        if roster:
            found.append(roster)
    return found


def usable_credit_for(employee_id, on_date):
    """Earliest-expiring credit worth a full day that is still valid on `on_date`."""
    return (
        CompOffCredit.objects.filter(
            employee_id=employee_id, status=CompOffCredit.Status.AVAILABLE,
            expires_on__gte=on_date, credit_value__gte=1,
        ).order_by("expires_on", "id").first()
    )


@transaction.atomic
def approve_redemption(redemption):
    if redemption.status == CompOffRedemption.Status.APPROVED:
        raise ValidationError("This comp-off is already approved.")
    credit = usable_credit_for(redemption.employee_id, redemption.date)
    if credit is None:
        raise ValidationError(
            f"{redemption.employee.name} has no available comp-off credit that is valid on "
            f"{redemption.date:%d %b %Y}."
        )
    credit.status = CompOffCredit.Status.USED
    credit.save(update_fields=["status"])
    redemption.credit = credit
    redemption.status = CompOffRedemption.Status.APPROVED
    redemption.save()
    return credit


@transaction.atomic
def release_redemption(redemption):
    """Give the credit of an approved redemption back to the employee."""
    credit = redemption.credit
    if credit is not None:
        if credit.status == CompOffCredit.Status.USED:
            still_valid = credit.expires_on >= timezone.localdate()
            credit.status = CompOffCredit.Status.AVAILABLE if still_valid else CompOffCredit.Status.EXPIRED
            credit.save(update_fields=["status"])
        redemption.credit = None
        redemption.save(update_fields=["credit"])


@transaction.atomic
def reject_redemption(redemption):
    release_redemption(redemption)
    redemption.status = CompOffRedemption.Status.REJECTED
    redemption.save(update_fields=["status"])


def expire_credits(today=None):
    """Mark available credits whose expiry date has passed as EXPIRED. Returns how many."""
    today = today or timezone.localdate()
    return CompOffCredit.objects.filter(
        status=CompOffCredit.Status.AVAILABLE, expires_on__lt=today,
    ).update(status=CompOffCredit.Status.EXPIRED)


def balances(today=None):
    """One row per employee holding usable credit."""
    today = today or timezone.localdate()
    soon = today + timedelta(days=14)
    rows = {}
    credits = CompOffCredit.objects.filter(
        status=CompOffCredit.Status.AVAILABLE, expires_on__gte=today,
    ).select_related("employee")
    for credit in credits:
        row = rows.setdefault(credit.employee_id, {
            "employee": credit.employee, "balance": Decimal("0"), "count": 0,
            "expiring_soon": Decimal("0"), "next_expiry": None,
        })
        row["balance"] += credit.credit_value
        row["count"] += 1
        if credit.expires_on <= soon:
            row["expiring_soon"] += credit.credit_value
        if row["next_expiry"] is None or credit.expires_on < row["next_expiry"]:
            row["next_expiry"] = credit.expires_on
    return sorted(rows.values(), key=lambda r: r["employee"].name)