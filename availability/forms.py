from datetime import timedelta

from django import forms
from django.core.exceptions import ValidationError

from organization.models import Employee

from .models import CompOffCredit, CompOffRedemption, Leave
from .services import usable_credit_for


class BootstrapMixin:
    def style_fields(self):
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                css = "form-check-input"
            elif isinstance(widget, forms.Select):
                css = "form-select"
            else:
                css = "form-control"
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} {css}".strip()


def date_input():
    return forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


class LeaveForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Leave
        fields = ["employee", "start_date", "end_date", "leave_type", "status", "reason"]
        widgets = {"start_date": date_input(), "end_date": date_input()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(is_active=True).order_by("name")
        if not self.instance.pk:
            self.fields["status"].initial = Leave.Status.PENDING
        self.style_fields()


class CompOffCreditForm(BootstrapMixin, forms.ModelForm):
    expiry_days = forms.IntegerField(
        min_value=1, max_value=730, initial=60, label="Expires after (days)",
    )

    class Meta:
        model = CompOffCredit
        fields = ["employee", "earned_on", "day_type", "credit_value", "note"]
        widgets = {"earned_on": date_input()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(is_active=True).order_by("name")
        self.fields["credit_value"].initial = 1
        self.style_fields()

    def clean_credit_value(self):
        value = self.cleaned_data["credit_value"]
        if value <= 0:
            raise ValidationError("The credit must be greater than zero.")
        return value

    def save(self, commit=True):
        credit = super().save(commit=False)
        credit.expires_on = credit.earned_on + timedelta(days=self.cleaned_data["expiry_days"])
        credit.source = CompOffCredit.Source.MANUAL
        credit.status = CompOffCredit.Status.AVAILABLE
        if commit:
            credit.save()
        return credit


class RedemptionRequestForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = CompOffRedemption
        fields = ["employee", "date", "note"]
        widgets = {"date": date_input()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(is_active=True).order_by("name")
        self.style_fields()

    def clean(self):
        cleaned = super().clean()
        employee, day = cleaned.get("employee"), cleaned.get("date")
        if employee and day:
            clash = CompOffRedemption.objects.filter(employee=employee, date=day).exclude(
                status=CompOffRedemption.Status.REJECTED,
            )
            if clash.exists():
                raise ValidationError("A comp-off request already exists for this employee and date.")
            if usable_credit_for(employee.pk, day) is None:
                raise ValidationError(
                    "This employee has no available comp-off credit that is valid on that date."
                )
        return cleaned