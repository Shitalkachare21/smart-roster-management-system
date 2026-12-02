from django.contrib import admin
from .models import Holiday, CoverageOverride, CompOffRule


@admin.register(Holiday)
class HolidayAdmin(admin.ModelAdmin):
    list_display = ('date', 'name')


@admin.register(CoverageOverride)
class CoverageOverrideAdmin(admin.ModelAdmin):
    list_display = ('brand_process', 'weekday', 'date', 'min_coverage')


@admin.register(CompOffRule)
class CompOffRuleAdmin(admin.ModelAdmin):
    list_display = ('brand_process', 'day_type', 'earns_credit', 'credit_value', 'expiry_days')
    list_filter = ('day_type', 'earns_credit')