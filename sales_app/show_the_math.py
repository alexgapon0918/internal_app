"""The Dev group's "See the math": each client-page figure, worked out live.

Gated on auth_app.can_see_the_math (the "Dev" group, auth_app migration 0011),
on the client page only (``allowed``).

``MATH`` maps a figure key to (steps, source). Each step is ``"name = expr"``,
the engine's own calculation written out: ``expr`` is Python arithmetic over
calculated_data keys (or, for a 15-year / DSCR figure, dotted paths into the
row or record it is read from), earlier steps' names, and the functions in
``_functions()`` -- the engine's own helpers, so an amortization or rate solve
runs the same code the engine ran. A step starting with ``#`` is a note.

``explain`` runs the steps on the client's live values and shows each one as
arithmetic with the numbers in it, then checks the last step against the
figure the engine produced: a mismatch means the engine and its written-out
math disagree. The steps are read off the line in ``source``; when the engine
changes, change them too (the tests run them against the engine).
"""

import ast
import math
import operator
from decimal import Decimal

_MISSING = object()

_BINARY = {
    ast.Add: (operator.add, "+"),
    ast.Sub: (operator.sub, "−"),
    ast.Mult: (operator.mul, "×"),
    ast.Div: (operator.truediv, "÷"),
    ast.FloorDiv: (operator.floordiv, "//"),
    ast.Mod: (operator.mod, "%"),
    ast.Pow: (operator.pow, "^"),
}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Not: operator.not_}
_COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


def allowed(user):
    """Whether ``user`` is in the Dev group.

    Only the client page asks (views.user_detail sets ``show_math``): the
    partials it shares with books, letters and emails must never print the
    toggle into something a client receives. An unsaved user (the
    surface-parity checker's rep) has no permissions to look up, and asking
    would raise, so it is a no.
    """
    return bool(
        user is not None and user.pk and user.has_perm("auth_app.can_see_the_math")
    )


_FUNCTIONS = None


def _functions():
    """What a step may call: arithmetic builtins and the engine's own helpers."""
    global _FUNCTIONS
    if _FUNCTIONS is None:
        import inspect

        from sales_app import (
            client_types,
            dscr,
            dscr_projection,
            figures,
            scenario_15yr,
            services,
        )

        found = {}
        for module in (
            services,
            figures,
            scenario_15yr,
            dscr,
            dscr_projection,
            client_types,
        ):
            for name, fn in vars(module).items():
                if (
                    not name.startswith("__")
                    and inspect.isfunction(fn)
                    and fn.__module__ == module.__name__
                ):
                    found.setdefault(name, fn)
        found.update(
            min=min,
            max=max,
            round=round,
            abs=abs,
            int=int,
            float=float,
            sum=sum,
            len=len,
            bool=bool,
            str=str,
            Decimal=Decimal,
            floor=math.floor,
            ceil=math.ceil,
            log=math.log,
            sqrt=math.sqrt,
        )
        _FUNCTIONS = found
    return _FUNCTIONS


def _values(calculated_data):
    data = calculated_data or {}
    sections = {
        name: data.get(name) or {}
        for name in ("userData", "financialData", "calculatedData")
    }
    # Each key by name, and each whole section for a helper that takes one.
    return {
        **sections["userData"],
        **sections["financialData"],
        **sections["calculatedData"],
        **sections,
    }


