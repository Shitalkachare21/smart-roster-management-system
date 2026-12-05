from django.db import transaction
from django.utils import timezone

from availability.models import CompOffCredit
from roster.models import AuditLog, Roster, RosterAssignment, RosterEntry

from .demand import load_planning_data
from .generator import project_credits
from .state import load_roster_state
from .validator import validate_roster


class PublishError(Exception):
    """A publishing problem that is safe to show to the user."""


def credit_note(roster):
    return f"Earned from roster {roster.year}-{roster.month:02d}"


def readiness(roster):
    """Re-validate the roster and describe whether it can be published."""
    findings = validate_roster(roster)
    errors = [f for f in findings if str(f.severity) == "ERROR"]
    data = load_planning_data(roster.year, roster.month)
    state = load_roster_state(roster)
    credits = [
        {
            "employee": data.employees[emp_id].name, "date": d, "value": result.credit_value,
            "day_type": str(result.day_type).replace("_", " ").lower(), "expires_on": result.expires_on,
        }
        for emp_id, d, result in project_credits(data, state) if emp_id in data.employees
    ]
    return {
        "errors": len(errors),
        "warnings": sum(1 for f in findings if str(f.severity) == "WARNING"),
        "infos": sum(1 for f in findings if str(f.severity) == "INFO"),
        "top_errors": errors[:10],
        "credits": credits,
        "can_publish": roster.status == Roster.Status.DRAFT,
    }


@transaction.atomic
def publish_roster(roster, user=None, accept_errors=False):
    """Publish a draft roster and create the comp-off credits its holiday work earns."""
    if roster.status == Roster.Status.PUBLISHED:
        raise PublishError("This roster is already published.")
    if not RosterEntry.objects.filter(roster=roster).exists():
        raise PublishError("Generate the roster before publishing it.")

    findings = validate_roster(roster)
    errors = sum(1 for f in findings if str(f.severity) == "ERROR")
    if errors and not accept_errors:
        raise PublishError(
            f"The roster still has {errors} error(s). Resolve them, or tick the box to publish anyway."
        )

    data = load_planning_data(roster.year, roster.month)
    state = load_roster_state(roster)
    note = credit_note(roster)
    existing = set(
        CompOffCredit.objects.filter(source=CompOffCredit.Source.ROSTER, note=note)
        .values_list("employee_id", "earned_on")
    )
    first_assignment = {}
    for a in RosterAssignment.objects.filter(roster=roster).order_by("id"):
        first_assignment.setdefault((a.employee_id, a.date), a.id)

    created = 0
    for emp_id, d, result in project_credits(data, state):
        if (emp_id, d) in existing:
            continue
        CompOffCredit.objects.create(
            employee_id=emp_id, earned_on=d, day_type=result.day_type,
            credit_value=result.credit_value, expires_on=result.expires_on,
            status=CompOffCredit.Status.AVAILABLE, source=CompOffCredit.Source.ROSTER,
            roster_assignment_id=first_assignment.get((emp_id, d)), note=note,
        )
        created += 1

    roster.status = Roster.Status.PUBLISHED
    roster.published_at = timezone.now()
    roster.save()
    AuditLog.objects.create(
        roster=roster, user=user, action="PUBLISH",
        details={"errors": errors, "accepted_errors": bool(errors), "credits_created": created},
    )
    return {"errors": errors, "credits_created": created}


@transaction.atomic
def unpublish_roster(roster, user=None):
    """Return a published roster to draft and remove the credits it created (if none were used)."""
    if roster.status != Roster.Status.PUBLISHED:
        raise PublishError("Only a published roster can be unpublished.")
    credits = CompOffCredit.objects.filter(source=CompOffCredit.Source.ROSTER, note=credit_note(roster))
    if credits.filter(status=CompOffCredit.Status.USED).exists():
        raise PublishError(
            "Some comp-off credits earned from this roster have already been used, "
            "so it cannot be unpublished."
        )
    removed = credits.count()
    credits.delete()
    roster.status = Roster.Status.DRAFT
    roster.published_at = None
    roster.save()
    AuditLog.objects.create(
        roster=roster, user=user, action="UNPUBLISH", details={"credits_removed": removed},
    )
    return {"credits_removed": removed}