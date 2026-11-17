from decimal import Decimal
import datetime

from .date_formats import parse_purchase_date

from django import forms

from .completeness.status import RATE_MAX, RATE_MIN
from .models import (
    BaseRate,
    ConformingLoanLimit,
    FinancialMetrics,
    FinancialStatus,
    SoftPullEntry,
)


class ChangeBaseRateForm(forms.ModelForm):
    base_rate_percentage = forms.DecimalField(
        label="Base Rate",
        max_digits=5,
        decimal_places=3,
        min_value=0,
        max_value=100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = BaseRate
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if self.instance and self.instance.base_rate is not None:
            initial_rate = self.instance.base_rate * 100
            initial_rate_str = format(initial_rate.normalize(), "f")
            self.fields["base_rate_percentage"].initial = initial_rate_str

    def clean_base_rate_percentage(self):
        base_rate_percentage = self.cleaned_data.get("base_rate_percentage")
        if base_rate_percentage <= 0:
            raise forms.ValidationError("Base rate must be positive.")

        base_rate_str = str(base_rate_percentage)
        base_rate_str = base_rate_str.lstrip("0")
        if base_rate_str.startswith("."):
            base_rate_str = "0" + base_rate_str
        base_rate_percentage = Decimal(base_rate_str)
        base_rate_percentage = round(base_rate_percentage, 3)
        return base_rate_percentage

    def save(self, commit=True):
        instance = super().save(commit=False)
        # Store the value as 0.065 instead of 6.5% in the database
        instance.base_rate = self.cleaned_data["base_rate_percentage"] / 100
        if commit:
            instance.save()
        return instance


class FileBaseRateForm(forms.Form):
    """One client's own base rate (ClientBaseRateOverride), as a percent.

    Same field and validation as ChangeBaseRateForm, which now belongs to the
    Base Rates admin page only: the box on the client page reprices that file.
    """

    base_rate_percentage = forms.DecimalField(
        label="Base Rate",
        max_digits=5,
        decimal_places=3,
        min_value=0,
        max_value=100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )

    clean_base_rate_percentage = ChangeBaseRateForm.clean_base_rate_percentage


class ConformingLoanLimitForm(forms.ModelForm):
    """One year's conforming loan limits on the Base Rates page.

    The view passes the row with the same effective date as the instance, so
    saving a date already in the table corrects that row.
    """

    class Meta:
        model = ConformingLoanLimit
        fields = ["effective", "baseline", "high_baseline"]
        labels = {
            "effective": "Effective",
            "baseline": "Baseline ($)",
            "high_baseline": "AK, HI, GU, VI ($)",
        }
        widgets = {
            "effective": forms.DateInput(
                format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}
            ),
            "baseline": forms.NumberInput(attrs={"class": "form-control"}),
            "high_baseline": forms.NumberInput(
                attrs={"class": "form-control", "placeholder": "150% of baseline"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["high_baseline"].required = False

    def clean(self):
        cleaned = super().clean()
        # The statutory high-cost baseline (AK, HI, GU, VI) is 150% of the
        # national one, so a blank one is filled in.
        if cleaned.get("baseline") and not cleaned.get("high_baseline"):
            cleaned["high_baseline"] = cleaned["baseline"] * 3 // 2
        return cleaned


class FinancialStatusForm(forms.ModelForm):
    class Meta:
        model = FinancialStatus
        fields = "__all__"
        widgets = {
            "purchase_date": forms.TextInput(
                attrs={"placeholder": "MM/DD/YYYY", "class": "date-input"}
            ),
            "original_loan_date": forms.TextInput(
                attrs={"placeholder": "MM/DD/YYYY", "class": "date-input"}
            ),
            "va_loan_date": forms.TextInput(
                attrs={"placeholder": "MM/DD/YYYY", "class": "date-input"}
            ),
            "created_at": forms.TextInput(
                attrs={"placeholder": "MM/DD/YYYY", "class": "date-input"}
            ),
            # Add numeric input widgets for all decimal and integer fields
            "home_market_value": forms.NumberInput(
                attrs={
                    "class": "numeric-field",
                    "step": "0.01",
                    "placeholder": "e.g., 250000",
                }
            ),
            "purchase_price": forms.NumberInput(
                attrs={
                    "class": "numeric-field",
                    "step": "0.01",
                    "placeholder": "e.g., 200000",
                }
            ),
            "property_taxes": forms.NumberInput(
                attrs={
                    "class": "numeric-field",
                    "step": "0.01",
                    "placeholder": "e.g., 3000",
                }
            ),
            "all_balances": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "monthly_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "current_balances": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "non_mortgage_heloc_balances": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "mortgage_overall_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "original_loan_amount": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "mortgage_highest_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "mortgage_monthly_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "mortgage_highest_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "mortgage_current_rate": forms.NumberInput(
                attrs={
                    "class": "numeric-field",
                    "step": "0.01",
                    "placeholder": "e.g., 3.5",
                }
            ),
            "mortgage_term_length": forms.NumberInput(
                attrs={"class": "numeric-field", "placeholder": "e.g., 360"}
            ),
            "mortgage_secondary_number": forms.NumberInput(
                attrs={"class": "numeric-field"}
            ),
            "second_mortgage_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "second_mortgage_monthly_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "second_mortgage_current_rate": forms.NumberInput(
                attrs={
                    "class": "numeric-field",
                    "step": "0.01",
                    "placeholder": "e.g., 7.5",
                }
            ),
            "second_mortgage_term_length": forms.NumberInput(
                attrs={"class": "numeric-field", "placeholder": "e.g., 360"}
            ),
            "resolving_debt": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "resolving_debt_monthly_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "bankcard_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "heloc_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "personal_finance_total_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "installment_debt": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "installment_debt_wo_student_loan": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "installment_total_monthly_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "installment_estimated_monthly_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "installment_max_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "auto_loan_total_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "auto_loan_max_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "auto_loan_max_payment_2": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "student_loan_balance": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "student_loan_payment": forms.NumberInput(
                attrs={"class": "numeric-field", "step": "0.01"}
            ),
            "consolidate_student_loans": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "new_term_with_goodloan": forms.NumberInput(
                attrs={"class": "numeric-field", "placeholder": "e.g., 360"}
            ),
            "homeowners_insurance_annual": forms.NumberInput(
                attrs={
                    "class": "numeric-field",
                    "step": "0.01",
                    "placeholder": "e.g., 1200",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Set today's date as default for created_at field (only for new records)
        if not self.instance.pk and not self.initial:
            today = datetime.date.today()
            today_formatted = today.strftime("%m/%d/%Y")
            self.fields["created_at"].initial = today_formatted

        # Convert stored date formats to MM/DD/YYYY for display
        if self.instance.pk:  # Only for existing records
            # Convert created_at from YYYY-MM-DD to MM/DD/YYYY
            if self.instance.created_at:
                try:
                    if isinstance(self.instance.created_at, str):
                        # Handle string format YYYY-MM-DD
                        date_obj = datetime.datetime.strptime(
                            self.instance.created_at, "%Y-%m-%d"
                        )
                    else:
                        # Handle date object
                        date_obj = self.instance.created_at
                    self.fields["created_at"].initial = date_obj.strftime("%m/%d/%Y")
                except (ValueError, AttributeError):
                    pass

            # Convert purchase_date from DD/MM/YYYY to MM/DD/YYYY
            purchase_date = parse_purchase_date(self.instance.purchase_date)
            if purchase_date:
                self.fields["purchase_date"].initial = purchase_date.strftime(
                    "%m/%d/%Y"
                )

            # Convert original_loan_date from YYYYMMDD or YYYYMMDD.0 to MM/DD/YYYY
            if self.instance.original_loan_date:
                try:
                    raw = str(self.instance.original_loan_date).strip()
                    date_str = raw.split(".", 1)[0] if "." in raw else raw
                    if len(date_str) == 8 and date_str.isdigit():
                        date_obj = datetime.datetime.strptime(date_str, "%Y%m%d")
                        self.fields["original_loan_date"].initial = date_obj.strftime(
                            "%m/%d/%Y"
                        )
                except (ValueError, AttributeError):
                    pass

            # Convert va_loan_date from YYYYMMDD or YYYYMMDD.0 to MM/DD/YYYY
            if self.instance.va_loan_date:
                try:
                    raw = str(self.instance.va_loan_date).strip()
                    date_str = raw.split(".", 1)[0] if "." in raw else raw
                    if len(date_str) == 8 and date_str.isdigit():
                        date_obj = datetime.datetime.strptime(date_str, "%Y%m%d")
                        self.fields["va_loan_date"].initial = date_obj.strftime(
                            "%m/%d/%Y"
                        )
                except (ValueError, AttributeError):
                    pass

    def clean_purchase_date(self):
        data = self.cleaned_data.get("purchase_date")
        if data:
            # If it's already a date object, return it as is
            if isinstance(data, (datetime.date, datetime.datetime)):
                return data

            # If it's a string, validate the format
            if isinstance(data, str):
                try:
                    # Expecting format: "MM/DD/YYYY"
                    datetime.datetime.strptime(data, "%m/%d/%Y")
                except ValueError:
                    raise forms.ValidationError(
                        "Date must be in the format 'MM/DD/YYYY'."
                    )
            else:
                raise forms.ValidationError("Invalid date format.")
        return data

    def clean_mortgage_current_rate(self):
        """EXSTNGIMPL-160: keep impossible rates out by hand as well as by feed.

        Blank stays allowed -- the column is nullable and most edits never
        touch it. The bounds are the ones the provenance dot already uses, so a
        value that saves clean is a value that renders green.
        """
        rate = self.cleaned_data.get("mortgage_current_rate")
        if rate is None:
            return rate
        if not (RATE_MIN <= rate <= RATE_MAX):
            raise forms.ValidationError(
                f"Mortgage rate must be between {RATE_MIN}% and {RATE_MAX}%. "
                "Enter it as a percent, so 5.75 for 5.75%. Leave it blank if "
                "it is not known."
            )
        return rate

    def clean_original_loan_date(self):
        data = self.cleaned_data.get("original_loan_date")
        if data:
            # If it's already a date object, return it as is
            if isinstance(data, (datetime.date, datetime.datetime)):
                return data

            # If it's a string, validate the format
            if isinstance(data, str):
                try:
                    # Expecting format: "MM/DD/YYYY"
                    datetime.datetime.strptime(data, "%m/%d/%Y")
                except ValueError:
                    raise forms.ValidationError(
                        "Date must be in the format 'MM/DD/YYYY'."
                    )
            else:
                raise forms.ValidationError("Invalid date format.")
        return data

    def clean_va_loan_date(self):
        data = self.cleaned_data.get("va_loan_date")
        if data:
            # If it's already a date object, return it as is
            if isinstance(data, (datetime.date, datetime.datetime)):
                return data

            # If it's a string, validate the format
            if isinstance(data, str):
                try:
                    # Expecting format: "MM/DD/YYYY"
                    datetime.datetime.strptime(data, "%m/%d/%Y")
                except ValueError:
                    raise forms.ValidationError(
                        "Date must be in the format 'MM/DD/YYYY'."
                    )
            else:
                raise forms.ValidationError("Invalid date format.")
        return data

    def clean_created_at(self):
        data = self.cleaned_data.get("created_at")
        if data:
            # If it's already a date object, return it as is
            if isinstance(data, (datetime.date, datetime.datetime)):
                return data

            # If it's a string, validate the format
            if isinstance(data, str):
                try:
                    # Expecting format: "MM/DD/YYYY"
                    datetime.datetime.strptime(data, "%m/%d/%Y")
                except ValueError:
                    raise forms.ValidationError(
                        "Date must be in the format 'MM/DD/YYYY'."
                    )
            else:
                raise forms.ValidationError("Invalid date format.")
        return data

    def save(self, commit=True):
        instance = super().save(commit=False)

        # Transform date formats before saving
        if self.cleaned_data.get("purchase_date"):
            # Convert MM/DD/YYYY to DD/MM/YYYY for storage
            date_obj = datetime.datetime.strptime(
                self.cleaned_data["purchase_date"], "%m/%d/%Y"
            )
            instance.purchase_date = date_obj.strftime("%d/%m/%Y")

        if self.cleaned_data.get("original_loan_date"):
            # Convert MM/DD/YYYY to YYYYMMDD
            date_obj = datetime.datetime.strptime(
                self.cleaned_data["original_loan_date"], "%m/%d/%Y"
            )
            instance.original_loan_date = date_obj.strftime("%Y%m%d")

        if self.cleaned_data.get("va_loan_date"):
            # Convert MM/DD/YYYY to YYYYMMDD
            date_obj = datetime.datetime.strptime(
                self.cleaned_data["va_loan_date"], "%m/%d/%Y"
            )
            instance.va_loan_date = date_obj.strftime("%Y%m%d")

        if commit:
            instance.save()
        return instance


class FinancialMetricsForm(forms.ModelForm):
    class Meta:
        model = FinancialMetrics
        fields = "__all__"
        widgets = {
            "open_accounts_count": forms.NumberInput(
                attrs={"class": "numeric-field", "placeholder": "e.g., 5", "min": "0"}
            ),
            "created_date": forms.TextInput(
                attrs={"placeholder": "MM/DD/YYYY", "class": "date-input"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Set today's date as default for created_date field (only for new records)
        if not self.instance.pk and not self.initial:
            today = datetime.date.today()
            today_formatted = today.strftime("%m/%d/%Y")
            self.fields["created_date"].initial = today_formatted

        # Convert stored date formats to MM/DD/YYYY for display
        if self.instance.pk:  # Only for existing records
            # Convert created_date from YYYY-MM-DD to MM/DD/YYYY
            if self.instance.created_date:
                try:
                    if isinstance(self.instance.created_date, str):
                        # Handle string format YYYY-MM-DD
                        date_obj = datetime.datetime.strptime(
                            self.instance.created_date, "%Y-%m-%d"
                        )
                    else:
                        # Handle date object
                        date_obj = self.instance.created_date
                    self.fields["created_date"].initial = date_obj.strftime("%m/%d/%Y")
                except (ValueError, AttributeError):
                    pass

    def clean_open_accounts_count(self):
        data = self.cleaned_data.get("open_accounts_count")
        if data is not None and data < 0:
            raise forms.ValidationError("Open accounts count cannot be negative.")
        return data

    def clean_created_date(self):
        data = self.cleaned_data.get("created_date")
        if data:
            # If it's already a date object, return it as is
            if isinstance(data, (datetime.date, datetime.datetime)):
                return data

            # If it's a string, validate the format
            if isinstance(data, str):
                try:
                    # Expecting format: "MM/DD/YYYY"
                    datetime.datetime.strptime(data, "%m/%d/%Y")
                except ValueError:
                    raise forms.ValidationError(
                        "Date must be in the format 'MM/DD/YYYY'."
                    )
            else:
                raise forms.ValidationError("Invalid date format.")
        return data

    def save(self, commit=True):
        instance = super().save(commit=False)

        # Note: created_date is not transformed in save() method,
        # similar to how created_at is handled in FinancialStatusForm

        if commit:
            instance.save()
        return instance


class SoftPullEntryForm(forms.ModelForm):
    class Meta:
        model = SoftPullEntry
        fields = ["category", "balance_amount", "payment_amount", "lender"]
        widgets = {
            "category": forms.Select(attrs={"class": "form-control"}),
            "balance_amount": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "placeholder": "$1,000"}
            ),
            "payment_amount": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "placeholder": "$1,000"}
            ),
            "lender": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "AMEX"}
            ),
        }

    def clean_balance_amount(self):
        data = self.cleaned_data.get("balance_amount")
        if data is not None and data < 0:
            raise forms.ValidationError("Balance amount cannot be negative.")
        return data

    def clean_payment_amount(self):
        data = self.cleaned_data.get("payment_amount")
        if data is not None and data < 0:
            raise forms.ValidationError("Payment amount cannot be negative.")
        return data