def _dotted(node):
    """``a.b.c`` as a string when ``node`` is a plain name or attribute chain."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        root = _dotted(node.value)
        return None if root is None else f"{root}.{node.attr}"
    return None


class _Step:
    """One ``name = expr`` line, evaluated against live values."""

    def __init__(self, names, scope, values):
        self.names, self.scope, self.values = names, scope, values

    def lookup(self, path):
        if any(part.startswith("_") for part in path.split(".")):
            raise NameError(f"{path} is private")
        if path in self.names:
            return self.names[path]
        value = self.scope
        if value is not None:
            for part in path.split("."):
                if isinstance(value, dict):
                    value = value.get(part, _MISSING)
                else:
                    value = getattr(value, part, _MISSING)
                if value is _MISSING:
                    break
            if value is not _MISSING:
                return value
        value = self.values.get(path, _MISSING)
        if value is _MISSING:
            raise NameError(f"{path} is not on this page")
        return value

    def run(self, node):
        if isinstance(node, ast.Constant):
            return node.value
        path = _dotted(node)
        if path is not None:
            return self.lookup(path)
        if isinstance(node, ast.BinOp):
            left, right = self.run(node.left), self.run(node.right)
            if isinstance(left, Decimal) != isinstance(right, Decimal):
                left, right = _float(left), _float(right)
            return _BINARY[type(node.op)][0](left, right)
        if isinstance(node, ast.UnaryOp):
            return _UNARY[type(node.op)](self.run(node.operand))
        if isinstance(node, ast.BoolOp):
            value = None
            for item in node.values:
                value = self.run(item)
                if isinstance(node.op, ast.And) != bool(value):
                    return value
            return value
        if isinstance(node, ast.Compare):
            left = self.run(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = self.run(comparator)
                if not _COMPARE[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.run(node.body if self.run(node.test) else node.orelse)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = _functions().get(node.func.id)
            if fn is None:
                raise NameError(f"{node.func.id}() is not an engine helper")
            args = [self.run(arg) for arg in node.args]
            kwargs = {kw.arg: self.run(kw.value) for kw in node.keywords}
            return fn(*args, **kwargs)
        if isinstance(node, (ast.Tuple, ast.List)):
            return [self.run(item) for item in node.elts]
        if isinstance(node, ast.Dict) and None not in node.keys:
            return {self.run(k): self.run(v) for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.Subscript):
            return self.run(node.value)[self.run(node.slice)]
        raise ValueError(f"{type(node).__name__} is not allowed in a step")

    def show(self, expr, tree):
        """``expr`` with every looked-up name replaced by its live value."""
        spans = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                continue
            path = _dotted(node)
            if path is None or (isinstance(node, ast.Name) and node.id in _functions()):
                continue
            try:
                spans.append(
                    (node.col_offset, node.end_col_offset, fmt(self.lookup(path)))
                )
            except NameError:
                continue
        # Outermost spans only: a.b.c also walks a.b and a.
        spans.sort(key=lambda s: (s[0], -s[1]))
        kept, end = [], -1
        for start, stop, text in spans:
            if start >= end:
                kept.append((start, stop, text))
                end = stop
        out = expr
        for start, stop, text in reversed(kept):
            out = out[:start] + text + out[stop:]
        for code, sign in (
            (" * ", " × "),
            (" / ", " ÷ "),
            (" - ", " − "),
            (" ** ", " ^ "),
        ):
            out = out.replace(code, sign)
        return out


def _float(value):
    return float(value) if isinstance(value, Decimal) else value


def fmt(value):
    """A live value as a developer reads it: 1,245.22 / 0.00161034 / None."""
    if isinstance(value, bool) or value is None:
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, (float, Decimal)):
        number = float(value)
        if not math.isfinite(number):
            return str(number)
        if number == int(number) and abs(number) < 1e15:
            return f"{int(number):,}"
        if abs(number) >= 1000:
            return f"{number:,.2f}"
        return f"{number:.8f}".rstrip("0").rstrip(".")
    if isinstance(value, str):
        return repr(value)
    text = str(value)
    if isinstance(value, (dict, list, tuple)) and len(text) > 120:
        return (
            f"{{{len(value)} items}}"
            if isinstance(value, dict)
            else f"[{len(value)} items]"
        )
    return text


def _same(a, b):
    if a is None or b is None:
        return a is b
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-9)
    except (TypeError, ValueError):
        return a == b


def explain(key, calculated_data, result=None, scope=None):
    """The figure worked out live, or None when no steps are recorded.

    Returns {key, lines: [{text, note}], result, check, source}. ``check`` is
    "match", "mismatch" (with the engine's value in ``result``), "error" (a
    step could not run; its line says why) or "input" (only notes: a figure
    read from the record, not calculated). ``result`` is the figure's own
    value when it is not a calculated_data key (rate_difference, a 15-year or
    DSCR figure); ``scope`` is the dict or object it was read from.
    """
    entry = MATH.get(key)
    if entry is None:
        return None
    steps, source = entry
    values = _values(calculated_data)
    engine = values.get(key) if result is None else result
    names, lines, value, failed = {}, [], _MISSING, False
    step = _Step(names, scope, values)
    for line in steps:
        if line.startswith("#"):
            lines.append({"text": line[1:].strip(), "note": True})
            continue
        name, expr = (part.strip() for part in line.split("=", 1))
        tree = ast.parse(expr, mode="eval").body
        shown = step.show(expr, tree)
        try:
            value = step.run(tree)
        except Exception as exc:  # a step that cannot run says why, in place
            failed = True
            lines.append(
                {"text": f"{name} = {shown} → can't compute: {exc}", "note": False}
            )
            break
        names[name] = value
        lines.append({"text": f"{name} = {shown} = {fmt(value)}", "note": False})
    if not failed and all(line.startswith("#") for line in steps):
        check = "input"
    elif failed or value is _MISSING:
        check = "error"
    else:
        check = "match" if _same(value, engine) else "mismatch"
    return {
        "key": key,
        "lines": lines,
        "result": fmt(engine),
        "check": check,
        "source": source,
    }


MATH = {
    # The engine: services.py UserFinancialStatus.financial_calculations
    "baseGoodloanRate": (
        (
            "# a rep's rate on this file wins; else the product's base_rates row (the FHA row when the client has an fha_calculations row)",
            "override = get_base_rate_override(userId)",
            "product_rate = get_base_rate(3 if isFhaClient else level)",
            "baseGoodloanRate = override if override is not None else product_rate",
        ),
        "services.py:5084",
    ),
    "personalizedGoodloanRate": (
        (
            "# a rep's quoted loan amount / rate is not on this page; when one is set it replaces the derived figures below",
            "family = 'fha' if isFhaClient else 'va' if level in [1, 2] else None",
            "rollout = isFhaClient and fha_loan_amount_is_derived_for(userId)",
            "fha_cap = fha_cashout_ltv_ceiling(level, homeMarketValue, userId)",
            "frozen_capped = isFhaClient and not rollout and fha_cap is not None and (fhaNewOfferedLoan or 0) / 1.0175 > fha_cap",
            "# priced on the loan before a financed VA fee / UFMIP, except an uncapped non-rollout FHA file, which keeps the pipeline loan with UFMIP in it",
            "priced_loan = newLoanAmountGoodLoan / 1.0175 if isFhaClient and (rollout or frozen_capped) else newLoanAmountGoodLoan - vaFundingFee",
            "ltv = priced_loan / homeMarketValue if (homeMarketValue or 0) > 0 else 1.0",
            "rate = calculate_new_rate(ltv=ltv, loan_amount=priced_loan, fico_score=fico, today_base_rate=baseGoodloanRate, state=state, family=family, purpose='irrrl' if level == 2 else 'cash_out')",
            "llpa = 0 if isHomeEquityLoan else rate - baseGoodloanRate",
            "personalizedGoodloanRate = (baseGoodloanRate + llpa) if quoteAvailable else None",
        ),
        "services.py:5953",
    ),
    "newLoanAmountGoodLoan": (
        (
            "# a rep's quoted loan amount / rate is not on this page; when one is set it replaces the derived figures below",
            "kept = mortgageOverallBalance if isHomeEquityLoan else 0",
            "debt = max(planNonMortgageBalance + totalMortgageBalance - kept, 0) + requestedCashOut",
            "mortgage_balance = totalMortgageBalance if isDscrClient else (mortgageHighestBalance or 0)",
            "cap = max_ltv_cap_for_level(level)",
            "ceiling = (max(cap * homeMarketValue - seniorLienBalance, 0) if cap < 1 else max(homeMarketValue, mortgage_balance)) if (homeMarketValue or 0) > 0 else float('inf')",
            "uplift = 1.025 if level == 2 else 1.06 if isHomeEquityLoan else 1.04",
            "sized = (mortgage_balance if level == 2 else debt) * uplift",
            "pre_fee_loan = sized if level == 2 else min(sized, ceiling)",
            "# VA fee: va_funding_fee_exempt and va_benefit_used_before are not on this page, so only the disability / homestead waiver is applied and cash-out is charged the non-first-use 3.3%",
            "fee_rate = va_funding_fee_rate(level, propertyTaxExempt or possibleDisability == 'Yes')",
            "fee_ceiling = 0 if level == 2 else ceiling",
            "full_fee = round(pre_fee_loan * fee_rate, 2)",
            "fee_fits = fee_ceiling <= 0 or pre_fee_loan + full_fee <= fee_ceiling",
            "base_loan = pre_fee_loan if fee_fits else fee_ceiling / (1 + fee_rate)",
            "va_fee = full_fee if fee_fits else round(base_loan * fee_rate, 2)",
            "# FHA: fha_calculations.base_loan_amount / fha_limit are not on this page; the pipeline stores new_offered = base × 1.0175, and the county limit (rollout clients only) is not applied here",
            "rollout = isFhaClient and fha_loan_amount_is_derived_for(userId)",
            "fha_cap = fha_cashout_ltv_ceiling(level, homeMarketValue, userId)",
            "pipeline_base = (fhaNewOfferedLoan or 0) / 1.0175 if isFhaClient else 0",
            "frozen_capped = isFhaClient and not rollout and fha_cap is not None and pipeline_base > fha_cap",
            "rollout_base = min(base_loan + va_fee, fha_cap) if fha_cap is not None else base_loan + va_fee",
            "loan = (rollout_base * 1.0175 if rollout else fha_cap * 1.0175 if frozen_capped else (fhaNewOfferedLoan or 0)) if isFhaClient else base_loan + va_fee",
            "newLoanAmountGoodLoan = loan if quoteAvailable else None",
        ),
        "services.py:5574",
    ),
    "leftoverBalance": (
        (
            "# a rep's quoted loan amount / rate is not on this page; when one is set it replaces the derived figures below",
            "kept = mortgageOverallBalance if isHomeEquityLoan else 0",
            "debt = max(planNonMortgageBalance + totalMortgageBalance - kept, 0) + requestedCashOut",
            "mortgage_balance = totalMortgageBalance if isDscrClient else (mortgageHighestBalance or 0)",
            "cap = max_ltv_cap_for_level(level)",
            "ceiling = (max(cap * homeMarketValue - seniorLienBalance, 0) if cap < 1 else max(homeMarketValue, mortgage_balance)) if (homeMarketValue or 0) > 0 else float('inf')",
            "uplift = 1.025 if level == 2 else 1.06 if isHomeEquityLoan else 1.04",
            "sized = (mortgage_balance if level == 2 else debt) * uplift",
            "pre_fee_loan = sized if level == 2 else min(sized, ceiling)",
            "# VA fee: va_funding_fee_exempt and va_benefit_used_before are not on this page, so only the disability / homestead waiver is applied and cash-out is charged the non-first-use 3.3%",
            "fee_rate = va_funding_fee_rate(level, propertyTaxExempt or possibleDisability == 'Yes')",
            "fee_ceiling = 0 if level == 2 else ceiling",
            "full_fee = round(pre_fee_loan * fee_rate, 2)",
            "fee_fits = fee_ceiling <= 0 or pre_fee_loan + full_fee <= fee_ceiling",
            "base_loan = pre_fee_loan if fee_fits else fee_ceiling / (1 + fee_rate)",
            "va_fee = full_fee if fee_fits else round(base_loan * fee_rate, 2)",
            "# FHA: fha_calculations.base_loan_amount / fha_limit are not on this page; the pipeline stores new_offered = base × 1.0175, and the county limit (rollout clients only) is not applied here",
            "rollout = isFhaClient and fha_loan_amount_is_derived_for(userId)",
            "fha_cap = fha_cashout_ltv_ceiling(level, homeMarketValue, userId)",
            "pipeline_base = (fhaNewOfferedLoan or 0) / 1.0175 if isFhaClient else 0",
            "frozen_capped = isFhaClient and not rollout and fha_cap is not None and pipeline_base > fha_cap",
            "rollout_base = min(base_loan + va_fee, fha_cap) if fha_cap is not None else base_loan + va_fee",
            "# unfunded debt carries no closing-cost uplift: a cap's excess in loan dollars ÷ uplift is the debt it no longer funds",
            "overflow = 0 if level == 2 or sized <= ceiling else debt - ceiling / uplift",
            "fee_shortfall = (pre_fee_loan - base_loan) / uplift",
            "derived = overflow + fee_shortfall",
            "fha_left = (derived + max(base_loan + va_fee - fha_cap, 0) / uplift if fha_cap is not None else derived) if rollout else ((pipeline_base - fha_cap) / 1.04 if frozen_capped else 0)",
            "left = fha_left if isFhaClient else derived",
            "# IRRRL: the debt the skipped payments do not clear; home equity: requested cash left unfunded is not debt",
            "leftoverBalance = (irrrlBalanceStillOwed if level == 2 else max(left - requestedCashOut, 0) if isHomeEquityLoan else left) if quoteAvailable else None",
        ),
        "services.py:5464",
    ),
    "estimatedClosingCost": (
        (
            "# a rep's quoted loan amount / rate is not on this page; when one is set it replaces the derived figures below",
            "kept = mortgageOverallBalance if isHomeEquityLoan else 0",
            "debt = max(planNonMortgageBalance + totalMortgageBalance - kept, 0) + requestedCashOut",
            "mortgage_balance = totalMortgageBalance if isDscrClient else (mortgageHighestBalance or 0)",
            "cap = max_ltv_cap_for_level(level)",
            "ceiling = (max(cap * homeMarketValue - seniorLienBalance, 0) if cap < 1 else max(homeMarketValue, mortgage_balance)) if (homeMarketValue or 0) > 0 else float('inf')",
            "uplift = 1.025 if level == 2 else 1.06 if isHomeEquityLoan else 1.04",
            "sized = (mortgage_balance if level == 2 else debt) * uplift",
            "pre_fee_loan = sized if level == 2 else min(sized, ceiling)",
            "# VA fee: va_funding_fee_exempt and va_benefit_used_before are not on this page, so only the disability / homestead waiver is applied and cash-out is charged the non-first-use 3.3%",
            "fee_rate = va_funding_fee_rate(level, propertyTaxExempt or possibleDisability == 'Yes')",
            "fee_ceiling = 0 if level == 2 else ceiling",
            "full_fee = round(pre_fee_loan * fee_rate, 2)",
            "fee_fits = fee_ceiling <= 0 or pre_fee_loan + full_fee <= fee_ceiling",
            "base_loan = pre_fee_loan if fee_fits else fee_ceiling / (1 + fee_rate)",
            "va_fee = full_fee if fee_fits else round(base_loan * fee_rate, 2)",
            "# FHA: fha_calculations.base_loan_amount / fha_limit are not on this page; the pipeline stores new_offered = base × 1.0175, and the county limit (rollout clients only) is not applied here",
            "rollout = isFhaClient and fha_loan_amount_is_derived_for(userId)",
            "fha_cap = fha_cashout_ltv_ceiling(level, homeMarketValue, userId)",
            "pipeline_base = (fhaNewOfferedLoan or 0) / 1.0175 if isFhaClient else 0",
            "frozen_capped = isFhaClient and not rollout and fha_cap is not None and pipeline_base > fha_cap",
            "rollout_base = min(base_loan + va_fee, fha_cap) if fha_cap is not None else base_loan + va_fee",
            "# unfunded debt carries no closing-cost uplift: a cap's excess in loan dollars ÷ uplift is the debt it no longer funds",
            "overflow = 0 if level == 2 or sized <= ceiling else debt - ceiling / uplift",
            "fee_shortfall = (pre_fee_loan - base_loan) / uplift",
            "derived = overflow + fee_shortfall",
            "fha_left = (derived + max(base_loan + va_fee - fha_cap, 0) / uplift if fha_cap is not None else derived) if rollout else ((pipeline_base - fha_cap) / 1.04 if frozen_capped else 0)",
            "closing = sized - (mortgage_balance if level == 2 else debt) if level == 2 or sized <= ceiling else pre_fee_loan - pre_fee_loan / uplift",
            "closing = closing if fee_fits else base_loan - base_loan / uplift",
            "# FHA rollout: debt a cap left unfunded is not paid from the base",
            "estimatedClosingCost = (rollout_base - (debt - fha_left) if rollout else closing) if quoteAvailable else None",
        ),
        "services.py:5464",
    ),
    "vaFundingFee": (
        (
            "# a rep's quoted loan amount / rate is not on this page; when one is set it replaces the derived figures below",
            "kept = mortgageOverallBalance if isHomeEquityLoan else 0",
            "debt = max(planNonMortgageBalance + totalMortgageBalance - kept, 0) + requestedCashOut",
            "mortgage_balance = totalMortgageBalance if isDscrClient else (mortgageHighestBalance or 0)",
            "cap = max_ltv_cap_for_level(level)",
            "ceiling = (max(cap * homeMarketValue - seniorLienBalance, 0) if cap < 1 else max(homeMarketValue, mortgage_balance)) if (homeMarketValue or 0) > 0 else float('inf')",
            "uplift = 1.025 if level == 2 else 1.06 if isHomeEquityLoan else 1.04",
            "sized = (mortgage_balance if level == 2 else debt) * uplift",
            "pre_fee_loan = sized if level == 2 else min(sized, ceiling)",
            "# VA fee: va_funding_fee_exempt and va_benefit_used_before are not on this page, so only the disability / homestead waiver is applied and cash-out is charged the non-first-use 3.3%",
            "fee_rate = va_funding_fee_rate(level, propertyTaxExempt or possibleDisability == 'Yes')",
            "fee_ceiling = 0 if level == 2 else ceiling",
            "full_fee = round(pre_fee_loan * fee_rate, 2)",
            "fee_fits = fee_ceiling <= 0 or pre_fee_loan + full_fee <= fee_ceiling",
            "base_loan = pre_fee_loan if fee_fits else fee_ceiling / (1 + fee_rate)",
            "va_fee = full_fee if fee_fits else round(base_loan * fee_rate, 2)",
            "vaFundingFee = va_fee if quoteAvailable else None",
        ),
        "services.py:5558",
    ),
    "newRateGoodLoan": (
        (
            "# a rep's quoted loan amount / rate is not on this page; when one is set it replaces the derived figures below",
            "family = 'fha' if isFhaClient else 'va' if level in [1, 2] else None",
            "rollout = isFhaClient and fha_loan_amount_is_derived_for(userId)",
            "fha_cap = fha_cashout_ltv_ceiling(level, homeMarketValue, userId)",
            "frozen_capped = isFhaClient and not rollout and fha_cap is not None and (fhaNewOfferedLoan or 0) / 1.0175 > fha_cap",
            "# priced on the loan before a financed VA fee / UFMIP, except an uncapped non-rollout FHA file, which keeps the pipeline loan with UFMIP in it",
            "priced_loan = newLoanAmountGoodLoan / 1.0175 if isFhaClient and (rollout or frozen_capped) else newLoanAmountGoodLoan - vaFundingFee",
            "ltv = priced_loan / homeMarketValue if (homeMarketValue or 0) > 0 else 1.0",
            "rate = calculate_new_rate(ltv=ltv, loan_amount=priced_loan, fico_score=fico, today_base_rate=baseGoodloanRate, state=state, family=family, purpose='irrrl' if level == 2 else 'cash_out')",
            "llpa = 0 if isHomeEquityLoan else rate - baseGoodloanRate",
            "newRateGoodLoan = (baseGoodloanRate + llpa) if quoteAvailable else None",
        ),
        "services.py:5953",
    ),
    "newPaymentGoodLoanNoEscrow": (
        (
            "loan = newLoanAmountGoodLoan",
            "r = newRateGoodLoan / 12",
            "n = newTermWithGoodloan if (newTermWithGoodloan or 0) > 0 else 360",
            "pi = 0 if loan <= 0 else loan / n if abs(r) < 1e-10 else r * loan * (1 + r) ** n / ((1 + r) ** n - 1)",
            "# FHA: the monthly MIP rides on top of P&I",
            "mip = (fhaMonthlyMip or 0) if isFhaClient and pi else 0",
            "newPaymentGoodLoanNoEscrow = (pi + mip) if quoteAvailable else None",
        ),
        "services.py:5976",
    ),
    "newTotalPaymentGoodLoan": (
        (
            "# home equity also keeps paying the first mortgage (keptMortgagePayment, 0 for every other level)",
            "newTotalPaymentGoodLoan = (newMortgagePaymentGoodLoan + max(leftoverPayment, 0) + keptMortgagePayment) if quoteAvailable else None",
        ),
        "services.py:6165",
    ),
    "newMortgagePaymentGoodLoan": (
        (
            "# home equity carries no escrow (estimatedMonthlyEscrow is 0 there)",
            "newMortgagePaymentGoodLoan = (newPaymentGoodLoanNoEscrow + estimatedMonthlyEscrow) if quoteAvailable else None",
        ),
        "services.py:6012",
    ),
    "totalLiabilityPayment": (
        (
            "# home equity also keeps paying the first mortgage (keptMortgagePayment, 0 for every other level)",
            "totalLiabilityPayment = (newMortgagePaymentGoodLoan + max(leftoverPayment, 0) + keptMortgagePayment) if quoteAvailable else None",
        ),
        "services.py:6165",
    ),
    "leftoverPayment": (
        (
            "ticked_payment = totalMonthlyPayment - untickedDebtPayment",
            "non_mortgage_payment = ticked_payment - totalMortgagePayment",
            "share = leftoverBalance / planNonMortgageBalance * non_mortgage_payment if leftoverBalance > 0 and planNonMortgageBalance > 0 else 0",
            "payoff_balance = max(planNonMortgageBalance + totalMortgageBalance - (mortgageOverallBalance if isHomeEquityLoan else 0), 0)",
            "payoff_payment = max(ticked_payment - keptMortgagePayment, 0)",
            "# IRRRL: the payment the skipped-payment payoff leaves; home equity: scaled on the payoff, not the non-mortgage debt",
            "leftoverPayment = (irrrlPaymentStillOwed if level == 2 else (payoff_payment * leftoverBalance / payoff_balance if payoff_balance > 0 else 0) if isHomeEquityLoan else share) if quoteAvailable else None",
        ),
        "services.py:5576",
    ),
    "paymentReduction": (
        (
            "# the ticked run's payment today (unticked accounts are paid on both sides)",
            "paymentReduction = ((totalMonthlyPayment - untickedDebtPayment) - totalLiabilityPayment) if quoteAvailable else None",
        ),
        "services.py:6170",
    ),
    "monthlyTaxSavingsWithGoodloan": (
        (
            "balance = min(totalMortgageBalance, 750000)",
            "current_rate = mortgageCurrentRate / 100",
            "# home equity: the deduction stays on the first mortgage at its own rate",
            "rate = current_rate if isHomeEquityLoan else newRateGoodLoan",
            "monthlyTaxSavingsWithGoodloan = ((balance * rate + (propertyTaxes or 0)) * 0.24 / 12) if quoteAvailable else None",
        ),
        "services.py:6175",
    ),
    "monthlyTaxSavings": (
        (
            "current_rate = mortgageCurrentRate / 100",
            "current = (min(totalMortgageBalance, 750000) * current_rate + (propertyTaxes or 0)) * 0.24 / 12",
            "monthlyTaxSavings = max(monthlyTaxSavingsWithGoodloan - current, 0) if quoteAvailable else None",
        ),
        "services.py:6203",
    ),
    "totalMonthlySavingsWithTaxes": (
        (
            "totalMonthlySavingsWithTaxes = (paymentReduction + monthlyTaxSavings) if quoteAvailable else None",
        ),
        "services.py:6207",
    ),
    "isFhaClient": (
        (
            "# the flag is 'an fha_calculations row exists' (never for home equity); the row is not on this page, so its own columns stand in (blank only when the row has none and the quote is unavailable)",
            "isFhaClient = fhaNewOfferedLoan is not None or fhaCountyName is not None or fhaLoanCapped is not None",
        ),
        "services.py:5090",
    ),
    "fhaMonthlyMip": (
        (
            "# FHA base = the financed loan less its 1.75% UFMIP (pipeline: base × 1.0175); VA levels with an FHA row carry no MIP. When the chart cannot price, the engine uses the pipeline's annual_mip_rate / monthly_mip, which are not on this page",
            "fha_base = newLoanAmountGoodLoan / 1.0175 if isFhaClient and level not in [1, 2] else 0",
            "fha_ltv = fha_base / homeMarketValue if (homeMarketValue or 0) > 0 else 0",
            "chart = fha_annual_mip_rate(fha_base, fha_ltv, newTermWithGoodloan)",
            "mip = round(fha_base * chart[0] / 12, 2) if chart[0] else 0",
            "fhaMonthlyMip = mip or None",
        ),
        "services.py:5852",
    ),
    "fhaUfmip": (
        (
            "# FHA base = the financed loan less its 1.75% UFMIP; VA levels with an FHA row pay no UFMIP",
            "fha_base = newLoanAmountGoodLoan / 1.0175 if isFhaClient and level not in [1, 2] else 0",
            "fhaUfmip = round(fha_base * 0.0175, 2) or None",
        ),
        "services.py:5851",
    ),
    "fhaAnnualMipRate": (
        (
            "# FHA base = the financed loan less its 1.75% UFMIP (pipeline: base × 1.0175); VA levels with an FHA row carry no MIP. When the chart cannot price, the engine uses the pipeline's annual_mip_rate / monthly_mip, which are not on this page",
            "fha_base = newLoanAmountGoodLoan / 1.0175 if isFhaClient and level not in [1, 2] else 0",
            "fha_ltv = fha_base / homeMarketValue if (homeMarketValue or 0) > 0 else 0",
            "chart = fha_annual_mip_rate(fha_base, fha_ltv, newTermWithGoodloan)",
            "fhaAnnualMipRate = chart[0]",
        ),
        "services.py:5833",
    ),
    "fhaMipDuration": (
        (
            "# FHA base = the financed loan less its 1.75% UFMIP (pipeline: base × 1.0175); VA levels with an FHA row carry no MIP. When the chart cannot price, the engine uses the pipeline's annual_mip_rate / monthly_mip, which are not on this page",
            "fha_base = newLoanAmountGoodLoan / 1.0175 if isFhaClient and level not in [1, 2] else 0",
            "fha_ltv = fha_base / homeMarketValue if (homeMarketValue or 0) > 0 else 0",
            "chart = fha_annual_mip_rate(fha_base, fha_ltv, newTermWithGoodloan)",
            "fhaMipDuration = chart[1]",
        ),
        "services.py:5833",
    ),
    "fhaNewOfferedLoan": (
        (
            "# Input: fha_calculations.new_offered_loan_amount as the pipeline stored it (float, 0 if NULL); None when the client has no fha_calculations row (or is a home-equity client), or when the quote is unavailable",
        ),
        "services.py:6829",
    ),
    "fhaCountyName": (
        (
            "# Input: fha_calculations.county_name as the pipeline stored it; None when the client has no fha_calculations row (or is a home-equity client)",
        ),
        "services.py:6830",
    ),
    "fhaLoanCapped": (
        (
            "# Input: fha_calculations.loan_capped as the pipeline stored it; None when the client has no fha_calculations row (or is a home-equity client)",
        ),
        "services.py:6831",
    ),
    "totalCreditCardInterestWithQuickRepay": (
        (
            "# when accounts are unticked the engine priced the TICKED debts, but this page's category balances are the all-debts ones",
            "priced_revolving = max((revolvingDebtReported or 0) - (secondMortgageFromRevolving or 0), 0)",
            "totalCreditCardInterestWithQuickRepay = round(priced_revolving * 1.5, 2)",
        ),
        "services.py:5184",
    ),
    "thatsEnoughToBuyHowManyCarsWithCreditCardInterest": (
        (
            "thatsEnoughToBuyHowManyCarsWithCreditCardInterest = round(totalCreditCardInterestWithQuickRepay / 30000)",
        ),
        "services.py:5186",
    ),
    "totalCreditCardInterestWithCurrentHabits": (
        (
            "# when accounts are unticked the engine priced the TICKED debts, but this page's category balances are the all-debts ones",
            "priced_revolving = max((revolvingDebtReported or 0) - (secondMortgageFromRevolving or 0), 0)",
            "bankcard = bankcardTradeBalance or 0",
            "split_heloc = max(priced_revolving - bankcard, 0) if bankcard > 0 else 0",
            "# a title HELOC is priced as one whatever the bankcard says",
            "heloc_part = max(split_heloc, helocMovedFromRevolving or 0) if helocSource == 'title' else split_heloc",
            "card_part = max(priced_revolving - heloc_part, 0) if helocSource == 'title' else (min(bankcard, priced_revolving) if bankcard > 0 else priced_revolving)",
            "# 36 months at 22% ÷ 12 paying max(3% of the balance, $25); average monthly interest × 360",
            "totalCreditCardInterestWithCurrentHabits = find_credit_card_interest_30_years(card_part)",
        ),
        "services.py:5180",
    ),
    "totalInterestToBePaid": (
        (
            "# when accounts are unticked the engine priced the TICKED debts, but this page's category balances are the all-debts ones",
            "priced_revolving = max((revolvingDebtReported or 0) - (secondMortgageFromRevolving or 0), 0)",
            "bankcard = bankcardTradeBalance or 0",
            "split_heloc = max(priced_revolving - bankcard, 0) if bankcard > 0 else 0",
            "# a title HELOC is priced as one whatever the bankcard says",
            "heloc_part = max(split_heloc, helocMovedFromRevolving or 0) if helocSource == 'title' else split_heloc",
            "card_part = max(priced_revolving - heloc_part, 0) if helocSource == 'title' else (min(bankcard, priced_revolving) if bankcard > 0 else priced_revolving)",
            "mortgage = find_mortgage_interest_over_the_term(mortgageOverallBalance, mortgageCurrentRate, mortgageTermLength)",
            "second_mortgage = find_mortgage_interest_over_the_term(secondMortgageBalance or 0, secondMortgageCurrentRate or 0, secondMortgageTermLength or 360)",
            "# a loan whose payment does not cover its interest contributes -1",
            "auto = calculate_remaining_interest(autoLoanTotalBalance, (autoLoanMaxPayment or 0) + (autoLoanMaxPayment2 or 0), 6)",
            "installment_balance = installment_debt_excluding_student(financialData)",
            "installment = calculate_remaining_interest(installment_balance, max(installmentTotalMonthlyPayment or 0, installmentEstimatedMonthlyPayment or 0), 10)",
            "cards = find_credit_card_interest_30_years(card_part)",
            "heloc = find_heloc_interest_over_30_years(heloc_part)",
            "totalInterestToBePaid = mortgage + second_mortgage + auto + installment + cards + heloc",
        ),
        "services.py:5205",
    ),
    "totalInterestToBePaidOnHighestMortgage": (
        (
            "interest_and_months = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=mortgageCurrentRate / 100, loan_amount=mortgageHighestBalance, total_periods=mortgageTermLength, extra_payment=0)",
            "totalInterestToBePaidOnHighestMortgage = interest_and_months[0]",
        ),
        "services.py:6235",
    ),
    "firstMonthInterestPaymentCurrent": (
        (
            "debt_refinanced = newLoanAmountGoodLoan - vaFundingFee - (fhaUfmip or 0) - estimatedClosingCost",
            "# home equity: the funded payoff at the payoff's own blended rate",
            "payoff_balance = max(planNonMortgageBalance + totalMortgageBalance - mortgageOverallBalance, 0) if isHomeEquityLoan else 0",
            "interest = max(payoff_balance - leftoverBalance, 0) * currentBlendedRate / 12 if isHomeEquityLoan else debt_refinanced * mortgageCurrentRate / 100 / 12",
            "firstMonthInterestPaymentCurrent = interest",
        ),
        "services.py:6515",
    ),
    "firstMonthInterestPaymentGoodloan": (
        (
            "firstMonthInterestPaymentGoodloan = (newLoanAmountGoodLoan * newRateGoodLoan / 12) if quoteAvailable else None",
        ),
        "services.py:6521",
    ),
    "firstMonthPrincipalPaymentCurrent": (
        (
            "# IRRRL: today's P&I, rebuilt from the original loan when the payment on file can service it",
            "r = mortgageCurrentRate / 100 / 12",
            "n = mortgageTermLength",
            "rebuild = level == 2 and (originalLoanAmount or 0) > 0 and (n or 0) > 0 and loan_amount_supported_by_payment(originalLoanAmount, totalMortgagePayment, mortgageCurrentRate, n)",
            "irrrl_pi = (originalLoanAmount / n if abs(r) < 1e-10 else originalLoanAmount * r * (1 + r) ** n / ((1 + r) ** n - 1)) if rebuild else totalMortgagePayment",
            "ticked_payment = totalMonthlyPayment - untickedDebtPayment",
            "payment = irrrl_pi if level == 2 else max(ticked_payment - keptMortgagePayment, 0) - max(leftoverPayment, 0) if isHomeEquityLoan else ticked_payment",
            "firstMonthPrincipalPaymentCurrent = payment - firstMonthInterestPaymentCurrent",
        ),
        "services.py:6525",
    ),
    "firstMonthPrincipalPaymentGoodloan": (
        (
            "firstMonthPrincipalPaymentGoodloan = (newPaymentGoodLoanNoEscrow - firstMonthInterestPaymentGoodloan) if quoteAvailable else None",
        ),
        "services.py:6542",
    ),
    "ageWhenCurrentDebtPaid": (
        (
            "months_lived = months_ago(birthYearMonth + '01')",
            "age = months_lived // 12",
            "months_paid = months_ago(originalLoanDate)",
            "ageWhenCurrentDebtPaid = round(age + (mortgageTermLength - months_paid) / 12)",
        ),
        "services.py:5270",
    ),
    "nonMortgageBalance": (
        (
            "bureau = max((nonMortgageHelocBalances or 0) - (secondMortgageFromInstallment or 0) - (secondMortgageFromRevolving or 0), 0)",
            "installment = installment_debt_excluding_student(financialData)",
            "categories = (revolvingDebt or 0) + installment + (autoLoanTotalBalance or 0)",
            "# the bureau total caps the category sum when it is known",
            "debts = categories if bureau == 0 else min(bureau, categories)",
            "nonMortgageBalance = debts + ((studentLoanBalance or 0) if consolidateStudentLoans else 0)",
        ),
        "services.py:5237",
    ),
    "totalCurrentBalance": (
        (
            "# the ticked debts plus the unticked accounts' balance",
            "totalCurrentBalance = planNonMortgageBalance + totalMortgageBalance + untickedDebtBalance",
        ),
        "views.py:3689",
    ),
    "totalMortgageBalance": (
        (
            "# ticked run: liens on another property (otherPropertyLienBalance) are already out of these inputs (DSCR: liens on the home are out)",
            "# HELOC counts only when its provenance is known; DSCR reads the first + second mortgage through its own combined field",
            "first_and_second = dscr_combined_mortgage_balance(financialData) if isDscrClient else (mortgageOverallBalance or 0) + (secondMortgageBalance or 0)",
            "totalMortgageBalance = first_and_second + ((helocBalance or 0) if helocProvenance != 'unknown' else 0)",
        ),
        "services.py:5136",
    ),
    "totalMortgagePayment": (
        (
            "# ticked run: other-property lien payments (otherPropertyLienPayment) are already out of these inputs",
            "# HELOC counts only when its provenance is known",
            "totalMortgagePayment = mortgageMonthlyPayment + secondMortgageMonthlyPayment + (helocMonthlyPayment if helocProvenance != 'unknown' else 0)",
        ),
        "services.py:5139",
    ),
    "totalNonMortgagePayment": (
        (
            "installment = installmentTotalMonthlyPayment if (installmentTotalMonthlyPayment or 0) > 0 else installmentEstimatedMonthlyPayment",
            "all_debts = (revolvingDebtMonthlyPayment or 0) + installment + (autoLoanMaxPayment or 0) + (autoLoanMaxPayment2 or 0) + ((studentLoanPayment or 0) if consolidateStudentLoans else 0)",
            "# the ticked figure, topped up to the all-debts one when accounts are unticked",
            "totalNonMortgagePayment = planNonMortgagePayment + max(all_debts - planNonMortgagePayment, 0)",
        ),
        "views.py:3696",
    ),
    "planPayoffPayment": (
        (
            "# the ticked non-mortgage payments plus the junior liens (second mortgage, HELOC)",
            "planPayoffPayment = planNonMortgagePayment + max(totalMortgagePayment - mortgageMonthlyPayment, 0)",
        ),
        "services.py:6854",
    ),
    "totalMonthlyPayment": (
        (
            "categorized = planNonMortgagePayment + totalMortgagePayment",
            "# HELOC of unknown provenance: the bureau's monthly total covers what the categories miss",
            "ticked = categorized if helocProvenance != 'unknown' or (monthlyPayment or 0) <= 0 else max(categorized, monthlyPayment)",
            "# IRRRL: today's housing payment (insurance already in it)",
            "today = currentHousingPayment + planNonMortgagePayment if level == 2 else ticked + insuranceAddedToCurrentPayment",
            "totalMonthlyPayment = today + untickedDebtPayment",
        ),
        "views.py:3686",
    ),
    "estimatedMonthlyEscrow": (
        (
            "escrow = (propertyTaxes or 0) / 12 + (homeownersInsuranceUsed / 12 if (homeownersInsuranceUsed or 0) > 0 else 125)",
            "# home equity: taxes and insurance stay in the first mortgage payment",
            "estimatedMonthlyEscrow = 0 if isHomeEquityLoan else escrow",
        ),
        "services.py:6012",
    ),
    "twoDeferredPayments": (
        (
            "# IRRRL: the payment the servicer collects, so not insurance paid outside escrow (insuranceAddedToCurrentPayment; a rebuilt-P&I file does not show that flag)",
            "one_payment = currentHousingPayment - (homeownersInsuranceUsed / 12 if insuranceAddedToCurrentPayment > 0 else 0) if level == 2 else (totalMortgagePayment or 0)",
            "# home equity replaces no mortgage, so nothing is deferred",
            "twoDeferredPayments = 0 if isHomeEquityLoan else one_payment * 2",
        ),
        "services.py:6474",
    ),
    "cashBenefitDeferredPayment5Escrows": (
        (
            "cashBenefitDeferredPayment5Escrows = twoDeferredPayments + estimatedMonthlyEscrow * 4.5",
        ),
        "services.py:6475",
    ),
    "currentHousingPayment": (
        (
            "# IRRRL only: P&I rebuilt from the original loan (when the payment on file can service it) plus escrow; else the payment on file",
            "r = mortgageCurrentRate / 100 / 12",
            "n = mortgageTermLength",
            "rebuild = (originalLoanAmount or 0) > 0 and (n or 0) > 0 and loan_amount_supported_by_payment(originalLoanAmount, totalMortgagePayment, mortgageCurrentRate, n)",
            "pi = (originalLoanAmount / n if abs(r) < 1e-10 else originalLoanAmount * r * (1 + r) ** n / ((1 + r) ** n - 1)) if rebuild else 0",
            "escrow = (propertyTaxes or 0) / 12 + (homeownersInsuranceUsed / 12 if (homeownersInsuranceUsed or 0) > 0 else 125)",
            "currentHousingPayment = (pi + escrow if rebuild else (totalMortgagePayment or 0) + insuranceAddedToCurrentPayment) if level == 2 else None",
        ),
        "services.py:5340",
    ),
    "irrrlCurrentRate": (
        (
            "irrrlCurrentRate = mortgageCurrentRate / 100 if mortgageCurrentRate not in [None, ''] else None",
        ),
        "services.py:6875",
    ),
    "firstYearFinancialImpactIrrrl": (
        (
            "firstYearFinancialImpactIrrrl = (irrrlMortgagePaymentChange or 0) * 12 + cashBenefitDeferredPayment5Escrows if level == 2 else None",
        ),
        "services.py:6060",
    ),
    "irrrlMortgagePaymentChange": (
        (
            "irrrlMortgagePaymentChange = currentHousingPayment - newMortgagePaymentGoodLoan if currentHousingPayment is not None else None",
        ),
        "services.py:6881",
    ),
    "irrrlPayoffCash": (
        (
            "irrrlPayoffCash = round(max(cashBenefitDeferredPayment5Escrows or 0, 0), 2) if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlPayoffCashUsed": (
        (
            "# the engine's own payoff search: loans paid only in full, cards pro rata, most payment removed wins (less cash on a tie). financialData is the all-debts one when accounts are unticked",
            "installment_balance = installment_debt_excluding_student(financialData) if level == 2 else None",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_balance, student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "payoff = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment) if level == 2 else None",
            "irrrlPayoffCashUsed = payoff['cash_used'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlPayoffCashLeft": (
        (
            "# the engine's own payoff search: loans paid only in full, cards pro rata, most payment removed wins (less cash on a tie). financialData is the all-debts one when accounts are unticked",
            "installment_balance = installment_debt_excluding_student(financialData) if level == 2 else None",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_balance, student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "payoff = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment) if level == 2 else None",
            "irrrlPayoffCashLeft = payoff['cash_left'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlPaymentEliminated": (
        (
            "# the engine's own payoff search: loans paid only in full, cards pro rata, most payment removed wins (less cash on a tie). financialData is the all-debts one when accounts are unticked",
            "installment_balance = installment_debt_excluding_student(financialData) if level == 2 else None",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_balance, student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "payoff = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment) if level == 2 else None",
            "irrrlPaymentEliminated = payoff['payment_eliminated'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlPaymentStillOwed": (
        (
            "# the engine's own payoff search: loans paid only in full, cards pro rata, most payment removed wins (less cash on a tie). financialData is the all-debts one when accounts are unticked",
            "installment_balance = installment_debt_excluding_student(financialData) if level == 2 else None",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_balance, student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "payoff = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment) if level == 2 else None",
            "irrrlPaymentStillOwed = payoff['payment_still_owed'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlBalanceStillOwed": (
        (
            "# the engine's own payoff search: loans paid only in full, cards pro rata, most payment removed wins (less cash on a tie). financialData is the all-debts one when accounts are unticked",
            "installment_balance = installment_debt_excluding_student(financialData) if level == 2 else None",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_balance, student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "payoff = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment) if level == 2 else None",
            "irrrlBalanceStillOwed = payoff['balance_still_owed'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlPaidOff": (
        (
            "# IRRRL only: the cash from two skipped payments + the escrow refund pays debts off; cards pro rata, loans only in full, the combination that removes the most payment wins (ties: less cash)",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_debt_excluding_student(financialData), student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "irrrlPaidOff = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment)['paid_off'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlStillOwed": (
        (
            "# IRRRL only: each debt's balance left = balance − cash applied, payment left = payment × balance left ÷ balance; kept when either is > 0.005",
            "accounts = irrrl_payoff_accounts(financialData, installment_balance=installment_debt_excluding_student(financialData), student_loans_included=consolidateStudentLoans) if level == 2 else None",
            "irrrlStillOwed = irrrl_skipped_payment_payoff(cashBenefitDeferredPayment5Escrows, accounts, total_non_mortgage_payment=planNonMortgagePayment)['still_owed'] if level == 2 else None",
        ),
        "services.py:6067",
    ),
    "irrrlNtb": (
        (
            "# IRRRL only. Today's P&I: rebuilt from {originalLoanAmount} when the payment on file supports it, else the payment less escrow",
            "rebuilt = level == 2 and (originalLoanAmount or 0) > 0 and (mortgageTermLength or 0) > 0 and loan_amount_supported_by_payment(originalLoanAmount, totalMortgagePayment, mortgageCurrentRate, mortgageTermLength)",
            "r = mortgageCurrentRate / 100 / 12 if rebuilt else None",
            "current_pi = (originalLoanAmount * r / (1 - (1 + r) ** -mortgageTermLength) if rebuilt else max(currentHousingPayment - estimatedMonthlyEscrow, 0)) if level == 2 else None",
            "# Assumes the current rate and the loan date are not imputed (those flags are not on the page; an imputed one adds an 'unchecked' line and skips seasoning)",
            "irrrlNtb = irrrl_net_tangible_benefit(current_rate_pct=mortgageCurrentRate, new_rate_pct=newRateGoodLoan * 100, current_pi=current_pi, new_pi=newPaymentGoodLoanNoEscrow, recoupable_costs=estimatedClosingCost, loan_date=originalLoanDate, current_pi_estimated=not rebuilt) if level == 2 else None",
        ),
        "services.py:6100",
    ),
    "irrrlNtbPasses": (
        (
            "# IRRRL only: True when the rate, recoupment and seasoning tests produce no failure",
            "irrrlNtbPasses = None if irrrlNtb is None else len(irrrlNtb['failures']) == 0",
        ),
        "services.py:6898",
    ),
    "escrowRefundMonths": (
        (
            "# The constant ESCROW_REFUND_MONTHS (Salvador, 2026-10-19: 4.5 everywhere)",
            "escrowRefundMonths = 4.5",
        ),
        "services.py:2376",
    ),
    "escrowRefundCheck": (
        ("escrowRefundCheck = (estimatedMonthlyEscrow or 0) * escrowRefundMonths",),
        "services.py:6904",
    ),
    "interestWithGoodLoanSavingsApplied": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month: interest on the balance owed, paid with the standard P&I + extra; -1 if not paid off within the term",
            "run = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, total_periods=newTermWithGoodloan, extra_payment=extra)",
            "interestWithGoodLoanSavingsApplied = run[0]",
        ),
        "services.py:6222",
    ),
    "termGoodLoanSavingsApplied": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month: interest on the balance owed, paid with the standard P&I + extra; -1 if not paid off within the term",
            "run = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, total_periods=newTermWithGoodloan, extra_payment=extra)",
            "termGoodLoanSavingsApplied = run[1]",
        ),
        "services.py:6222",
    ),
    "currentBlendedRate": (
        (
            "# All-debts run (financialData is that run's): interest over each debt's life, solved for one 360-month rate",
            "revolving_priced = max((revolvingDebtReported or 0) - (secondMortgageFromRevolving or 0), 0)",
            "split = split_revolving(revolving_priced, bankcardTradeBalance)",
            "heloc_part = max(split[1], helocMovedFromRevolving or 0) if helocSource == 'title' else split[1]",
            "card_part = max(revolving_priced - heloc_part, 0) if helocSource == 'title' else split[0]",
            "installment = installment_debt_excluding_student(financialData)",
            "total_interest = find_total_interest_paid(mortgageOverallBalance, mortgageCurrentRate, mortgageTermLength, autoLoanTotalBalance, (autoLoanMaxPayment2 or 0) + (autoLoanMaxPayment or 0), installment, max(installmentTotalMonthlyPayment or 0, installmentEstimatedMonthlyPayment or 0), find_credit_card_interest_30_years(card_part), heloc_interest=find_heloc_interest_over_30_years(heloc_part), second_mortgage_balance=secondMortgageBalance or 0, second_mortgage_rate=secondMortgageCurrentRate or 0, second_mortgage_term=secondMortgageTermLength or 360)",
            "heloc = (helocBalance or 0) if helocProvenance != 'unknown' else 0",
            "mortgages = (dscr_combined_mortgage_balance(enrich_financial_data_for_dscr(financialData)) if is_dscr_level(level) else (mortgageOverallBalance or 0) + (secondMortgageBalance or 0)) + heloc",
            "principal = nonMortgageBalance + mortgages",
            "# Home-equity loan: only the payoff, so the kept first mortgage comes out of both",
            "replaced_interest = total_interest - find_mortgage_interest_over_the_term(mortgageOverallBalance or 0, mortgageCurrentRate or 0, mortgageTermLength or 0) if isHomeEquityLoan else total_interest",
            "replaced_principal = max(principal - (mortgageOverallBalance or 0), 0) if isHomeEquityLoan else principal",
            "monthly_rate = calculate_effective_monthly_rate(total_interest=replaced_interest, principal=replaced_principal)",
            "rate = monthly_rate * 12",
            "currentBlendedRate = round(rate, 5) if 0 <= rate <= 1 else None",
        ),
        "services.py:6249",
    ),
    "effectiveRateWithGoodLoan": (
        (
            "monthly_rate = calculate_effective_monthly_rate(total_interest=interestWithGoodLoanSavingsApplied, principal=newLoanAmountGoodLoan)",
            "rate = round(monthly_rate * 12, 5)",
            "effectiveRateWithGoodLoan = effective_rate_label(rate)",
        ),
        "services.py:6293",
    ),
    "remainingTermCurrentMortgage": (
        (
            "elapsed = date_difference_in_months(originalLoanDate)",
            "# The engine raises when more than 360 months have passed",
            "remainingTermCurrentMortgage = None if elapsed is None else calculate_the_remaining_term(elapsed, mortgageTermLength)",
        ),
        "services.py:6295",
    ),
    "termReductionWithSavingsAppliedToRemainingTerm": (
        (
            "termReductionWithSavingsAppliedToRemainingTerm = (remainingTermCurrentMortgage - termGoodLoanSavingsApplied) / 12 if remainingTermCurrentMortgage is not None and termGoodLoanSavingsApplied is not None else 0",
        ),
        "services.py:6304",
    ),
    "termReductionWithSavingsAppliedTo30Years": (
        (
            "termReductionWithSavingsAppliedTo30Years = (360 - termGoodLoanSavingsApplied) / 12 if termGoodLoanSavingsApplied is not None else 0",
        ),
        "services.py:6307",
    ),
    "monthlyHomeEquityCurrently": (
        (
            "# The subject property's lien: the highest mortgage, else the portfolio total",
            "balance = mortgageHighestBalance if (mortgageHighestBalance or 0) > 0 else (mortgageOverallBalance or 0)",
            "monthlyHomeEquityCurrently = (-1 if balance <= 0 else balance / remainingTermCurrentMortgage) if remainingTermCurrentMortgage is not None and remainingTermCurrentMortgage > 0 else 0",
        ),
        "services.py:6311",
    ),
    "monthlyHomeEquityGoodloanWithSavings": (
        (
            "monthlyHomeEquityGoodloanWithSavings = -1 if newLoanAmountGoodLoan <= 0 or termGoodLoanSavingsApplied < 0 else newLoanAmountGoodLoan / termGoodLoanSavingsApplied",
        ),
        "services.py:6321",
    ),
    "monthlyHomeEquityGoodloanNoSavings": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "monthlyHomeEquityGoodloanNoSavings = -1 if newLoanAmountGoodLoan <= 0 or termGoodLoanSavingsApplied < 0 else newLoanAmountGoodLoan / termGoodLoanSavingsApplied - extra",
        ),
        "services.py:6327",
    ),
    "wealthCreatedMonthlyIRRRL": (
        (
            "wealthCreatedMonthlyIRRRL = monthlyHomeEquityGoodloanNoSavings + paymentReduction",
        ),
        "services.py:6480",
    ),
    "yearlyNetWorthContribution": (
        ("yearlyNetWorthContribution = monthlyHomeEquityGoodloanWithSavings * 12",),
        "services.py:6335",
    ),
    "termScenarioMaxTermReduction": (
        (
            "# The ticked run's outlay today; the home-equity loan replaces only the payoff's payment (no escrow)",
            "outlay = totalMonthlyPayment - untickedDebtPayment",
            "replaced_payment = max(outlay - keptMortgagePayment, 0) if isHomeEquityLoan else outlay",
            "# Shortest term (1..599 months) whose P&I + escrow leaves replaced_payment ahead; -1 if none",
            "termScenarioMaxTermReduction = calculate_loan_term_for_specific_savings(mortgage_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, yearly_property_taxes=propertyTaxes, current_total_payment=replaced_payment, desired_savings=0, yearly_insurance=homeownersInsuranceUsed, include_escrow=not isHomeEquityLoan)",
        ),
        "services.py:6339",
    ),
    "oneDollarSavesDays": (
        (
            "# -1 (shown as None) when the term is -1 or the saving is negative",
            "oneDollarSavesDays = None if termScenarioMaxTermReduction < 0 or totalMonthlySavingsWithTaxes < 0 else (newTermWithGoodloan - termScenarioMaxTermReduction) * 30 / totalMonthlySavingsWithTaxes",
        ),
        "services.py:3861",
    ),
    "eachDayReductionSavesInInterest": (
        (
            "interest_full_term = find_mortgage_interest_over_the_term(balance=newLoanAmountGoodLoan, annual_rate=newRateGoodLoan * 100, term_months=newTermWithGoodloan)",
            "years_cut = (newTermWithGoodloan - termScenarioMaxTermReduction) / 12",
            "# -1 (shown as None) on a negative input or a shortest term above the full term",
            "eachDayReductionSavesInInterest = None if termScenarioMaxTermReduction < 0 or interest_full_term < 0 or interestWithGoodLoanSavingsApplied < 0 or termScenarioMaxTermReduction > newTermWithGoodloan else (0 if years_cut == 0 else (interest_full_term - interestWithGoodLoanSavingsApplied) / (years_cut * 365))",
        ),
        "services.py:3884",
    ),
    "soOneDollarYouPutIntoLoanPayment": (
        (
            "soOneDollarYouPutIntoLoanPayment = None if oneDollarSavesDays is None or eachDayReductionSavesInInterest is None else oneDollarSavesDays * eachDayReductionSavesInInterest",
        ),
        "services.py:6382",
    ),
    "currentYearlyTaxBenefit": (
        (
            "currentYearlyTaxBenefit = mortgageOverallBalance * (mortgageCurrentRate / 100) + propertyTaxes",
        ),
        "services.py:6394",
    ),
    "potentialTaxBenefitsStartingFirstYear": (
        (
            "# Home-equity loan: the first mortgage and its deduction stay as they are",
            "potentialTaxBenefitsStartingFirstYear = currentYearlyTaxBenefit if isHomeEquityLoan else mortgageOverallBalance * newRateGoodLoan + propertyTaxes",
        ),
        "services.py:6387",
    ),
    "yearlyTaxBenefitDifference": (
        (
            "yearlyTaxBenefitDifference = max(float(potentialTaxBenefitsStartingFirstYear or 0) - float(currentYearlyTaxBenefit or 0), 0)",
        ),
        "services.py:6406",
    ),
    "ficoScoreSkyrocket": (
        (
            "# None when the FICO was assumed (blank on file)",
            "ficoScoreSkyrocket = None if 'fico' in quoteAssumedInputs else (720 if fico < 660 else (740 if fico < 700 else (760 if fico < 730 else fico + 10)))",
        ),
        "services.py:4394",
    ),
    "totalAvailableCashOut": (
        (
            "# The debt the loan clears (home-equity loan: the payoff, i.e. today's ticked total less the kept first mortgage) + the equity left on top",
            "debt_cleared = max(totalCurrentBalance - untickedDebtBalance - (mortgageOverallBalance or 0), 0) if isHomeEquityLoan else planNonMortgageBalance",
            "totalAvailableCashOut = -1 if debt_cleared < 0 else (debt_cleared if (homeMarketValue or 0) <= 0 else round(debt_cleared + additionalCashAvailable, 2))",
        ),
        "services.py:6578",
    ),
    "additionalCashAvailable": (
        (
            "cap = max_ltv_cap_for_level(level)",
            "additionalCashAvailable = 0 if (homeMarketValue or 0) <= 0 else round(max(0, cap * homeMarketValue - seniorLienBalance - newLoanAmountGoodLoan), 2)",
        ),
        "services.py:6552",
    ),
    "cashOutBasisValue": (
        (
            "cap = max_ltv_cap_for_level(level)",
            "cashOutBasisValue = round(cap * (homeMarketValue or 0), 2)",
        ),
        "services.py:6569",
    ),
    "cashOutBasisPercent": (
        (
            "cap = max_ltv_cap_for_level(level)",
            "cashOutBasisPercent = round(cap * 100)",
        ),
        "services.py:6576",
    ),
    "requestedCashOut": (
        (
            "# Input: the cash the rep typed in Add Cash (financial_status.requested_cash_out), floored at 0. It is added to the debt the loan is sized for.",
        ),
        "services.py:4642",
    ),
    "estimatedAPR": (
        (
            "n = int(newTermWithGoodloan or 360)",
            "# VA funding fee left out as if waived; FHA UFMIP and 4% closing costs are prepaid finance charges",
            "apr_loan = newLoanAmountGoodLoan - (vaFundingFee or 0)",
            "prepaid = (apr_loan - (fhaUfmip or 0)) * 0.04 + (fhaUfmip or 0)",
            "r = newRateGoodLoan / 12",
            "pi = apr_loan * r / (1 - (1 + r) ** -n) if r > 0 else apr_loan / n",
            "mip_months = 132 if fhaMipDuration == '11 years' else n",
            "# Rate solve (bisection): the payments, MIP for mip_months, are worth the amount financed. Home-equity loan: financed = loan − its 6% costs, payment = the P&I, no MIP",
            "estimatedAPR = annual_percentage_rate(newLoanAmountGoodLoan - (estimatedClosingCost or 0), newPaymentGoodLoanNoEscrow or 0, n) if isHomeEquityLoan else annual_percentage_rate(apr_loan - prepaid, pi, n, monthly_mip=fhaMonthlyMip or 0, mip_months=mip_months)",
        ),
        "services.py:7235",
    ),
    "yearToUseForInflation": (
        (
            "# Purchase year (purchaseDate is DD/MM/YYYY, so its last 4 characters), else the loan year; a YYYYMMDD date's year = 2000 + (months since 2000 − months since the date) // 12",
            "months_since_2000 = date_difference_in_months('20000101')",
            "purchase_months_ago = None if '/' in str(purchaseDate) else date_difference_in_months(purchaseDate)",
            "purchase_year = int(purchaseDate[-4] + purchaseDate[-3] + purchaseDate[-2] + purchaseDate[-1]) if '/' in str(purchaseDate) else (None if purchase_months_ago is None else 2000 + (months_since_2000 - purchase_months_ago) // 12)",
            "loan_months_ago = date_difference_in_months(originalLoanDate)",
            "loan_year = None if loan_months_ago is None else 2000 + (months_since_2000 - loan_months_ago) // 12",
            "yearToUseForInflation = purchase_year or loan_year",
        ),
        "services.py:6421",
    ),
    "inflationRateForHousing": (
        (
            "# CPI from the cpi_data table: the year of {yearToUseForInflation} against this year (nearest year on file when one is missing)",
            "this_year = 2000 + date_difference_in_months('20000101') // 12",
            "cpi_then = get_cpi_data_for_year(yearToUseForInflation)",
            "cpi_now = get_cpi_data_for_year(this_year)",
            "then = cpi_then['housing'] if cpi_then else None",
            "now = cpi_now['housing'] if cpi_now else None",
            "inflationRateForHousing = -1 if then is None or now is None or then == 0 else str(round((float(now) - float(then)) / float(then) * 100, 2)) + '%'",
        ),
        "services.py:4511",
    ),
    "inflationRateForAuto": (
        (
            "# CPI from the cpi_data table: the year of {yearToUseForInflation} against this year (nearest year on file when one is missing)",
            "this_year = 2000 + date_difference_in_months('20000101') // 12",
            "cpi_then = get_cpi_data_for_year(yearToUseForInflation)",
            "cpi_now = get_cpi_data_for_year(this_year)",
            "then = cpi_then['auto'] if cpi_then else None",
            "now = cpi_now['auto'] if cpi_now else None",
            "inflationRateForAuto = -1 if then is None or now is None or then == 0 else str(round((float(now) - float(then)) / float(then) * 100, 2)) + '%'",
        ),
        "services.py:4511",
    ),
    "inflationRateForFood": (
        (
            "# CPI from the cpi_data table: the year of {yearToUseForInflation} against this year (nearest year on file when one is missing)",
            "this_year = 2000 + date_difference_in_months('20000101') // 12",
            "cpi_then = get_cpi_data_for_year(yearToUseForInflation)",
            "cpi_now = get_cpi_data_for_year(this_year)",
            "then = cpi_then['food'] if cpi_then else None",
            "now = cpi_now['food'] if cpi_now else None",
            "inflationRateForFood = -1 if then is None or now is None or then == 0 else str(round((float(now) - float(then)) / float(then) * 100, 2)) + '%'",
        ),
        "services.py:4511",
    ),
    "inflationRateForEnergy": (
        (
            "# CPI from the cpi_data table: the year of {yearToUseForInflation} against this year (nearest year on file when one is missing)",
            "this_year = 2000 + date_difference_in_months('20000101') // 12",
            "cpi_then = get_cpi_data_for_year(yearToUseForInflation)",
            "cpi_now = get_cpi_data_for_year(this_year)",
            "then = cpi_then['energy'] if cpi_then else None",
            "now = cpi_now['energy'] if cpi_now else None",
            "inflationRateForEnergy = -1 if then is None or now is None or then == 0 else str(round((float(now) - float(then)) / float(then) * 100, 2)) + '%'",
        ),
        "services.py:4511",
    ),
    "futureBalanceWithGoodloanTerm": (
        (
            "# The current mortgage run on for the GoodLoan payoff term: balance × (1 + rate ÷ 12) − P&I each month, floored at 0",
            "pi = mortgageMonthlyPayment - estimatedMonthlyEscrow",
            "balance_left = projected_balance(principal=mortgageOverallBalance, annual_rate_pct=mortgageCurrentRate, monthly_pmt=pi, months=termGoodLoanSavingsApplied)",
            "# + the ticked run's revolving debt priced as cards (reported, less a title second mortgage); financialData is the all-debts run's, so it is read back from that run's quick-repay interest, revolving × 1.5 to the cent",
            "revolving_priced = totalCreditCardInterestWithQuickRepay / 1.5",
            "futureBalanceWithGoodloanTerm = balance_left + revolving_priced",
        ),
        "services.py:6588",
    ),
    "savingsInvestedSNP10y": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.099 / 12",
            "n = 10 * 12",
            "savingsInvestedSNP10y = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "savingsInvestedSNP15y": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.099 / 12",
            "n = 15 * 12",
            "savingsInvestedSNP15y = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "savingsInvestedSNP20y": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.099 / 12",
            "n = 20 * 12",
            "savingsInvestedSNP20y = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "savingsInvestedSNP30y": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.099 / 12",
            "n = 30 * 12",
            "savingsInvestedSNP30y = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "savingsInvestedHYSA5years": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.04 / 12",
            "n = 5 * 12",
            "savingsInvestedHYSA5years = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "savingsInvestedMidTerm10years": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.05 / 12",
            "n = 10 * 12",
            "savingsInvestedMidTerm10years = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "savingsInvestedLongTerm20years": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "r = 0.07 / 12",
            "n = 20 * 12",
            "savingsInvestedLongTerm20years = round(extra * ((1 + r) ** n - 1) / r, 2) if extra > 0 else 0",
        ),
        "services.py:3629",
    ),
    "firstThirdDurationMonths": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month (cap 1,200): interest = balance × rate ÷ 12, principal = min(P&I + extra − interest, balance); the month cumulative principal reaches 1/3 of the loan",
            "firstThirdDurationMonths = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['oneThird']['month']",
        ),
        "services.py:4275",
    ),
    "secondThirdDurationMonths": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month (cap 1,200): interest = balance × rate ÷ 12, principal = min(P&I + extra − interest, balance)",
            "one_third_month = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['oneThird']['month']",
            "two_thirds_month = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['twoThirds']['month']",
            "secondThirdDurationMonths = two_thirds_month - one_third_month if two_thirds_month and one_third_month else None",
        ),
        "services.py:4275",
    ),
    "finalThirdDurationMonths": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month (cap 1,200): interest = balance × rate ÷ 12, principal = min(P&I + extra − interest, balance)",
            "two_thirds_month = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['twoThirds']['month']",
            "payoff_month = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['paidOff']['month']",
            "finalThirdDurationMonths = payoff_month - two_thirds_month if payoff_month and two_thirds_month else None",
        ),
        "services.py:4275",
    ),
    "firstThirdDurationPretty": (
        (
            "firstThirdDurationPretty = None if firstThirdDurationMonths is None else str(int(firstThirdDurationMonths) // 12) + ' years ' + str(int(firstThirdDurationMonths) % 12) + ' months'",
        ),
        "services.py:4269",
    ),
    "secondThirdDurationPretty": (
        (
            "secondThirdDurationPretty = None if secondThirdDurationMonths is None else str(int(secondThirdDurationMonths) // 12) + ' years ' + str(int(secondThirdDurationMonths) % 12) + ' months'",
        ),
        "services.py:4269",
    ),
    "finalThirdDurationPretty": (
        (
            "finalThirdDurationPretty = None if finalThirdDurationMonths is None else str(int(finalThirdDurationMonths) // 12) + ' years ' + str(int(finalThirdDurationMonths) % 12) + ' months'",
        ),
        "services.py:4269",
    ),
    "overallTermPretty": (
        (
            "payoff_month = None if firstThirdDurationMonths is None or secondThirdDurationMonths is None or finalThirdDurationMonths is None else firstThirdDurationMonths + secondThirdDurationMonths + finalThirdDurationMonths",
            "overallTermPretty = None if payoff_month is None else str(int(payoff_month) // 12) + ' years ' + str(int(payoff_month) % 12) + ' months'",
        ),
        "services.py:4269",
    ),
    "balanceAfterFirstThird": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month (cap 1,200): interest = balance × rate ÷ 12, principal = min(P&I + extra − interest, balance); the balance left, to the cent, in the month 1/3 of the loan is paid",
            "balanceAfterFirstThird = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['oneThird']['remainingBalance']",
        ),
        "services.py:4275",
    ),
    "balanceAfterSecondThird": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "# Month by month (cap 1,200): interest = balance × rate ÷ 12, principal = min(P&I + extra − interest, balance); the balance left, to the cent, in the month 2/3 of the loan is paid",
            "balanceAfterSecondThird = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['milestones']['twoThirds']['remainingBalance']",
        ),
        "services.py:4275",
    ),
    "balanceAfterFinalThird": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "paid_off_month = amortization_milestones_by_principal(principal=newLoanAmountGoodLoan, annual_rate_decimal=newRateGoodLoan, monthly_payment=newPaymentGoodLoanNoEscrow, extra_payment=extra)['termUsed'] if quoteAvailable else None",
            "# 0 once the loan is paid off within 1,200 months; None if it never is",
            "balanceAfterFinalThird = 0.0 if quoteAvailable and paid_off_month is not None else None",
        ),
        "services.py:4390",
    ),
    "interestDailyCreditCards": (
        (
            "# priced on the ticked cards: with accounts unticked, backed out of the ticked run's quick-repay figure (ticked reported revolving × 1.5)",
            "cards = revolvingDebt if untickedDebtBalance == 0 else max(totalCreditCardInterestWithQuickRepay / 1.5 - helocMovedFromRevolving, 0)",
            "monthly = max(cards, 0) * (20 / 100) / 12",
            "daily = monthly / 30",
            "interestDailyCreditCards = round(daily, 2)",
        ),
        "services.py:3987",
    ),
    "interestMonthlyCreditCards": (
        (
            "# priced on the ticked cards: with accounts unticked, backed out of the ticked run's quick-repay figure (ticked reported revolving × 1.5)",
            "cards = revolvingDebt if untickedDebtBalance == 0 else max(totalCreditCardInterestWithQuickRepay / 1.5 - helocMovedFromRevolving, 0)",
            "monthly = max(cards, 0) * (20 / 100) / 12",
            "interestMonthlyCreditCards = round(monthly, 2)",
        ),
        "services.py:3986",
    ),
    "interestYearlyCreditCards": (
        (
            "# priced on the ticked cards: with accounts unticked, backed out of the ticked run's quick-repay figure (ticked reported revolving × 1.5)",
            "cards = revolvingDebt if untickedDebtBalance == 0 else max(totalCreditCardInterestWithQuickRepay / 1.5 - helocMovedFromRevolving, 0)",
            "monthly = max(cards, 0) * (20 / 100) / 12",
            "yearly = monthly * 12",
            "interestYearlyCreditCards = round(yearly, 2)",
        ),
        "services.py:3988",
    ),
    "interestDailyCarLoan": (
        (
            "# all-debts auto balance: the engine prices the ticked auto accounts, which differ only if an auto account is unticked",
            "car = max(autoLoanTotalBalance or 0, 0)",
            "monthly = car * (7 / 100) / 12",
            "daily = monthly / 30",
            "interestDailyCarLoan = round(daily, 2)",
        ),
        "services.py:3987",
    ),
    "interestMonthlyCarLoan": (
        (
            "# all-debts auto balance: the engine prices the ticked auto accounts, which differ only if an auto account is unticked",
            "car = max(autoLoanTotalBalance or 0, 0)",
            "monthly = car * (7 / 100) / 12",
            "interestMonthlyCarLoan = round(monthly, 2)",
        ),
        "services.py:3986",
    ),
    "interestYearlyCarLoan": (
        (
            "# all-debts auto balance: the engine prices the ticked auto accounts, which differ only if an auto account is unticked",
            "car = max(autoLoanTotalBalance or 0, 0)",
            "monthly = car * (7 / 100) / 12",
            "yearly = monthly * 12",
            "interestYearlyCarLoan = round(yearly, 2)",
        ),
        "services.py:3988",
    ),
    "interestDailyInstallment": (
        (
            "# all-debts installment balance: the engine prices the ticked accounts, which differ only if an installment account is unticked",
            "installment = installmentDebtWoStudentDebt if (installmentDebtWoStudentDebt or 0) > 0 else max((installmentDebt or 0) - (studentLoanBalance or 0), 0)",
            "monthly = installment * (10 / 100) / 12",
            "daily = monthly / 30",
            "interestDailyInstallment = round(daily, 2)",
        ),
        "services.py:3987",
    ),
    "interestMonthlyInstallment": (
        (
            "# all-debts installment balance: the engine prices the ticked accounts, which differ only if an installment account is unticked",
            "installment = installmentDebtWoStudentDebt if (installmentDebtWoStudentDebt or 0) > 0 else max((installmentDebt or 0) - (studentLoanBalance or 0), 0)",
            "monthly = installment * (10 / 100) / 12",
            "interestMonthlyInstallment = round(monthly, 2)",
        ),
        "services.py:3986",
    ),
    "interestYearlyInstallment": (
        (
            "# all-debts installment balance: the engine prices the ticked accounts, which differ only if an installment account is unticked",
            "installment = installmentDebtWoStudentDebt if (installmentDebtWoStudentDebt or 0) > 0 else max((installmentDebt or 0) - (studentLoanBalance or 0), 0)",
            "monthly = installment * (10 / 100) / 12",
            "yearly = monthly * 12",
            "interestYearlyInstallment = round(yearly, 2)",
        ),
        "services.py:3988",
    ),
    "interestMonthlyTotalCurrently": (
        (
            "# all-debts first-mortgage balance: the engine uses the ticked one, which differs only if a mortgage account is unticked",
            "mortgage = round(max(mortgageOverallBalance or 0, 0) * (max(mortgageCurrentRate or 0, 0) / 100) / 12, 2)",
            "interestMonthlyTotalCurrently = round(mortgage + interestMonthlyCreditCards + interestMonthlyCarLoan + interestMonthlyInstallment, 2)",
        ),
        "services.py:6736",
    ),
    "downPayment": (
        ("downPayment = max((purchasePrice or 0) - (originalLoanAmount or 0), 0)",),
        "services.py:6629",
    ),
    "equityThroughPayments": (
        (
            "# ticked run: differs from the all-debts mortgage balance only if a mortgage account is unticked",
            "balance = mortgageHighestBalance if (mortgageHighestBalance or 0) > 0 else (mortgageOverallBalance or 0)",
            "equity = max((homeMarketValue or 0) - balance, 0)",
            "basis = purchasePrice if (purchasePrice or 0) > 0 else (originalLoanAmount or 0)",
            "equityThroughPayments = min(max(basis - balance, 0), equity)",
        ),
        "services.py:6643",
    ),
    "equityThroughOwnership": (
        (
            "# ticked run: differs from the all-debts mortgage balance only if a mortgage account is unticked",
            "balance = mortgageHighestBalance if (mortgageHighestBalance or 0) > 0 else (mortgageOverallBalance or 0)",
            "equity = max((homeMarketValue or 0) - balance, 0)",
            "basis = purchasePrice if (purchasePrice or 0) > 0 else (originalLoanAmount or 0)",
            "payments = min(max(basis - balance, 0), equity)",
            "equityThroughOwnership = equity - payments if homeMarketValue is not None else None",
        ),
        "services.py:6651",
    ),
    "totalAvailableEquity": (
        (
            "balance = mortgageHighestBalance if (mortgageHighestBalance or 0) > 0 else (mortgageOverallBalance or 0)",
            "totalAvailableEquity = max(homeMarketValue - balance, 0) if homeMarketValue is not None else None",
        ),
        "services.py:6630",
    ),
    "possibleDisability": (
        (
            '# a rep\'s confirmed disability_verified (not on the page) overrides this with "Yes" / "No"',
            "price = purchasePrice or 0",
            "loan = originalLoanAmount or 0",
            "ratio = abs(price - loan) / max(price, loan) if max(price, loan) > 0 else None",
            "possibleDisability = 'Possible' if ratio is not None and ratio <= 0.02 else 'Not Identified'",
        ),
        "views.py:2383",
    ),
    "vaFundingFeeExemptSuggested": (
        (
            "price = purchasePrice or 0",
            "loan = originalLoanAmount or 0",
            "vaFundingFeeExemptSuggested = price > 0 and loan > 0 and abs(price - loan) < 0.01",
        ),
        "services.py:1958",
    ),
    "flagScenario2": (
        (
            "ticked_payment = totalMonthlyPayment - untickedDebtPayment",
            "current_payment = max(ticked_payment - keptMortgagePayment, 0) if isHomeEquityLoan else ticked_payment",
            "max_ltv = max_ltv_cap_for_level(level)",
            "scenario = calculate_cash_and_term_for_specific_savings(mortgage_rate=newRateGoodLoan, current_loan_amount=newLoanAmountGoodLoan, yearly_property_taxes=propertyTaxes, current_total_payment=current_payment, current_savings=paymentReduction, home_value=homeMarketValue or 0, max_ltv=max_ltv, term_months=int(newTermWithGoodloan), yearly_insurance=homeownersInsuranceUsed, senior_lien_balance=seniorLienBalance, include_escrow=not isHomeEquityLoan)",
            "flag = scenario[2] and quoteAvailable",
            "flagScenario2 = flag",
        ),
        "services.py:6658",
    ),
    "extraCashWithScenario2": (
        (
            "ticked_payment = totalMonthlyPayment - untickedDebtPayment",
            "current_payment = max(ticked_payment - keptMortgagePayment, 0) if isHomeEquityLoan else ticked_payment",
            "max_ltv = max_ltv_cap_for_level(level)",
            "scenario = calculate_cash_and_term_for_specific_savings(mortgage_rate=newRateGoodLoan, current_loan_amount=newLoanAmountGoodLoan, yearly_property_taxes=propertyTaxes, current_total_payment=current_payment, current_savings=paymentReduction, home_value=homeMarketValue or 0, max_ltv=max_ltv, term_months=int(newTermWithGoodloan), yearly_insurance=homeownersInsuranceUsed, senior_lien_balance=seniorLienBalance, include_escrow=not isHomeEquityLoan)",
            "flag = scenario[2] and quoteAvailable",
            "extraCashWithScenario2 = scenario[0] if flag else None",
        ),
        "services.py:6658",
    ),
    "termWithScenario2": (
        (
            "ticked_payment = totalMonthlyPayment - untickedDebtPayment",
            "current_payment = max(ticked_payment - keptMortgagePayment, 0) if isHomeEquityLoan else ticked_payment",
            "max_ltv = max_ltv_cap_for_level(level)",
            "scenario = calculate_cash_and_term_for_specific_savings(mortgage_rate=newRateGoodLoan, current_loan_amount=newLoanAmountGoodLoan, yearly_property_taxes=propertyTaxes, current_total_payment=current_payment, current_savings=paymentReduction, home_value=homeMarketValue or 0, max_ltv=max_ltv, term_months=int(newTermWithGoodloan), yearly_insurance=homeownersInsuranceUsed, senior_lien_balance=seniorLienBalance, include_escrow=not isHomeEquityLoan)",
            "flag = scenario[2] and quoteAvailable",
            "termWithScenario2 = scenario[1] if flag else None",
        ),
        "services.py:6658",
    ),
    "savingsWithScenario2": (
        (
            "ticked_payment = totalMonthlyPayment - untickedDebtPayment",
            "current_payment = max(ticked_payment - keptMortgagePayment, 0) if isHomeEquityLoan else ticked_payment",
            "max_ltv = max_ltv_cap_for_level(level)",
            "scenario = calculate_cash_and_term_for_specific_savings(mortgage_rate=newRateGoodLoan, current_loan_amount=newLoanAmountGoodLoan, yearly_property_taxes=propertyTaxes, current_total_payment=current_payment, current_savings=paymentReduction, home_value=homeMarketValue or 0, max_ltv=max_ltv, term_months=int(newTermWithGoodloan), yearly_insurance=homeownersInsuranceUsed, senior_lien_balance=seniorLienBalance, include_escrow=not isHomeEquityLoan)",
            "flag = scenario[2] and quoteAvailable",
            "savingsWithScenario2 = scenario[3] if flag else None",
        ),
        "services.py:6658",
    ),
    "termWithSavingsPlus500": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "payoff = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, total_periods=int(newTermWithGoodloan), extra_payment=extra + 500) if quoteAvailable else None",
            "termWithSavingsPlus500 = payoff[1] if quoteAvailable else None",
        ),
        "services.py:6682",
    ),
    "interestSavedWithExtraPayment": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "with_extra = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, total_periods=int(newTermWithGoodloan), extra_payment=extra + 300) if quoteAvailable else None",
            "# None when either payoff run returned -1",
            "interestSavedWithExtraPayment = round(interestWithGoodLoanSavingsApplied - with_extra[0], 2) if quoteAvailable and -1 not in [with_extra[0], interestWithGoodLoanSavingsApplied] else None",
        ),
        "services.py:6707",
    ),
    "termWithSavingsPlus1000": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "payoff = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, total_periods=int(newTermWithGoodloan), extra_payment=extra + 1000) if quoteAvailable else None",
            "termWithSavingsPlus1000 = payoff[1] if quoteAvailable else None",
        ),
        "services.py:6716",
    ),
    "termWithSavingsPlus1500": (
        (
            "extra = max(totalMonthlySavingsWithTaxes, 0) if paymentReduction > 0 else 0",
            "payoff = calculate_total_interest_and_months_with_extra_payments(annual_interest_rate=newRateGoodLoan, loan_amount=newLoanAmountGoodLoan, total_periods=int(newTermWithGoodloan), extra_payment=extra + 1500) if quoteAvailable else None",
            "termWithSavingsPlus1500 = payoff[1] if quoteAvailable else None",
        ),
        "services.py:6727",
    ),
    "openAccountsCount": (
        (
            "# the latest FinancialMetrics row's count; an older non-null count behind a null latest one is not looked for here",
            "openAccountsCount = openAccountsCounts[-1] if len(openAccountsCounts) > 0 else None",
        ),
        "services.py:4714",
    ),
    "openAccountsCounts": (
        (
            "# Input: financial_metrics.open_accounts_count of every row for this client (filtered by user_id), ordered by metrics_id, nulls kept (services.py:4690)",
        ),
        "services.py:4708",
    ),
    "totalMonthlyPaymentsEliminated": (
        (
            "accounts = int(float(openAccountsCount)) if openAccountsCount is not None else None",
            "months = max(int(float(termGoodLoanSavingsApplied or 0)), 0)",
            "totalMonthlyPaymentsEliminated = (accounts * months if accounts is not None and accounts >= 3 else 'all') if quoteAvailable else None",
        ),
        "services.py:6769",
    ),
    "creditCardUtilization": (
        (
            "# Input: financial_metrics.credit_card_utilization from this client's newest row (highest metrics_id) where it is not null; None if no row has one",
        ),
        "services.py:4719",
    ),
    "debtToIncome": (
        (
            "# Input: financial_metrics.debt_to_income (the bureau's DTI, a percent) from this client's newest row (highest metrics_id) where it is not null; None if no row has one",
        ),
        "services.py:4724",
    ),
    "publicRecordsAndCollections": (
        (
            "# Input: financial_metrics.public_records_collections (bureau HDEROG08) from this client's newest row (highest metrics_id) where it is not null; None if no row has one",
        ),
        "services.py:4729",
    ),
    "refinanceCount": (
        (
            "# Input: financial_metrics.refinance_count from this client's newest row (highest metrics_id) where it is not null; None if no row has one",
        ),
        "services.py:4734",
    ),
    "goodloanDebtToIncome": (
        (
            "monthly_income = estimatedAnnualSalary / 12 if estimatedAnnualSalary else None",
            "goodloanDebtToIncome = newTotalMonthlyPayment / monthly_income * 100 if monthly_income and newTotalMonthlyPayment is not None else None",
        ),
        "views.py:3724",
    ),
    "estimatedAnnualSalary": (
        (
            "# income backed out of the bureau DTI over today's all-debts payment",
            "estimatedAnnualSalary = totalMonthlyPayment * 100 / debtToIncome * 12 if debtToIncome and totalMonthlyPayment else None",
        ),
        "views.py:3707",
    ),
    "isDscrClient": (
        ("isDscrClient = level is not None and int(level) == 5",),
        "services.py:7008",
    ),
    "isHomeEquityLoan": (
        ("isHomeEquityLoan = level is not None and int(level) == 4",),
        "services.py:5096",
    ),
    "keptMortgagePayment": (
        (
            "# ticked run: differs from the all-debts payment only if a mortgage account is unticked",
            "keptMortgagePayment = float(mortgageMonthlyPayment or 0) if isHomeEquityLoan else 0.0",
        ),
        "services.py:5434",
    ),
    "seniorLienBalance": (
        (
            "# ticked run: differs from the all-debts balance only if a mortgage account is unticked",
            "balance = mortgageHighestBalance if (mortgageHighestBalance or 0) > 0 else (mortgageOverallBalance or 0)",
            "seniorLienBalance = balance if isHomeEquityLoan else 0.0",
        ),
        "services.py:5437",
    ),
    # Figures the client page prints from figures.py, views.py or the record
    "effectiveRateWithGoodLoanRaw": (
        (
            "monthly_rate = calculate_effective_monthly_rate(total_interest=interestWithGoodLoanSavingsApplied, principal=newLoanAmountGoodLoan) if quoteAvailable else None",
            "rate = monthly_rate * 12 if monthly_rate is not None else None",
            "effectiveRateWithGoodLoanRaw = round(rate, 5) if rate is not None and 0 <= rate <= 1 else None",
        ),
        "services.py:6278",
    ),
    "effectiveRateReduction": (
        (
            "effectiveRateReduction = currentBlendedRate - effectiveRateWithGoodLoanRaw if currentBlendedRate is not None and effectiveRateWithGoodLoanRaw is not None else None",
        ),
        "figures.py:372",
    ),
    "homeownersInsuranceUsed": (
        (
            "# a premium on file wins; else NAIC premium × state factor for the state and coverage; else $125 a month",
            "homeownersInsuranceUsed = homeownersInsuranceAnnual if (homeownersInsuranceAnnual or 0) > 0 else (round(homeownersInsuranceModel['naicPremium'] * homeownersInsuranceModel['factor'], 2) if homeownersInsuranceModel is not None else 125 * 12)",
        ),
        "services.py:4895",
    ),
    "propertyTaxes": (
        (
            "# a confirmed homestead exemption zeroes the tax",
            "propertyTaxes = 0 if propertyTaxExempt else propertyTaxesBilled",
        ),
        "services.py:4877",
    ),
    "propertyTaxesBilled": (
        (
            "# Input: financial_status.property_taxes for the client's newest financial_status row, as stored (before a homestead exemption zeroes propertyTaxes)",
        ),
        "services.py:4875",
    ),
    "revolvingDebt": (
        (
            "# reported revolving less a HELOC and a title second mortgage the bureau carried in it",
            "revolvingDebt = max(revolvingDebtReported - helocMovedFromRevolving - secondMortgageFromRevolving, 0)",
        ),
        "services.py:4959",
    ),
    "revolvingDebtMonthlyPayment": (
        (
            "# the payments moved out with helocMovedFromRevolving / secondMortgageFromRevolving are not on the page, so this only computes when nothing moved",
            "moved = helocMovedFromRevolving + secondMortgageFromRevolving",
            "revolvingDebtMonthlyPayment = revolvingDebtMonthlyPaymentReported - (0 if moved == 0 else None)",
        ),
        "services.py:4960",
    ),
    "autoLoanTotalBalance": (
        (
            "# Input: financial_status.auto_loan_total_balance (the ticked auto soft-pull rows as the soft-pull save totals them) + the balances of unticked auto_loan soft_pull_entry rows (views.unchecked_totals_from_entries)",
        ),
        "services.py:4839",
    ),
    "autoLoanTotalMonthlyPayment": (
        (
            "autoLoanTotalMonthlyPayment = (autoLoanMaxPayment or 0) + (autoLoanMaxPayment2 or 0)",
        ),
        "figures.py:405",
    ),
    "installmentEstimatedMonthlyPayment": (
        (
            "# Input: financial_status.installment_estimated_monthly_payment; set to 0 when installmentDebt ≤ 0 (payment gate), less the installment payment a title second mortgage replaces (floored at 0)",
        ),
        "services.py:4838",
    ),
    "studentLoanBalance": (
        (
            "# Input: financial_status.student_loan_balance as stored (the soft-pull save already writes unticked student loans onto it); NULL or 0 → 0",
        ),
        "services.py:4842",
    ),
    "studentLoanPayment": (
        (
            "# Input: financial_status.student_loan_payment as stored (the soft-pull save already writes unticked student loans onto it); NULL or 0 → 0",
        ),
        "services.py:4843",
    ),
    "amortizationTotalMonths": (
        (
            "amortizationTotalMonths = firstThirdDurationMonths + secondThirdDurationMonths + finalThirdDurationMonths",
        ),
        "figures.py:650",
    ),
    "newTotalMonthlyPayment": (
        (
            "newTotalMonthlyPayment = newTotalPaymentGoodLoan + untickedDebtPayment if newTotalPaymentGoodLoan is not None else None",
        ),
        "views.py:3717",
    ),
    "primaryMortgageBalance": (
        (
            "# DSCR clients only",
            "primaryMortgageBalance = float(mortgageOverallBalance or 0)",
        ),
        "client_types.py:376",
    ),
    "primaryMortgagePayment": (
        ("primaryMortgagePayment = dscr_primary_mortgage_payment(financialData)",),
        "client_types.py:334",
    ),
    "mortgageHighestBalance": (
        (
            "# Input: financialData.mortgageHighestBalance = financial_status.mortgage_highest_balance as stored (data[26], services.py:4820): the largest mortgage tradeline; when accounts are unticked, the all-debts run's figure",
        ),
        "services.py:4820",
    ),
    "helocSecondMortgageBalance": (
        (
            "second = float(secondMortgageBalance or 0)",
            "helocSecondMortgageBalance = (second or None) if helocBalance is None else helocBalance + second",
        ),
        "services.py:5052",
    ),
    "helocSecondMortgageMonthlyPayment": (
        (
            "second = float(secondMortgageMonthlyPayment or 0)",
            "helocSecondMortgageMonthlyPayment = (second or None) if helocBalance is None else (None if helocMonthlyPayment is None else helocMonthlyPayment + second)",
        ),
        "services.py:5055",
    ),
    "rate_difference": (
        (
            "# each rate as printed: a percent to 3 decimals, half up",
            "blended = rate(currentBlendedRate)",
            "effective = rate(effectiveRateWithGoodLoanRaw)",
            "rate_difference = None if None in [blended, effective] else blended - effective",
        ),
        "figures.py:624",
    ),
    "yearsSaved": (
        (
            "# each term as printed: whole years, half up",
            "current_years = years(remainingTermCurrentMortgage)",
            "goodloan_years = years(termGoodLoanSavingsApplied)",
            "yearsSaved = None if None in [current_years, goodloan_years] else current_years - goodloan_years",
        ),
        "figures.py:606",
    ),
    # Added after the engine: figures.engine_figures, the views merges, quote availability
    "acceleratedMonthlyPayment": (
        (
            "acceleratedMonthlyPayment = None if None in [newPaymentGoodLoanNoEscrow, totalMonthlySavingsWithTaxes] else newPaymentGoodLoanNoEscrow + totalMonthlySavingsWithTaxes",
        ),
        "figures.py:389",
    ),
    "autoLoanPaymentShare": (
        (
            "autoLoanTotalMonthlyPayment = (autoLoanMaxPayment or 0) + (autoLoanMaxPayment2 or 0)",
            "autoLoanPaymentShare = autoLoanTotalMonthlyPayment / totalMonthlyPayment * 100 if totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "baseRateMissingReason": (
        (
            "# FHA files price off the FHA (level 3) row; a rep's per-client rate wins over either",
            "product_level = 3 if isFhaClient else level",
            "base_rate = get_client_base_rate(userId, product_level)",
            "baseRateMissingReason = None if base_rate is not None else base_rate_missing_reason(product_level)",
        ),
        "services.py:5108",
    ),
    "bookExcludedDebtBalance": (
        (
            "ticked_balance = planNonMortgageBalance + totalMortgageBalance",
            "bookExcludedDebtBalance = max(totalCurrentBalance - ticked_balance, 0)",
        ),
        "views.py:3646",
    ),
    "bookExcludedDebtPayment": (
        (
            "# the ticked run's total: its non-mortgage payments + its mortgage side (IRRRL: today's housing payment), floored at the file's monthly payment when the HELOC is of unknown provenance",
            "base = planNonMortgagePayment + (currentHousingPayment if level == 2 else totalMortgagePayment)",
            "floor = float(monthlyPayment or 0) if helocProvenance == 'unknown' and level != 2 else 0",
            "ticked_total = max(base, floor) + (0 if level == 2 else insuranceAddedToCurrentPayment)",
            "bookExcludedDebtPayment = max(totalMonthlyPayment - ticked_total, 0)",
        ),
        "views.py:3645",
    ),
    "currentYearlyMortgageInterest": (
        (
            "currentYearlyMortgageInterest = None if None in [mortgageOverallBalance, mortgageCurrentRate] else mortgageOverallBalance * mortgageCurrentRate / 100",
        ),
        "figures.py:380",
    ),
    "deferredPaymentPerMonth": (
        (
            "deferredPaymentPerMonth = None if twoDeferredPayments is None else twoDeferredPayments * 0.5",
        ),
        "figures.py:403",
    ),
    "disabilityProvenance": (
        (
            "# a verified answer (financial_status.disability_verified, not on this page) replaces possibleDisability with 'Yes' / 'No'",
            "disabilityProvenance = 'verified' if possibleDisability in ['Yes', 'No'] else 'calculated'",
        ),
        "views.py:2388",
    ),
    "equityBuiltWithGoodLoan": (
        (
            "equityBuiltWithGoodLoan = None if None in [monthlyHomeEquityGoodloanNoSavings, totalMonthlySavingsWithTaxes] else monthlyHomeEquityGoodloanNoSavings + totalMonthlySavingsWithTaxes",
        ),
        "figures.py:343",
    ),
    "homeEquityCurrentlyPaymentShare": (
        (
            "homeEquityCurrentlyPaymentShare = monthlyHomeEquityCurrently / totalMonthlyPayment * 100 if monthlyHomeEquityCurrently is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "homeEquityGoodloanPaymentShare": (
        (
            "homeEquityGoodloanPaymentShare = monthlyHomeEquityGoodloanWithSavings / totalMonthlyPayment * 100 if monthlyHomeEquityGoodloanWithSavings is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "homeValueIncrease": (
        (
            "homeValueIncrease = (None if homeMarketValue is None else homeMarketValue - purchasePrice) if purchasePrice and purchasePrice > 0 else None",
        ),
        "figures.py:394",
    ),
    "installmentMonthlyPayment": (
        (
            "installmentMonthlyPayment = max(installmentTotalMonthlyPayment, installmentEstimatedMonthlyPayment) if installmentTotalMonthlyPayment is not None and installmentEstimatedMonthlyPayment is not None else (installmentEstimatedMonthlyPayment if installmentTotalMonthlyPayment is None else installmentTotalMonthlyPayment)",
        ),
        "figures.py:404",
    ),
    "installmentPaymentShare": (
        (
            "installmentPaymentShare = installmentMonthlyPayment / totalMonthlyPayment * 100 if installmentMonthlyPayment is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "interestSavingsWithGoodLoan": (
        (
            "interestSavingsWithGoodLoan = None if None in [totalInterestToBePaid, interestWithGoodLoanSavingsApplied] else totalInterestToBePaid - interestWithGoodLoanSavingsApplied",
        ),
        "figures.py:332",
    ),
    "irrrlCashAtClosingNetOfCosts": (
        (
            "irrrlCashAtClosingNetOfCosts = None if None in [cashBenefitDeferredPayment5Escrows, estimatedClosingCost] else cashBenefitDeferredPayment5Escrows - estimatedClosingCost",
        ),
        "figures.py:346",
    ),
    "irrrlFirstYearImpact": (
        (
            "net_at_closing = None if None in [cashBenefitDeferredPayment5Escrows, estimatedClosingCost] else cashBenefitDeferredPayment5Escrows - estimatedClosingCost",
            "irrrlFirstYearImpact = None if None in [paymentReduction, net_at_closing] else paymentReduction * 12 + net_at_closing",
        ),
        "figures.py:400",
    ),
    "lifetimeInterestSaved": (
        (
            "lifetimeInterestSaved = None if None in [totalInterestToBePaid, interestWithGoodLoanSavingsApplied] else totalInterestToBePaid - interestWithGoodLoanSavingsApplied",
        ),
        "figures.py:332",
    ),
    "monthlyHomeEquityIncrease": (
        (
            "monthlyHomeEquityIncrease = None if None in [monthlyHomeEquityGoodloanWithSavings, monthlyHomeEquityCurrently] else monthlyHomeEquityGoodloanWithSavings - monthlyHomeEquityCurrently",
        ),
        "figures.py:342",
    ),
    "monthlyPaymentNotToEquityCurrently": (
        (
            "monthlyPaymentNotToEquityCurrently = None if None in [totalMonthlyPayment, monthlyHomeEquityCurrently] else totalMonthlyPayment - monthlyHomeEquityCurrently",
        ),
        "figures.py:392",
    ),
    "monthlyPaymentNotToEquityGoodloan": (
        (
            "monthlyPaymentNotToEquityGoodloan = None if None in [totalMonthlyPayment, monthlyHomeEquityGoodloanWithSavings] else totalMonthlyPayment - monthlyHomeEquityGoodloanWithSavings",
        ),
        "figures.py:393",
    ),
    "mortgageInterestSavedWithGoodLoan": (
        (
            "mortgageInterestSavedWithGoodLoan = None if None in [totalInterestToBePaidOnHighestMortgage, interestWithGoodLoanSavingsApplied] else totalInterestToBePaidOnHighestMortgage - interestWithGoodLoanSavingsApplied",
        ),
        "figures.py:366",
    ),
    "mortgagePaymentShare": (
        (
            "mortgagePaymentShare = mortgageMonthlyPayment / totalMonthlyPayment * 100 if mortgageMonthlyPayment is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "nonMortgagePaymentShare": (
        (
            "nonMortgagePaymentShare = totalNonMortgagePayment / totalMonthlyPayment * 100 if totalNonMortgagePayment is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "planNonMortgageBalance": (
        (
            "# the ticked run's non-mortgage balance: today's (all debts) less the accounts left unticked. Exact unless an unticked account is a mortgage.",
            "planNonMortgageBalance = nonMortgageBalance - (untickedDebtBalance or 0)",
        ),
        "views.py:3671",
    ),
    "planNonMortgagePayment": (
        (
            "# the ticked run's totalMonthlyPayment, back from its paymentReduction (= that total − totalLiabilityPayment), less its mortgage side",
            "ticked_total = paymentReduction + totalLiabilityPayment",
            "mortgage_side = currentHousingPayment if level == 2 else totalMortgagePayment + insuranceAddedToCurrentPayment",
            "planNonMortgagePayment = ticked_total - mortgage_side",
        ),
        "views.py:3668",
    ),
    "possibleDisabilityCalculated": (
        (
            "price = float(purchasePrice or 0)",
            "original = float(originalLoanAmount or 0)",
            "largest = max(price, original)",
            "possibleDisabilityCalculated = 'Not Identified' if largest <= 0 else ('Possible' if abs(price - original) / largest <= 0.02 else 'Not Identified')",
        ),
        "services.py:4495",
    ),
    "primaryMortgagePaymentShare": (
        (
            "# set for DSCR clients only (client_types.enrich_financial_data_for_dscr)",
            "part = dscr_primary_mortgage_payment(financialData) if isDscrClient else None",
            "primaryMortgagePaymentShare = part / totalMonthlyPayment * 100 if part is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "quoteAssumedInputs": (
        (
            "# a term of 0/NULL is also priced on 360 months ({'mortgageTermLength': 360} / {'newTermWithGoodloan': 360}); the page only shows the term after that stand-in, so it is not tested here",
            "fico_assumed = not (is_known_positive(fico) and 300 <= float(fico) <= 850)",
            "quoteAssumedInputs = {'fico': 620} if fico_assumed else {}",
        ),
        "services.py:4667",
    ),
    "quoteAvailable": (
        ("quoteAvailable = len(quoteUnavailableInputs) == 0",),
        "services.py:7127",
    ),
    "quoteUnavailableInputs": (
        (
            "# FICO is priced at 620 when unusable, so it is never missing; a rep's quoted rate (not on this page) would waive 'baseRate'",
            "fico_priced = fico if is_known_positive(fico) and 300 <= float(fico) <= 850 else 620",
            "missing = quote_unavailable_reasons(homeMarketValue, fico_priced)",
            "quoteUnavailableInputs = missing + (['baseRate'] if baseRateMissingReason else [])",
        ),
        "services.py:4800",
    ),
    "quoteUnavailableReasons": (
        (
            "home = ['Home value'] if 'homeMarketValue' in quoteUnavailableInputs else []",
            "fico_label = ['FICO score'] if 'fico' in quoteUnavailableInputs else []",
            "base = [baseRateMissingReason or 'Base rate'] if 'baseRate' in quoteUnavailableInputs else []",
            "quoteUnavailableReasons = home + fico_label + base",
        ),
        "services.py:7129",
    ),
    "revolvingPaymentShare": (
        (
            "revolvingPaymentShare = revolvingDebtMonthlyPayment / totalMonthlyPayment * 100 if revolvingDebtMonthlyPayment is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "secondMortgagePaymentShare": (
        (
            "secondMortgagePaymentShare = helocSecondMortgageMonthlyPayment / totalMonthlyPayment * 100 if helocSecondMortgageMonthlyPayment is not None and totalMonthlyPayment else None",
        ),
        "figures.py:411",
    ),
    "totalLeftoverBalance": (
        ("totalLeftoverBalance = max(leftoverBalance or 0, 0) + untickedDebtBalance",),
        "views.py:3709",
    ),
    "totalLeftoverPayment": (
        ("totalLeftoverPayment = max(leftoverPayment or 0, 0) + untickedDebtPayment",),
        "views.py:3706",
    ),
    "totalPaidCurrentPlan": (
        (
            "totalPaidCurrentPlan = None if None in [totalCurrentBalance, totalInterestToBePaid] else totalCurrentBalance + totalInterestToBePaid",
        ),
        "figures.py:373",
    ),
    "totalPaidWithGoodLoan": (
        (
            "totalPaidWithGoodLoan = None if None in [newLoanAmountGoodLoan, interestWithGoodLoanSavingsApplied] else newLoanAmountGoodLoan + interestWithGoodLoanSavingsApplied",
        ),
        "figures.py:376",
    ),
    "untickedDebtBalance": (
        (
            "# includes otherPropertyLienBalance: a lien the plan leaves out is leftover debt",
            "ticked_balance = planNonMortgageBalance + totalMortgageBalance",
            "untickedDebtBalance = max(totalCurrentBalance - ticked_balance, 0)",
        ),
        "views.py:3646",
    ),
    "untickedDebtPayment": (
        (
            "# includes otherPropertyLienPayment: still paid after closing, so it stays in the DTI",
            "# the ticked run's total: its non-mortgage payments + its mortgage side (IRRRL: today's housing payment), floored at the file's monthly payment when the HELOC is of unknown provenance",
            "base = planNonMortgagePayment + (currentHousingPayment if level == 2 else totalMortgagePayment)",
            "floor = float(monthlyPayment or 0) if helocProvenance == 'unknown' and level != 2 else 0",
            "ticked_total = max(base, floor) + (0 if level == 2 else insuranceAddedToCurrentPayment)",
            "untickedDebtPayment = max(totalMonthlyPayment - ticked_total, 0)",
        ),
        "views.py:3645",
    ),
    "yearlyEquityBuiltWithGoodLoan": (
        (
            "equity_built = None if None in [monthlyHomeEquityGoodloanNoSavings, totalMonthlySavingsWithTaxes] else monthlyHomeEquityGoodloanNoSavings + totalMonthlySavingsWithTaxes",
            "yearlyEquityBuiltWithGoodLoan = None if equity_built is None else equity_built * 12",
        ),
        "figures.py:388",
    ),
    "yearlyHomeEquityCurrently": (
        (
            "yearlyHomeEquityCurrently = None if monthlyHomeEquityCurrently is None else monthlyHomeEquityCurrently * 12",
        ),
        "figures.py:384",
    ),
    "yearlyHomeEquityIncrease": (
        (
            "increase = None if None in [monthlyHomeEquityGoodloanWithSavings, monthlyHomeEquityCurrently] else monthlyHomeEquityGoodloanWithSavings - monthlyHomeEquityCurrently",
            "yearlyHomeEquityIncrease = None if increase is None else increase * 12",
        ),
        "figures.py:386",
    ),
    "mortgageCurrentRate": (
        (
            "# Input: financialData.mortgageCurrentRate = resolve_unknown_mortgage_rate(financial_status.mortgage_current_rate, financial_status.original_loan_date) (services.py:4830): the column as stored (percent) unless NULL, -1 or < 1.0, then 2.25 for loans originated Apr 2020–Feb 2022, else 5.75. The raw column is not on this page",
        ),
        "services.py:4830",
    ),
    "mortgageMonthlyPayment": (
        (
            "# Input: financialData.mortgageMonthlyPayment = financial_status.mortgage_monthly_payment as stored (data[27], services.py:4821): the sum over the ticked mortgage tradelines; when accounts are unticked, the all-debts run adds the unticked mortgage-category soft-pull payments",
        ),
        "services.py:4821",
    ),
    "mortgageOverallBalance": (
        (
            "# Input: financialData.mortgageOverallBalance = financial_status.mortgage_overall_balance as stored (data[23], services.py:4817): the sum over the ticked mortgage tradelines; when accounts are unticked, the all-debts run adds the unticked mortgage-category soft-pull balances",
        ),
        "services.py:4817",
    ),
    "otherPropertyLienBalance": (
        (
            # an input: worked out from the soft-pull rows, not from figures on this page
            "# Sum of the ticked mortgage / second mortgage / HELOC balances the plan leaves out. Each trade is placed by lien_property.place, on positive evidence only: (1) an open subject-title lien recorded by the credit date matches by lender or by balance within 15%: home; (2) another property's own record (Pre-Fi non-primary OpenLoans) shows a loan matching by lender and balance within 10%: other; (3) no usable subject title, or one with no open lien: home, flagged title may be stale; (4) else home, unverified. Left out: other-property liens, or on DSCR the liens on the home (1). Never left out: rows a rep typed in, rows the rep paid off anyway (Pay off this one too), authorized-user trades. Bureau totals stand in for a category with no rows",
        ),
        "views.py:3818",
    ),
    "otherPropertyLienPayment": (
        (
            # an input: worked out from the soft-pull rows, not from figures on this page
            "# Sum of the payments of the liens in {otherPropertyLienBalance}; they stay in the current and the new total payment (DTI)",
        ),
        "views.py:3819",
    ),
    "unverifiedPropertyLiens": (
        (
            # an input: worked out from the soft-pull rows, not from figures on this page
            "# Count of mortgage-type trades the home's title has liens for but none matching (lien_property branch 4): kept on the home, as before",
        ),
        "views.py:3820",
    ),
    "titleMayBeStaleLiens": (
        (
            # an input: worked out from the soft-pull rows, not from figures on this page
            "# Count of mortgage-type trades kept on the home because there is no usable title or it shows no open lien (lien_property branch 3): re-pull the title",
        ),
        "views.py:3823",
    ),
    # The 15-year option, IRRRL net tangible benefit, insurance and property-tax increases (scoped)
    "fifteenYear.interest_saved": (
        (
            "offer_interest = offer.monthly_pi * offer.months - offer.loan_amount",
            "fifteen_interest = fifteen.monthly_pi * fifteen.months - fifteen.loan_amount",
            "interest_saved = offer_interest - fifteen_interest",
        ),
        "scenario_15yr.py:388",
    ),
    "fifteenYear.extra_per_month": (
        ("extra_per_month = fifteen.monthly_total - offer.monthly_total",),
        "scenario_15yr.py:392",
    ),
    "fifteenYear.years_sooner": (
        (
            "offer_years = offer.months // 12",
            "fifteen_years = fifteen.months // 12",
            "years_sooner = offer_years - fifteen_years",
        ),
        "scenario_15yr.py:399",
    ),
    "fifteenYear.offer.rate_pct": (
        (
            "annual_rate = newRateGoodLoan",
            "rate_pct = annual_rate * 100",
        ),
        "scenario_15yr.py:264",
    ),
    "fifteenYear.fifteen.rate_pct": (
        (
            "# the 15-year run is priced at a quoted rate: the offer's plus the spread (settings SCENARIO_15YR_RATE_ADJUSTMENT_PCT, a placeholder), floored at 0",
            "offer_rate = newRateGoodLoan",
            "annual_rate = max(offer_rate + rate_adjustment_pct / 100, 0)",
            "rate_pct = annual_rate * 100",
        ),
        "scenario_15yr.py:126",
    ),
    "fifteenYear.offer.apr_pct": (
        (
            "# VA funding fee waived for APR; FHA UFMIP is a prepaid finance charge; closing costs 4% of the base loan",
            "L = newLoanAmountGoodLoan - (vaFundingFee or 0)",
            "ufmip = fhaUfmip or 0",
            "prepaid = (L - ufmip) * 0.04 + ufmip",
            "mip = (fhaMonthlyMip or 0) if isFhaClient else 0",
            "n = newTermWithGoodloan",
            "k = 132 if fhaMipDuration == '11 years' else n",
            "r = newRateGoodLoan / 12",
            "pi = L * r * (1 + r) ** n / ((1 + r) ** n - 1) if r > 0 else L / n",
            "apr = annual_percentage_rate(L - prepaid, pi, n, monthly_mip=mip, mip_months=k)",
            "apr_pct = apr * 100",
        ),
        "services.py:7235",
    ),
    "fifteenYear.fifteen.apr_pct": (
        (
            "# the 180-month run's calculate_apr: VA funding fee waived; FHA UFMIP a prepaid finance charge; closing costs 4% of the base loan",
            "L = fifteen.loan_amount - (vaFundingFee or 0)",
            "ufmip = fhaUfmip or 0",
            "prepaid = (L - ufmip) * 0.04 + ufmip",
            "mip = fifteen.monthly_mip",
            "n = fifteen.months",
            "k = 132 if fifteen.mip_duration == '11 years' else n",
            "r = fifteen.annual_rate / 12",
            "pi = L * r * (1 + r) ** n / ((1 + r) ** n - 1) if r > 0 else L / n",
            "apr = annual_percentage_rate(L - prepaid, pi, n, monthly_mip=mip, mip_months=k)",
            "apr_pct = apr * 100",
        ),
        "services.py:7235",
    ),
    "fifteenYear.offer.monthly_pi": (
        (
            "L = newLoanAmountGoodLoan",
            "n = newTermWithGoodloan",
            "r = newRateGoodLoan / 12",
            "monthly_pi = L * r * (1 + r) ** n / ((1 + r) ** n - 1) if r > 0 else L / n",
        ),
        "scenario_15yr.py:317",
    ),
    "fifteenYear.fifteen.monthly_pi": (
        (
            "L = fifteen.loan_amount",
            "n = fifteen.months",
            "r = fifteen.annual_rate / 12",
            "monthly_pi = L * r * (1 + r) ** n / ((1 + r) ** n - 1) if r > 0 else L / n",
        ),
        "scenario_15yr.py:317",
    ),
    "fifteenYear.offer.monthly_mip": (
        ("monthly_mip = (fhaMonthlyMip or 0) if isFhaClient else 0",),
        "scenario_15yr.py:326",
    ),
    "fifteenYear.fifteen.monthly_mip": (
        (
            "# FHA base = the loan before the financed 1.75% UFMIP; rate from HUD's 15-years-or-less chart",
            "base = newLoanAmountGoodLoan / 1.0175",
            "rate = fifteen.mip_annual_rate",
            "monthly_mip = round(base * rate / 12, 2) if isFhaClient else 0",
        ),
        "scenario_15yr.py:326",
    ),
    "fifteenYear.offer.monthly_escrow": (
        (
            "taxes = (propertyTaxes or 0) / 12",
            "insurance = homeownersInsuranceUsed / 12 if homeownersInsuranceUsed and homeownersInsuranceUsed > 0 else 125",
            "monthly_escrow = taxes + insurance",
        ),
        "services.py:4087",
    ),
    "fifteenYear.fifteen.monthly_escrow": (
        (
            "# escrow does not depend on the term: the 180-month run's is the same as the offer's",
            "taxes = (propertyTaxes or 0) / 12",
            "insurance = homeownersInsuranceUsed / 12 if homeownersInsuranceUsed and homeownersInsuranceUsed > 0 else 125",
            "monthly_escrow = taxes + insurance",
        ),
        "services.py:4087",
    ),
    "fifteenYear.offer.leftover_payment": (
        ("leftover_payment = max(leftoverPayment or 0, 0)",),
        "scenario_15yr.py:343",
    ),
    "fifteenYear.fifteen.leftover_payment": (
        (
            "# sized on the debt the loan leaves unpaid, which does not depend on the term",
            "leftover_payment = max(leftoverPayment or 0, 0)",
        ),
        "scenario_15yr.py:343",
    ),
    "fifteenYear.offer.monthly_total": (
        (
            "pi = offer.monthly_pi",
            "mip = offer.monthly_mip",
            "escrow = offer.monthly_escrow",
            "leftover = offer.leftover_payment",
            "monthly_total = pi + mip + escrow + leftover",
        ),
        "services.py:6165",
    ),
    "fifteenYear.fifteen.monthly_total": (
        (
            "pi = fifteen.monthly_pi",
            "mip = fifteen.monthly_mip",
            "escrow = fifteen.monthly_escrow",
            "leftover = fifteen.leftover_payment",
            "monthly_total = pi + mip + escrow + leftover",
        ),
        "services.py:6165",
    ),
    "fifteenYear.offer.total_interest": (
        ("total_interest = offer.monthly_pi * offer.months - offer.loan_amount",),
        "scenario_15yr.py:330",
    ),
    "fifteenYear.fifteen.total_interest": (
        ("total_interest = fifteen.monthly_pi * fifteen.months - fifteen.loan_amount",),
        "scenario_15yr.py:330",
    ),
    "fifteenYear.offer.payoff_date": (
        ("payoff_date = add_months(first_payment_date, offer.months - 1)",),
        "scenario_15yr.py:346",
    ),
    "fifteenYear.fifteen.payoff_date": (
        ("payoff_date = add_months(first_payment_date, fifteen.months - 1)",),
        "scenario_15yr.py:346",
    ),
    "fifteenYear.offer.mip_rate_pct": (
        ("mip_rate_pct = fhaAnnualMipRate * 100 if isFhaClient else None",),
        "scenario_15yr.py:348",
    ),
    "fifteenYear.fifteen.mip_rate_pct": (
        (
            "# HUD's 15-years-or-less chart on the FHA base (loan before the financed 1.75% UFMIP)",
            "base = newLoanAmountGoodLoan / 1.0175",
            "ltv = base / homeMarketValue",
            "rate = fha_annual_mip_rate(base, ltv, fifteen.months)[0]",
            "mip_rate_pct = rate * 100 if isFhaClient else None",
        ),
        "services.py:3194",
    ),
    "fifteenYear.rate_adjustment_abs": (
        (
            "# settings SCENARIO_15YR_RATE_ADJUSTMENT_PCT (default −0.50 points), a product placeholder",
            "rate_adjustment_abs = abs(rate_adjustment_pct)",
        ),
        "scenario_15yr.py:403",
    ),
    "fifteenYear.loan_amount": (
        ("loan_amount = newLoanAmountGoodLoan",),
        "scenario_15yr.py:373",
    ),
    "fifteenYear.first_payment_date": (
        (
            "# today's month, counted from Jan 2000; then the 1st of the month two months on (skip-a-month)",
            "months = date_difference_in_months('20000101')",
            "today = str((2000 + months // 12) * 10000 + (months % 12 + 1) * 100 + 1)",
            "first_payment_date = irrrl_first_payment_due(today)",
        ),
        "scenario_15yr.py:508",
    ),
    "fifteenYear.milestones.offer_balance": (
        (
            "L = newLoanAmountGoodLoan",
            "r = newRateGoodLoan / 12",
            "n = newTermWithGoodloan",
            "m = year * 12",
            "grown_n = (1 + r) ** n",
            "grown_m = (1 + r) ** m",
            "offer_balance = L if m <= 0 else 0 if m >= n else max(L * (grown_n - grown_m) / (grown_n - 1), 0) if r > 0 else L - L * m / n",
        ),
        "scenario_15yr.py:275",
    ),
    "fifteenYear.milestones.fifteen_balance": (
        (
            "# the 15-year rate with the default spread (−0.50 points); a settings override is not visible from this row",
            "L = newLoanAmountGoodLoan",
            "r = fifteen_year_rate(newRateGoodLoan) / 12",
            "n = 180",
            "m = year * 12",
            "grown_n = (1 + r) ** n",
            "grown_m = (1 + r) ** m",
            "fifteen_balance = L if m <= 0 else 0 if m >= n else max(L * (grown_n - grown_m) / (grown_n - 1), 0) if r > 0 else L - L * m / n",
        ),
        "scenario_15yr.py:275",
    ),
    "fifteenYear.milestones.offer_equity": (
        (
            "# home value held flat",
            "home = homeMarketValue",
            "offer_equity = home - offer_balance if home and home > 0 else None",
        ),
        "scenario_15yr.py:487",
    ),
    "fifteenYear.milestones.fifteen_equity": (
        (
            "# home value held flat",
            "home = homeMarketValue",
            "fifteen_equity = home - fifteen_balance if home and home > 0 else None",
        ),
        "scenario_15yr.py:488",
    ),
    "irrrlNtb.rateDrop": (
        (
            "current_rate = float(mortgageCurrentRate) if mortgageCurrentRate is not None else None",
            "new_rate = newRateGoodLoan * 100 if newRateGoodLoan is not None else None",
            "rateDrop = round(current_rate - new_rate, 4) if current_rate is not None and new_rate is not None else None",
        ),
        "services.py:2736",
    ),
    "irrrlNtb.rateDropRequired": (
        (
            "# 38 U.S.C. 3709(b)(2) fixed to fixed 0.50, (b)(3) into an ARM 2.00; the engine never passes an ARM",
            "new_loan_is_arm = False",
            "rateDropRequired = 2.0 if new_loan_is_arm else 0.5",
        ),
        "services.py:2721",
    ),
    "irrrlNtb.recoupmentMonths": (
        (
            "# today's P&I: the rebuilt payment, else the payment on file less the escrow estimate (shown to the cent)",
            "costs = max(estimatedClosingCost or 0, 0)",
            "current_pi = currentPI",
            "new_pi = newPaymentGoodLoanNoEscrow",
            "pi_reduction = round(current_pi - new_pi, 2)",
            "recoupmentMonths = round(costs / pi_reduction, 1) if pi_reduction > 0 else None",
        ),
        "services.py:2798",
    ),
    "irrrlNtb.recoupmentMaxMonths": (
        (
            "# IRRRL_RECOUPMENT_MAX_MONTHS, 38 U.S.C. 3709(a)",
            "recoupmentMaxMonths = 36",
        ),
        "services.py:2607",
    ),
    "insuranceIncrease.increase.monthly_size": (
        (
            "# premium at closing = today's premium ÷ the NAIC state/band trend (to_year ÷ from_year); the unrounded trend is not on the page",
            "premium_now_ = homeownersInsuranceUsed",
            "premium_then = premium_at_closing",
            "annual = premium_now_ - premium_then",
            "monthly_size = abs(round(annual / 12, 2))",
        ),
        "insurance_trend.py:226",
    ),
    "insuranceIncrease.increase.annual_size": (
        (
            "# premium at closing = today's premium ÷ the NAIC state/band trend (to_year ÷ from_year); the unrounded trend is not on the page",
            "premium_now_ = homeownersInsuranceUsed",
            "premium_then = premium_at_closing",
            "annual_size = abs(round(premium_now_ - premium_then, 2))",
        ),
        "insurance_trend.py:227",
    ),
    "propertyTax.snapshot.annual_amount": (
        (
            "# annual_amount of the newest-tax-year ({tax_year}) PropertyTaxReading at the client's current address, as stored from the county record's taxInfo.taxAmount; not derived",
        ),
        "property_tax.py:454",
    ),
    "propertyTax.snapshot.monthly_amount": (
        (
            "# annual_amount is the newest-tax-year ({tax_year}) PropertyTaxReading at the client's current address, as stored from the county record's taxInfo.taxAmount; not derived",
            "# ÷ 12, rounded half up to the cent",
            "cents = annual_amount * Decimal(100) / Decimal(12)",
            "monthly_amount = floor(cents + Decimal('0.5')) / 100",
        ),
        "property_tax.py:167",
    ),
    "propertyTax.increase.monthly_size": (
        (
            "# the two newest tax years' readings at the current address; ÷ 12 rounded half up to the cent",
            "change = to_amount - from_amount",
            "cents = abs(change) * Decimal(100) / Decimal(12)",
            "monthly_size = floor(cents + Decimal('0.5')) / 100",
        ),
        "property_tax.py:261",
    ),
    "propertyTax.increase.annual_size": (
        (
            "# the two newest tax years' readings at the current address",
            "annual_size = abs(to_amount - from_amount)",
        ),
        "property_tax.py:268",
    ),
    # DSCR: the file record, portfolio rows, second track, scenarios and plan (scoped)
    "dscrRecord.portfolio_value": (
        (
            "# Σ estimated_value over the investment doors (dscr.portfolio's loop); a door with no value is skipped",
            "portfolio_value = portfolio(userId)['door_value']",
        ),
        "dscr.py:238",
    ),
    "dscrRecord.portfolio_rent": (
        (
            "# Σ rent over the {doors_counted} doors that have both a rent and a PITIA (dscr_ratio's loop)",
            "portfolio_rent = dscr_ratio(userId)['gross_rent']",
        ),
        "dscr.py:526",
    ),
    "dscrRecord.portfolio_pitia": (
        (
            "# Σ door PITIA over the same doors; door PITIA = P&I + taxes + insurance + HOA when all three are on file, else P&I",
            "portfolio_pitia = dscr_ratio(userId)['debt_service']",
        ),
        "dscr.py:527",
    ),
    "dscrRecord.cashflow_monthly": (
        (
            "cashflow_monthly = None if portfolio_rent is None or portfolio_pitia is None else portfolio_rent - portfolio_pitia",
        ),
        "dscr.py:915",
    ),
    "dscrRecord.cashflow_yearly": (
        (
            "cashflow_yearly = None if cashflow_monthly is None else cashflow_monthly * 12",
        ),
        "dscr.py:964",
    ),
    "dscrRecord.cashflow_per_door_monthly": (
        (
            "# per door the figures cover, not every door on file",
            "cashflow_per_door_monthly = None if cashflow_monthly is None or not doors_counted else _quantize(cashflow_monthly / Decimal(doors_counted), 2)",
        ),
        "dscr.py:965",
    ),
    "dscrRecord.cashflow_per_door_yearly": (
        (
            "cashflow_per_door_yearly = None if cashflow_monthly is None or not doors_counted else _quantize(cashflow_monthly / Decimal(doors_counted) * Decimal(12), 2)",
        ),
        "dscr.py:968",
    ),
    "dscrRecord.blended_dscr": (
        (
            "blended_dscr = None if portfolio_rent is None or portfolio_pitia is None or portfolio_pitia <= 0 else _quantize(portfolio_rent / portfolio_pitia, 2)",
        ),
        "dscr.py:575",
    ),
    "dscrRecord.mortgage_primary.balance": (
        (
            "# the primary residence's property row, not the credit report; $0 when no primary is on file ({eligible})",
            "balance = 0 if eligible else portfolio(userId)['primary']['open_loan_balance']",
        ),
        "dscr.py:442",
    ),
    "dscrRecord.mortgage_primary.payment": (
        (
            "# the primary residence's property row, not the credit report; $0 when no primary is on file ({eligible})",
            "payment = 0 if eligible else portfolio(userId)['primary']['open_loan_payment']",
        ),
        "dscr.py:443",
    ),
    "dscrRecord.mortgage_investment.balance": (
        (
            "# strict: None if ANY door lacks a balance",
            "balance = _sum_strict(portfolio(userId)['doors'], 'open_loan_balance')",
        ),
        "dscr.py:425",
    ),
    "dscrRecord.mortgage_investment.payment": (
        (
            "# strict: None if ANY door lacks a payment (P&I, no escrow)",
            "payment = _sum_strict(portfolio(userId)['doors'], 'open_loan_payment')",
        ),
        "dscr.py:426",
    ),
    "dscrRecord.mortgage_total.balance": (
        (
            "balance = None if mortgage_primary.balance is None or mortgage_investment.balance is None else mortgage_primary.balance + mortgage_investment.balance",
        ),
        "dscr.py:942",
    ),
    "dscrRecord.mortgage_total.payment": (
        (
            "payment = None if mortgage_primary.payment is None or mortgage_investment.payment is None else mortgage_primary.payment + mortgage_investment.payment",
        ),
        "dscr.py:943",
    ),
    "dscrProperty.value": (
        (
            "# PropertyEntry estimated_value as stored; nothing is computed, and the row carries no key to look the entry up by",
        ),
        "dscr.py:868",
    ),
    "dscrProperty.lien": (
        (
            "# PropertyEntry open_loan_balance as stored; nothing is computed, and the row carries no key to look the entry up by",
        ),
        "dscr.py:869",
    ),
    "dscrProperty.equity": (
        (
            "# PropertyEntry estimated_equity (vendor value minus liens, not recomputed) as stored; nothing is computed, and the row carries no key to look the entry up by",
        ),
        "dscr.py:870",
    ),
    "dscrProperty.ltv": (
        (
            "ltv = None if lien is None or not value else _quantize(lien / value * Decimal(100), 0)",
        ),
        "dscr.py:828",
    ),
    "dscrProperty.rent": (
        (
            "# PropertyEntry monthly_rent as stored; nothing is computed, and the row carries no key to look the entry up by",
        ),
        "dscr.py:872",
    ),
    "dscrProperty.pitia": (
        (
            "# PropertyEntry open_loan_payment + monthly_taxes + monthly_insurance + monthly_hoa when all three are on file ({pitia_basis}), else the payment alone; those inputs are not on this row",
            "pitia = open_loan_payment + monthly_taxes + monthly_insurance + monthly_hoa if pitia_basis == 'pitia' else open_loan_payment",
        ),
        "dscr.py:168",
    ),
    "dscrProperty.dscr": (
        ("dscr = None if rent is None or not pitia else _quantize(rent / pitia, 2)",),
        "dscr.py:840",
    ),
    "dscrEligibleTotal.value": (
        (
            "# Σ estimated_value over all {doors} doors (dscr.portfolio's loop), missing ones skipped",
            "value = portfolio(userId)['door_value']",
        ),
        "dscr.py:235",
    ),
    "dscrEligibleTotal.lien": (
        (
            "# Σ open_loan_balance over all {doors} doors (dscr.portfolio's loop), missing ones skipped",
            "lien = portfolio(userId)['door_loan_balance']",
        ),
        "dscr.py:238",
    ),
    "dscrEligibleTotal.equity": (
        (
            "# Σ vendor estimated_equity over all {doors} doors (dscr.portfolio's loop), missing ones skipped",
            "equity = portfolio(userId)['door_equity']",
        ),
        "dscr.py:236",
    ),
    "dscrEligibleTotal.ltv": (
        (
            "ltv = None if lien is None or not value else _quantize(lien / value * Decimal(100), 0)",
        ),
        "dscr.py:991",
    ),
    "dscrEligibleTotal.rent": (
        (
            "# Σ rent over the {doors_rated} doors with both a rent and a PITIA (dscr_ratio's loop)",
            "rent = dscr_ratio(userId)['gross_rent']",
        ),
        "dscr.py:526",
    ),
    "dscrEligibleTotal.pitia": (
        (
            "# Σ door PITIA over the same {doors_rated} doors (dscr_ratio's loop)",
            "pitia = dscr_ratio(userId)['debt_service']",
        ),
        "dscr.py:527",
    ),
    "dscrEligibleTotal.dscr": (
        (
            "dscr = None if rent is None or pitia is None or pitia <= 0 else _quantize(rent / pitia, 2)",
        ),
        "dscr.py:575",
    ),
    "dscrSecondTrack.value": (
        (
            "# the primary residence's estimated_value as stored",
            "value = portfolio(userId)['primary']['estimated_value']",
        ),
        "dscr.py:1187",
    ),
    "dscrSecondTrack.lien": (
        (
            "# the primary residence's open_loan_balance as stored",
            "lien = portfolio(userId)['primary']['open_loan_balance']",
        ),
        "dscr.py:1188",
    ),
    "dscrSecondTrack.max_ltv_pct": (
        (
            "# program cap: VA cash-out 1.00 (only with a VA lien on file), Conventional and FHA cash-out 0.80",
            "cap = Decimal('1.00') if program == 'VA cash-out' else Decimal('0.80')",
            "max_ltv_pct = _quantize(cap * Decimal(100), 0)",
        ),
        "dscr.py:1164",
    ),
    "dscrSecondTrack.limit": (
        (
            "# looked up, not computed: VA none; Conventional lookup_conventional_loan_limit(state, ZIP); FHA lookup_fha_loan_limit(state, ZIP); None without an entry. The lookup tables are not callable from here",
        ),
        "dscr.py:1197",
    ),
    "dscrSecondTrack.max_loan": (
        (
            "value = portfolio(userId)['primary']['estimated_value']",
            "by_ltv = _quantize(value * max_ltv_pct / Decimal(100), 2)",
            "max_loan = by_ltv if limit is None else min(by_ltv, limit)",
        ),
        "dscr.py:1154",
    ),
    "dscrSecondTrack.cash_out": (
        (
            "lien = portfolio(userId)['primary']['open_loan_balance']",
            "cash_out = None if max_loan is None or lien is None else max(max_loan - lien, Decimal(0))",
        ),
        "dscr.py:1160",
    ),
    "dscrScenario.new_loan": (
        (
            "# Σ the per-door loans of this row's combination (dscr_pricing.choose); Current has none",
            "plan = 'rate_term' if label == 'Rate & term' else ('max_cash' if label == 'Cash-out · the plan' else 'debt_payoff')",
            "new_loan = None if label == 'Current' else _q(_sum_strict(dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection'][plan]['properties'], 'loan'))",
        ),
        "dscr_projection.py:287",
    ),
    "dscrScenario.cash_out": (
        (
            "# Σ per-door net cash (loan − lien − 4% closing − points; kept doors 0), before any debt payoff",
            "plan = 'rate_term' if label == 'Rate & term' else ('max_cash' if label == 'Cash-out · the plan' else 'debt_payoff')",
            "cash_out = Decimal(0) if label == 'Current' else _q(_sum_strict(dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection'][plan]['properties'], 'net_cash'))",
        ),
        "dscr_projection.py:295",
    ),
    "dscrScenario.pitia": (
        (
            "# Current: doors' P&I + escrow today; a plan: its P&I (new loans; kept doors pay today's, rounded to the dollar) + the same escrow",
            "plan = 'rate_term' if label == 'Rate & term' else ('max_cash' if label == 'Cash-out · the plan' else 'debt_payoff')",
            "escrow = _escrow(portfolio(userId)['doors'])",
            "principal_interest = portfolio_summary(userId)['mortgage_payments'] if label == 'Current' else dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection'][plan]['principal_interest']",
            "pitia = _q(principal_interest + escrow)",
        ),
        "dscr_projection.py:301",
    ),
    "dscrScenario.dscr": (
        (
            "# Current: today's blended DSCR over the doors with both; a plan: Σ rent (None if any door lacks one) ÷ its PITIA",
            "missing = len(portfolio(userId)['doors_missing_rent']) + len(portfolio(userId)['doors_missing_payment'])",
            "rent = dscr_ratio(userId)['gross_rent'] if label == 'Current' else (None if missing else portfolio(userId)['gross_rent'])",
            "cost = dscr_ratio(userId)['debt_service'] if label == 'Current' else pitia",
            "dscr = None if rent is None or cost is None or cost <= 0 else _quantize(rent / cost, 2)",
        ),
        "dscr_projection.py:312",
    ),
    "dscrScenario.cap_pct": (
        (
            "# the plan's blended LTV: Σ new loans ÷ Σ value of the doors it finances (not a program cap)",
            "ltv = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['ltv_cap']",
            "cap_pct = None if ltv is None else _quantize(ltv * Decimal(100), 0)",
        ),
        "dscr.py:1503",
    ),
    "dscrScenario.rate_pct": (
        (
            "# loan-weighted rate of the plan's new loans: Σ(loan × rate) ÷ Σ loan",
            "new_interest = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['new_interest']",
            "new_loan = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['new_loan']",
            "blended_rate = None if not new_loan else new_interest / new_loan",
            "rate_pct = None if blended_rate is None else _quantize(blended_rate * Decimal(100), 3)",
        ),
        "dscr_projection.py:291",
    ),
    "dscrScenario.term_years": (
        (
            "# DSCR_TERM_MONTHS (360) in whole years",
            "term_years = 360 // 12",
        ),
        "dscr.py:1507",
    ),
    "dscrScenario.cleared": (
        (
            "# the plan's cash pays whole clearable debts (no real-estate liens), highest rate first",
            "cash = _q(_sum_strict(dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['properties'], 'net_cash'))",
            "cleared = _bucket(_clear(clearable_debts(debt_split(userId)), cash)[0])['balance']",
        ),
        "dscr_projection.py:212",
    ),
    "dscrScenario.left_after_payoff": (
        (
            "cash = _q(_sum_strict(dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['properties'], 'net_cash'))",
            "cash_at_closing = _q(cash - cleared)",
            "# cash_at_closing is already net of the cleared debt, and the engine subtracts it again",
            "left_after_payoff = cash_at_closing - cleared",
        ),
        "dscr.py:1510",
    ),
    "dscrScenario.payment_now": (
        (
            "# doors' P&I + their escrow today, + every debt payment today (totalNonMortgagePayment + included business-category debts)",
            "pi_now = portfolio_summary(userId)['mortgage_payments']",
            "escrow = _escrow(portfolio(userId)['doors'])",
            "debt_payment = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['current']['debt_payment']",
            "payment_now = _q(pi_now + escrow + debt_payment)",
        ),
        "dscr_projection.py:566",
    ),
    "dscrScenario.payment_new": (
        (
            "# the plan's P&I + escrow, + the debt payments its cash does not clear",
            "principal_interest = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['principal_interest']",
            "escrow = _escrow(portfolio(userId)['doors'])",
            "debt_now = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['current']['debt_payment']",
            "cleared_payment = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['cleared']['payment']",
            "payment_new = _q(principal_interest + escrow + debt_now - cleared_payment)",
        ),
        "dscr_projection.py:303",
    ),
    "dscrPlan.ltv": (
        (
            "# chosen by dscr_pricing.choose: from the cap {ltv_cap} down in 0.05 steps to 0.50 (hard money from 0.70); shown as the loan it sized ÷ the value",
            "ltv = None if kind == 'keep' else loan / value",
        ),
        "dscr_pricing.py:299",
    ),
    "dscrPlan.loan": (
        ("loan = Decimal(0) if kind == 'keep' else _q(value * ltv)",),
        "dscr_pricing.py:313",
    ),
    "dscrPlan.rate_pct": (
        (
            "# rate: DSCR base rate + mean DSCR rate-sheet LLPA for this door's LTV, loan, FICO, units and ratio tier; hard money: the hard_money base rate",
            "annual_rate = rate",
            "rate_pct = None if annual_rate is None else _quantize(annual_rate * Decimal(100), 3)",
        ),
        "dscr_projection.py:250",
    ),
    "dscrPlan.payment": (
        (
            "# kept: today's open_loan_payment (not on this row); hard money: interest-only",
            "loan_exact = None if kind == 'keep' else value * ltv",
            "annual_rate = rate",
            "r = None if kind == 'keep' else annual_rate / 12",
            "pi = open_loan_payment if kind == 'keep' else (loan_exact * r if hard_money else loan_exact * r * (1 + r) ** term_months / ((1 + r) ** term_months - 1))",
            "payment = _q(_dec(pi))",
        ),
        "dscr_pricing.py:327",
    ),
    "dscrPlan.closing_costs": (
        (
            "closing_costs = Decimal(0) if kind == 'keep' else _q(value * ltv * Decimal('0.04'))",
        ),
        "dscr_pricing.py:314",
    ),
    "dscrPlan.points": (
        (
            "points = _q(value * ltv * Decimal('2.0') / Decimal(100)) if hard_money else Decimal(0)",
        ),
        "dscr_pricing.py:349",
    ),
    "dscrPlan.net_cash": (
        (
            "loan_exact = None if kind == 'keep' else value * ltv",
            "closing = None if kind == 'keep' else loan_exact * Decimal('0.04')",
            "points_exact = loan_exact * Decimal('2.0') / Decimal(100) if hard_money else Decimal(0)",
            "net_cash = Decimal(0) if kind == 'keep' else _q(loan_exact - lien - closing - points_exact)",
        ),
        "dscr_pricing.py:315",
    ),
    "dscrPlan.dscr_ratio": (
        (
            "# rent ÷ (P&I + the door's escrow); no rent: the 1.00x tier is assumed; the door's escrow is not on this row",
            "dscr_ratio = Decimal('1.00') if ratio_assumed else (None if rent is None else _quantize(rent / (payment + escrow), 2))",
        ),
        "dscr_pricing.py:166",
    ),
    "dscrPlan.term_months": (
        (
            "# HARD_MONEY_TERM_MONTHS 12; DSCR_TERM_MONTHS 360; kept: none",
            "term_months = 12 if hard_money else (None if kind == 'keep' else 360)",
        ),
        "dscr_pricing.py:368",
    ),
    # DSCR: benefits overview and eligibility & pricing panels (scoped)
    "dscrBenefits.current.dscr": (
        (
            "# rent ÷ PITIA today over the doors that have both (dscr_ratio)",
            "rent = dscr_ratio(userId)['gross_rent']",
            "pitia = dscr_ratio(userId)['debt_service']",
            "dscr = None if rent is None or pitia is None or pitia <= 0 else _quantize(rent / pitia, 2)",
        ),
        "dscr.py:575",
    ),
    "dscrBenefits.doors_rated": (
        (
            "doors_rated = None if door_count is None or doors_unrated is None else door_count - doors_unrated",
        ),
        "dscr.py:538",
    ),
    "dscrBenefits.current.monthly_payments": (
        (
            "# doors' P&I + their escrow today, + every debt payment today (totalNonMortgagePayment + included business-category debts)",
            "pi_now = portfolio_summary(userId)['mortgage_payments']",
            "escrow = _escrow(portfolio(userId)['doors'])",
            "debt_payment = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['current']['debt_payment']",
            "monthly_payments = _q(pi_now + escrow + debt_payment)",
        ),
        "dscr_projection.py:566",
    ),
    "dscrBenefits.current.cash_available": (
        (
            "# the projection's current has no cash_available, so None or 0 gives 0",
            "cash_available = _dec(None) or Decimal(0)",
        ),
        "dscr.py:1068",
    ),
    "dscrBenefits.current.cash_flow": (
        (
            "# None when any door lacks a rent or a payment",
            "pi_now = portfolio_summary(userId)['mortgage_payments']",
            "escrow = _escrow(portfolio(userId)['doors'])",
            "debt_payment = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['current']['debt_payment']",
            "cash_flow = None if goodloan.rent is None else _q(goodloan.rent - pi_now - escrow - debt_payment)",
        ),
        "dscr_projection.py:568",
    ),
    "dscrBenefits.goodloan.dscr": (
        (
            "# rent ÷ the plan's PITIA (the engine divides by it unrounded)",
            "dscr = None if goodloan.rent is None or goodloan.pitia <= 0 else _quantize(goodloan.rent / goodloan.pitia, 2)",
        ),
        "dscr_projection.py:312",
    ),
    "dscrBenefits.goodloan.monthly_payments": (
        (
            "# the plan's PITIA + the debt payments the cash does not clear",
            "debt_now = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['current']['debt_payment']",
            "cleared_payment = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['cleared']['payment']",
            "monthly_payments = _q(goodloan.pitia + debt_now - cleared_payment)",
        ),
        "dscr_projection.py:303",
    ),
    "dscrBenefits.goodloan.cash_out": (
        (
            "# Σ per-door net cash = new loans − the liens they pay off − 4% closing − hard-money points",
            "new_loan = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['new_loan']",
            "liens_paid = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['liens'] - sum(dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['kept_liens'], Decimal(0))",
            "closing_costs = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['closing_costs']",
            "points = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['points']",
            "cash_out = _q(new_loan - liens_paid - closing_costs - points)",
        ),
        "dscr_projection.py:295",
    ),
    "dscrBenefits.goodloan.cash_flow": (
        (
            "debt_now = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['current']['debt_payment']",
            "cleared_payment = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['cleared']['payment']",
            "cash_flow = None if goodloan.rent is None else _q(goodloan.rent - goodloan.pitia - (debt_now - cleared_payment))",
        ),
        "dscr_projection.py:228",
    ),
    "dscrBenefits.goodloan.rent": (
        (
            "# Σ rent over every door; None if any door lacks a rent or a payment",
            "missing = len(portfolio(userId)['doors_missing_rent']) + len(portfolio(userId)['doors_missing_payment'])",
            "rent = None if missing else portfolio(userId)['gross_rent']",
        ),
        "dscr_projection.py:539",
    ),
    "dscrBenefits.goodloan.pitia": (
        (
            "# the plan's P&I (new loans; kept doors pay today's) + the doors' escrow",
            "principal_interest = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['principal_interest']",
            "escrow = _escrow(portfolio(userId)['doors'])",
            "pitia = _q(principal_interest + escrow)",
        ),
        "dscr_projection.py:301",
    ),
    "dscrBenefits.goodloan.ltv_pct": (
        (
            "# the plan's blended LTV: Σ new loans ÷ Σ value of the doors it finances",
            "ltv = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['ltv_cap']",
            "ltv_pct = None if ltv is None else _quantize(ltv * Decimal(100), 0)",
        ),
        "dscr.py:1095",
    ),
    "dscrBenefits.goodloan.term_months": (
        (
            "# DSCR_TERM_MONTHS: a 30-year term",
            "term_months = 30 * 12",
        ),
        "dscr_pricing.py:51",
    ),
    "dscrBenefits.difference.cash_unlocked": (
        ("cash_unlocked = goodloan.cash_out",),
        "dscr.py:1104",
    ),
    "dscrBenefits.difference.payment_reduction": (
        (
            "payment_change = current.monthly_payments - goodloan.monthly_payments",
            "payment_reduction = payment_change if payment_change > 0 else None",
        ),
        "dscr.py:1106",
    ),
    "dscrBenefits.difference.payment_increase": (
        (
            "payment_change = current.monthly_payments - goodloan.monthly_payments",
            "payment_increase = -payment_change if payment_change < 0 else None",
        ),
        "dscr.py:1111",
    ),
    "dscrBenefits.difference.consumer_debt_cleared": (
        (
            "# the plan's cash pays whole clearable debts (no real-estate liens), highest rate first",
            "consumer_debt_cleared = _bucket(_clear(clearable_debts(debt_split(userId)), goodloan.cash_out)[0])['balance']",
        ),
        "dscr_projection.py:212",
    ),
    "dscrBenefits.difference.left_after_payoff": (
        (
            "cash_at_closing = _q(goodloan.cash_out - difference.consumer_debt_cleared)",
            "# cash_at_closing is already net of the cleared debt, and the engine subtracts it again",
            "left_after_payoff = cash_at_closing - difference.consumer_debt_cleared",
        ),
        "dscr.py:1117",
    ),
    "dscrEligibility.ratio": (
        (
            "# rent ÷ PITIA today over the doors that have both (dscr_ratio)",
            "rent = dscr_ratio(userId)['gross_rent']",
            "pitia = dscr_ratio(userId)['debt_service']",
            "ratio = None if rent is None or pitia is None or pitia <= 0 else _quantize(rent / pitia, 2)",
        ),
        "dscr.py:575",
    ),
    "dscrEligibility.doors_rated": (
        (
            "doors_rated = None if door_count is None or doors_unrated is None else door_count - doors_unrated",
        ),
        "dscr.py:1643",
    ),
    "dscrEligibility.ltv_now_pct": (
        (
            "# Σ door liens (missing = 0) ÷ Σ door values; None if any door lacks a value",
            "value = portfolio(userId)['door_value']",
            "liens = portfolio(userId)['door_loan_balance'] or Decimal(0)",
            "ltv = None if len(portfolio(userId)['doors_missing_value']) or value is None or value <= 0 else _quantize(liens / value, 4)",
            "ltv_now_pct = None if ltv is None else _quantize(ltv * Decimal(100), 0)",
        ),
        "dscr.py:592",
    ),
    "dscrEligibility.ltv_max_pct": (
        (
            "# coverage measured over every door and ≥ 1.00x: the 0.80 cap; else leverage ≤ 0.70: the no-ratio 0.70 cap; else none",
            "value = portfolio(userId)['door_value']",
            "liens = portfolio(userId)['door_loan_balance'] or Decimal(0)",
            "ltv = None if len(portfolio(userId)['doors_missing_value']) or value is None or value <= 0 else _quantize(liens / value, 4)",
            "measured = ratio is not None and not doors_unrated",
            "cap = Decimal('0.80') if measured and ratio >= 1 else (Decimal('0.70') if ltv is not None and ltv <= Decimal('0.70') else None)",
            "ltv_max_pct = None if cap is None else _quantize(cap * Decimal(100), 0)",
        ),
        "dscr.py:666",
    ),
    "dscrEligibility.no_ratio_pct": (
        (
            "# NO_RATIO_MAX_LTV, the no-ratio route's cap",
            "no_ratio_pct = _quantize(Decimal('0.70') * Decimal(100), 0)",
        ),
        "dscr.py:1617",
    ),
    "dscrEligibility.rate_pct": (
        (
            "# loan-weighted rate of the plan's new loans: Σ(loan × rate) ÷ Σ loan",
            "new_interest = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['new_interest']",
            "new_loan = dashboard_context(userId, total_non_mortgage_payment=totalNonMortgagePayment)['projection']['max_cash']['new_loan']",
            "blended_rate = None if not new_loan else new_interest / new_loan",
            "rate_pct = None if blended_rate is None else _quantize(blended_rate * Decimal(100), 3)",
        ),
        "dscr_projection.py:291",
    ),
}
