"""The rule expression language -- semantics and its security boundary."""

from __future__ import annotations

import pytest

from aether.rules.expressions import (
    EvaluationContext,
    ExpressionError,
    compile_expression,
    describe_functions,
)


def ctx(**values) -> EvaluationContext:
    online = values.pop("_online", True)
    ages = values.pop("_ages", None)
    return EvaluationContext(values=values, ages=ages, online=online)


class TestBasics:
    def test_comparison(self):
        expr = compile_expression("temp > 30")
        assert expr.matches(ctx(temp=31)) is True
        assert expr.matches(ctx(temp=29)) is False

    def test_boolean_composition(self):
        expr = compile_expression("temp > 30 and humidity > 70")
        assert expr.matches(ctx(temp=31, humidity=71)) is True
        assert expr.matches(ctx(temp=31, humidity=50)) is False

    def test_or_and_not(self):
        expr = compile_expression("not online or temp > 40")
        assert expr.matches(ctx(temp=20, _online=False)) is True
        assert expr.matches(ctx(temp=41, _online=True)) is True
        assert expr.matches(ctx(temp=20, _online=True)) is False

    def test_arithmetic(self):
        expr = compile_expression("(temp - 20) * 2 > 10")
        assert expr.matches(ctx(temp=26)) is True
        assert expr.matches(ctx(temp=24)) is False

    def test_chained_comparison(self):
        expr = compile_expression("10 < temp < 30")
        assert expr.matches(ctx(temp=20)) is True
        assert expr.matches(ctx(temp=35)) is False

    def test_conditional_expression(self):
        expr = compile_expression("(temp if online else 0) > 25")
        assert expr.matches(ctx(temp=30, _online=True)) is True
        assert expr.matches(ctx(temp=30, _online=False)) is False


class TestMissingData:
    def test_ordering_against_a_missing_metric_is_false(self):
        expr = compile_expression("temp > 30")
        assert expr.matches(ctx()) is False

    def test_missing_metric_never_fires_a_low_threshold_either(self):
        # The dangerous case: `temp < 5` must not fire just because temp is absent.
        expr = compile_expression("temp < 5")
        assert expr.matches(ctx()) is False

    def test_defined_reports_presence(self):
        expr = compile_expression("defined(temp)")
        assert expr.matches(ctx(temp=1)) is True
        assert expr.matches(ctx()) is False

    def test_division_by_zero_yields_no_value(self):
        assert compile_expression("temp / zero > 1").matches(ctx(temp=5, zero=0)) is False


class TestFunctions:
    def test_scalar_helpers(self):
        assert compile_expression("abs(temp - 25) > 3").matches(ctx(temp=21)) is True
        assert compile_expression("round(temp, 0) == 22").matches(ctx(temp=21.6)) is True
        assert compile_expression("clamp(temp, 0, 10) == 10").matches(ctx(temp=99)) is True

    def test_age_uses_the_context(self):
        expr = compile_expression("age(temp) > 60")
        assert expr.matches(EvaluationContext(values={"temp": 1}, ages={"temp": 120})) is True
        assert expr.matches(EvaluationContext(values={"temp": 1}, ages={"temp": 30})) is False

    def test_window_functions_delegate_to_the_context(self):
        calls = []

        class Recording(EvaluationContext):
            def aggregate(self, func, metric, seconds):
                calls.append((func, metric, seconds))
                return 1500.0

        assert compile_expression("avg(co2, 300) > 1200").matches(Recording()) is True
        assert calls == [("avg", "co2", 300.0)]

    def test_window_needs_a_positive_span(self):
        with pytest.raises(ExpressionError):
            compile_expression("avg(co2, 0) > 1")

    def test_window_arity_is_checked_at_compile_time(self):
        with pytest.raises(ExpressionError):
            compile_expression("avg(co2) > 1")


class TestSecurity:
    @pytest.mark.parametrize(
        "source",
        [
            "__import__('os').system('echo pwned')",
            "open('secret.txt').read()",
            "temp.__class__.__mro__",
            "[x for x in range(10)]",
            "lambda: 1",
            "{'a': 1}",
            "temp = 5",
            "print('hi')",
            "exec('x=1')",
            "().__class__",
        ],
    )
    def test_dangerous_constructs_are_rejected(self, source):
        with pytest.raises(ExpressionError):
            compile_expression(source)

    def test_unknown_functions_are_rejected(self):
        with pytest.raises(ExpressionError):
            compile_expression("evil(temp) > 1")

    def test_runaway_exponents_are_rejected(self):
        with pytest.raises(ExpressionError):
            compile_expression("temp ** 999").evaluate(ctx(temp=10))

    @pytest.mark.parametrize("source", ["", "   ", "temp >"])
    def test_malformed_sources_are_rejected(self, source):
        with pytest.raises(ExpressionError):
            compile_expression(source)

    def test_overlong_sources_are_rejected(self):
        with pytest.raises(ExpressionError):
            compile_expression("temp > 1 and " * 400 + "temp > 1")


class TestIntrospection:
    def test_metric_collection(self):
        expr = compile_expression("temp > 30 and avg(co2, 300) > 1000 and not online")
        assert expr.metrics == {"temp", "co2"}

    def test_function_catalogue_is_documented(self):
        catalogue = describe_functions()
        assert {"window", "metric", "scalar"} <= set(catalogue)
        assert any("avg(" in line for line in catalogue["window"])
