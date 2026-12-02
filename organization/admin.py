from django.contrib import admin

from availability.models import WeeklyOffRule
from rules.models import CoverageOverride, CompOffRule
from .models import Shift, Pod, Employee, Brand, Process, BrandProcess, ProcessAllocation


class ProcessAllocationInline(admin.TabularInline):
    model = ProcessAllocation
    extra = 1


class WeeklyOffRuleInline(admin.StackedInline):
    model = WeeklyOffRule
    extra = 0


class BrandProcessInline(admin.TabularInline):
    model = BrandProcess
    extra = 1


class CoverageOverrideInline(admin.TabularInline):
    model = CoverageOverride
    extra = 0


class CompOffRuleInline(admin.TabularInline):
    model = CompOffRule
    extra = 0


@admin.register(Shift)
class ShiftAdmin(admin.ModelAdmin):
    list_display = ('name', 'start_time', 'end_time')


@admin.register(Pod)
class PodAdmin(admin.ModelAdmin):
    list_display = ('name', 'lead')


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'pod', 'is_active', 'comp_off_eligible')
    list_filter = ('pod', 'is_active', 'comp_off_eligible')
    search_fields = ('name', 'code')
    inlines = [WeeklyOffRuleInline, ProcessAllocationInline]


@admin.register(Brand)
class BrandAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active')
    inlines = [BrandProcessInline]


@admin.register(Process)
class ProcessAdmin(admin.ModelAdmin):
    list_display = ('name', 'description')


@admin.register(BrandProcess)
class BrandProcessAdmin(admin.ModelAdmin):
    list_display = ('brand', 'process', 'calendar_type', 'min_coverage', 'default_shift', 'dedicated_shift')
    list_filter = ('calendar_type', 'brand', 'process')
    inlines = [CoverageOverrideInline, CompOffRuleInline, ProcessAllocationInline]


@admin.register(ProcessAllocation)
class ProcessAllocationAdmin(admin.ModelAdmin):
    list_display = ('employee', 'brand_process', 'role', 'priority')
    list_filter = ('role', 'employee__pod')
    search_fields = ('employee__name', 'brand_process__brand__name')