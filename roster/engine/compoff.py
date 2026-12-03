from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from availability.models import CompOffCredit
from rules.models import CompOffRule

DayType = CompOffRule.DayType


@dataclass(frozen=True)
class RuleInfo:
    earns_credit: bool
    credit_value: Decimal
    expiry_days: int


@dataclass(frozen=True)
class CreditResult:
    day_type: str
    credit_value: Decimal
    expiry_days: int
    expires_on: date


@dataclass
class CreditInfo:
    id: int
    credit_value: Decimal
    expires_on: date
    status: str


def classify_day_type(d, holidays, worked_on_weekoff=False):
    """What kind of special day is this for comp-off purposes?

    Priority: public holiday > weekly off worked > Sunday.
    Returns None for an ordinary working day (no comp-off possible).
    """
    if d in holidays:
        return DayType.PUBLIC_HOLIDAY
    if worked_on_weekoff:
        return DayType.WEEKLY_OFF
    if d.weekday() == 6:
        return DayType.SUNDAY
    return None


def resolve_rule(rules, bp_id, day_type):
    """A brand-process rule overrides the global rule (bp_id None)."""
    specific = rules.get((bp_id, day_type))
    if specific is not None:
        return specific
    return rules.get((None, day_type))


def compute_credit(employee_eligible, bp_ids, d, holidays, rules, worked_on_weekoff=False):
    """Credit earned by working on date d while covering the given brand-processes.

    Returns a CreditResult, or None if no credit is earned.
    If several processes are worked, the highest eligible credit applies.
    """
    if not employee_eligible:
        return None
    day_type = classify_day_type(d, holidays, worked_on_weekoff)
    if day_type is None:
        return None

    best = None
    for bp_id in bp_ids:
        rule = resolve_rule(rules, bp_id, day_type)
        if rule is None or not rule.earns_credit:
            continue
        if best is None or rule.credit_value > best.credit_value:
            best = rule
    if best is None:
        return None

    return CreditResult(
        day_type=day_type,
        credit_value=best.credit_value,
        expiry_days=best.expiry_days,
        expires_on=d + timedelta(days=best.expiry_days),
    )


def available_balance(credits, on_date):
    """Total earned-and-not-yet-used credit that has not expired on on_date."""
    return sum(
        (c.credit_value for c in credits
         if c.status == CompOffCredit.Status.AVAILABLE and c.expires_on >= on_date),
        Decimal("0"),
    )


def usable_credits(credits, on_date):
    """Credits that can be redeemed for one comp-off day, earliest expiry first.

    Assumption: one redemption uses one whole credit worth at least 1.0.
    """
    usable = [
        c for c in credits
        if c.status == CompOffCredit.Status.AVAILABLE
        and c.expires_on >= on_date
        and c.credit_value >= 1
    ]
    return sorted(usable, key=lambda c: c.expires_on)


def pick_credit_for_redemption(credits, on_date):
    usable = usable_credits(credits, on_date)
    return usable[0] if usable else None