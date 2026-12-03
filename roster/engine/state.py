from dataclasses import dataclass, field
from datetime import date

from roster.models import RosterAssignment, RosterEntry


@dataclass
class AssignmentInfo:
    employee_id: int
    bp_id: int
    date: date
    shift_id: int
    source: str = "GENERATED"


@dataclass
class RosterState:
    entries: dict = field(default_factory=dict)       # (employee_id, date) -> status
    assignments: list = field(default_factory=list)   # list of AssignmentInfo


def load_roster_state(roster):
    entries = {
        (e.employee_id, e.date): e.status
        for e in RosterEntry.objects.filter(roster=roster)
    }
    assignments = [
        AssignmentInfo(a.employee_id, a.brand_process_id, a.date, a.shift_id, a.source)
        for a in RosterAssignment.objects.filter(roster=roster)
    ]
    return RosterState(entries, assignments)