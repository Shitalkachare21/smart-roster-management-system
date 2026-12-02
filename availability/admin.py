from django.contrib import admin
from .models import WeeklyOffRule, Leave, CompOffCredit, CompOffRedemption


@admin.register(WeeklyOffRule)
class WeeklyOffRuleAdmin(admin.ModelAdmin):
    list_display = ('employee', 'preferred_weekdays', 'is_fixed')


@admin.register(Leave)
class LeaveAdmin(admin.ModelAdmin):
    list_display = ('employee', 'start_date', 'end_date', 'leave_type', 'status')
    list_filter = ('status', 'leave_type')
    search_fields = ('employee__name',)


@admin.register(CompOffCredit)
class CompOffCreditAdmin(admin.ModelAdmin):
    list_display = ('employee', 'earned_on', 'day_type', 'credit_value', 'expires_on', 'status', 'source')
    list_filter = ('status', 'day_type', 'source')
    search_fields = ('employee__name',)


@admin.register(CompOffRedemption)
class CompOffRedemptionAdmin(admin.ModelAdmin):
    list_display = ('employee', 'date', 'credit', 'status')
    list_filter = ('status',)