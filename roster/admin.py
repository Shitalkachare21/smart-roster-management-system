from django.contrib import admin
from .models import Roster, RosterEntry, RosterAssignment, Issue, AuditLog

admin.site.register(Roster)
admin.site.register(RosterEntry)
admin.site.register(RosterAssignment)
admin.site.register(Issue)
admin.site.register(AuditLog)