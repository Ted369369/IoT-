"""A small, safe expression language for alert rules.

Rules are authored as readable Python-ish expressions::

    temp > 30 and humidity > 70
    avg(co2, 300) > 1000
    delta(pressure, 600) < -1.5 or not online
    abs(vibration - 0.5) > 0.25 and age(vibration) < 60

Evaluation never touches :func:`eval`.  The source is parsed with :mod:`ast`
and walked by an interpreter that only understands a fixed node whitelist, so a
malicious rule cannot reach attributes, imports, comprehensions or builtins.

Bare identifiers resolve to the device's most recent value for that metric.
Window functions take a metric identifier and a lookback in seconds.
"""

from __future__ import annotations

import ast
import math
from typing import Any, Callable, Dict, List, Optional, Set


class ExpressionError(ValueError):
    """Raised when an expression is malformed or uses a forbidden construct."""


# --- function catalogue ----------------------------------------------------

#: name -> (arity, takes_metric_identifier, human description)
WINDOW_FUNCTIONS: Dict[str, str] = {
    "avg": "avg(metric, seconds) -- mean over a trailing window",
    "min": "min(metric, seconds) -- minimum over a trailing window",
    "max": "max(metric, seconds) -- maximum over a trailing window",
    "count": "count(metric, seconds) -- number of samples in a window",
    "delta": "delta(metric, seconds) -- last value minus first value in a window",
}

METRIC_FUNCTIONS: Dict[str, str] = {
    "age": "age(metric) -- seconds since the metric was last reported",
    "defined": "defined(metric) -- true when the metric has a current value",
}

SCALAR_FUNCTIONS: Dict[str, Callable[..., float]] = {
    "abs": lambda x: abs(float(x)),
    "round": lambda x, digits=0: round(float(x), int(digits)),
    "floor": lambda x: float(math.floor(float(x))),
    "ceil": lambda x: float(math.ceil(float(x))),
    "sqrt": lambda x: math.sqrt(float(x)),
    "clamp": lambda x, lo, hi: max(float(lo), min(float(hi), float(x))),
}

SCALAR_DOCS: Dict[str, str] = {
    "abs": "abs(x)",
    "round": "round(x, digits=0)",
    "floor": "floor(x)",
    "ceil": "ceil(x)",
    "sqrt": "sqrt(x)",
    "clamp": "clamp(x, lo, hi)",
}

#: Identifiers that are not metrics -- resolved from device state instead.
RESERVED_NAMES = {"online", "true", "false", "True", "False", "none", "None"}


def describe_functions() -> Dict[str, List[str]]:
    """Machine-readable help, surfaced by the API for the rule editor."""

    return {
        "window": list(WINDOW_FUNCTIONS.values()),
        "metric": list(METRIC_FUNCTIONS.values()),
        "scalar": list(SCALAR_DOCS.values()),
    }


class EvaluationContext:
    """Supplies metric values to a compiled expression.

    The default implementation is backed by a plain dict, which makes the rules
    engine trivial to unit-test.  :class:`aether.rules.engine.RuleEngine` passes
    a storage-backed subclass instead.
    """

    def __init__(
        self,
        values: Optional[Dict[str, float]] = None,
        ages: Optional[Dict[str, float]] = None,
        online: bool = True,
        now_ms_value: Optional[int] = None,
    ):
        self._values = dict(values or {})
        self._ages = dict(ages or {})
        self.online = online
        self.now_ms_value = now_ms_value

    def metric(self, name: str) -> Optional[float]:
        value = self._values.get(name)
        return None if value is None else float(value)

    def age(self, name: str) -> Optional[float]:
        return self._ages.get(name)

    def aggregate(self, func: str, metric: str, seconds: float) -> Optional[float]:
        """Fallback window support: dict contexts only know the current value."""

        if func == "count":
            return 1.0 if self.metric(metric) is not None else 0.0
        if func == "delta":
            return 0.0 if self.metric(metric) is not None else None
        return self.metric(metric)


class _Interpreter(ast.NodeVisitor):
    """Walks the whitelisted AST against a context."""

    def __init__(self, context: EvaluationContext):
        self.ctx = context

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _metric_name(node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        raise ExpressionError("expected a metric name, got {0}".format(type(node).__name__))

    def _number(self, node: ast.AST) -> float:
        value = self.visit(node)
        if value is None:
            raise ExpressionError("expected a number, got no value")
        return float(value)

    # -- nodes --------------------------------------------------------------

    def visit_Expression(self, node: ast.Expression) -> Any:
        return self.visit(node.body)

    def visit_Constant(self, node: ast.Constant) -> Any:
        if isinstance(node.value, (int, float, bool, str)) or node.value is None:
            return node.value
        raise ExpressionError("unsupported literal")

    def visit_Name(self, node: ast.Name) -> Any:
        name = node.id
        if name in ("true", "True"):
            return True
        if name in ("false", "False"):
            return False
        if name in ("none", "None"):
            return None
        if name == "online":
            return bool(self.ctx.online)
        return self.ctx.metric(name)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> Any:
        if isinstance(node.op, ast.Not):
            return not _truthy(self.visit(node.operand))
        if isinstance(node.op, ast.USub):
            return -self._number(node.operand)
        if isinstance(node.op, ast.UAdd):
            return self._number(node.operand)
        raise ExpressionError("unsupported unary operator")

    def visit_BoolOp(self, node: ast.BoolOp) -> Any:
        if isinstance(node.op, ast.And):
            for value in node.values:
                if not _truthy(self.visit(value)):
                    return False
            return True
        for value in node.values:
            if _truthy(self.visit(value)):
                return True
        return False

    def visit_BinOp(self, node: ast.BinOp) -> Any:
        left = self.visit(node.left)
        right = self.visit(node.right)
        if left is None or right is None:
            return None
        left = float(left)
        right = float(right)
        op = node.op
        if isinstance(op, ast.Add):
            return left + right
        if isinstance(op, ast.Sub):
            return left - right
        if isinstance(op, ast.Mult):
            return left * right
        if isinstance(op, ast.Div):
            return None if right == 0 else left / right
        if isinstance(op, ast.Mod):
            return None if right == 0 else math.fmod(left, right)
        if isinstance(op, ast.Pow):
            if abs(right) > 32:  # keep a runaway rule from burning CPU
                raise ExpressionError("exponent out of range")
            return left ** right
        raise ExpressionError("unsupported binary operator")

    def visit_Compare(self, node: ast.Compare) -> Any:
        left = self.visit(node.left)
        for op, comparator_node in zip(node.ops, node.comparators):
            right = self.visit(comparator_node)
            if isinstance(op, ast.Eq):
                result = left == right
            elif isinstance(op, ast.NotEq):
                result = left != right
            else:
                if left is None or right is None:
                    return False  # missing data never satisfies an ordering test
                lf, rf = float(left), float(right)
                if isinstance(op, ast.Lt):
                    result = lf < rf
                elif isinstance(op, ast.LtE):
                    result = lf <= rf
                elif isinstance(op, ast.Gt):
                    result = lf > rf
                elif isinstance(op, ast.GtE):
                    result = lf >= rf
                else:
                    raise ExpressionError("unsupported comparison operator")
            if not result:
                return False
            left = right
        return True

    def visit_IfExp(self, node: ast.IfExp) -> Any:
        return self.visit(node.body) if _truthy(self.visit(node.test)) else self.visit(node.orelse)

    def visit_Call(self, node: ast.Call) -> Any:
        if not isinstance(node.func, ast.Name):
            raise ExpressionError("only direct function calls are allowed")
        if node.keywords:
            raise ExpressionError("keyword arguments are not supported")
        name = node.func.id

        if name in WINDOW_FUNCTIONS:
            if len(node.args) != 2:
                raise ExpressionError("{0}() takes (metric, seconds)".format(name))
            metric = self._metric_name(node.args[0])
            seconds = self._number(node.args[1])
            if seconds <= 0:
                raise ExpressionError("{0}() window must be positive".format(name))
            return self.ctx.aggregate(name, metric, seconds)

        if name in METRIC_FUNCTIONS:
            if len(node.args) != 1:
                raise ExpressionError("{0}() takes (metric)".format(name))
            metric = self._metric_name(node.args[0])
            if name == "age":
                return self.ctx.age(metric)
            return self.ctx.metric(metric) is not None

        if name in SCALAR_FUNCTIONS:
            args = [self.visit(arg) for arg in node.args]
            if any(arg is None for arg in args):
                return None
            try:
                return SCALAR_FUNCTIONS[name](*args)
            except TypeError as exc:
                raise ExpressionError("bad arguments to {0}(): {1}".format(name, exc)) from exc
            except ValueError as exc:
                raise ExpressionError("{0}(): {1}".format(name, exc)) from exc

        raise ExpressionError("unknown function: {0}".format(name))

    def generic_visit(self, node: ast.AST) -> Any:
        raise ExpressionError("unsupported syntax: {0}".format(type(node).__name__))


def _truthy(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)


_ALLOWED_NODES = (
    ast.Expression,
    ast.BoolOp,
    ast.BinOp,
    ast.UnaryOp,
    ast.Compare,
    ast.Call,
    ast.Name,
    ast.Constant,
    ast.IfExp,
    ast.Load,
    ast.And,
    ast.Or,
    ast.Not,
    ast.USub,
    ast.UAdd,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.Mod,
    ast.Pow,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
)


class CompiledExpression:
    """A validated expression, reusable across evaluations."""

    __slots__ = ("source", "tree", "metrics")

    def __init__(self, source: str, tree: ast.Expression, metrics: Set[str]):
        self.source = source
        self.tree = tree
        self.metrics = metrics

    def evaluate(self, context: EvaluationContext) -> Any:
        return _Interpreter(context).visit(self.tree)

    def matches(self, context: EvaluationContext) -> bool:
        return _truthy(self.evaluate(context))

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "CompiledExpression({0!r})".format(self.source)


def _collect_metrics(tree: ast.Expression) -> Set[str]:
    metrics: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id
            if fname in WINDOW_FUNCTIONS or fname in METRIC_FUNCTIONS:
                if node.args and isinstance(node.args[0], ast.Name):
                    metrics.add(node.args[0].id)
                continue
        if isinstance(node, ast.Name) and node.id not in RESERVED_NAMES:
            is_callee = False
            for parent in ast.walk(tree):
                if isinstance(parent, ast.Call) and parent.func is node:
                    is_callee = True
                    break
            if not is_callee:
                metrics.add(node.id)
    known = set(WINDOW_FUNCTIONS) | set(METRIC_FUNCTIONS) | set(SCALAR_FUNCTIONS)
    return {m for m in metrics if m not in known}


def compile_expression(source: str) -> CompiledExpression:
    """Parse and validate ``source``, raising :class:`ExpressionError` on abuse."""

    if not isinstance(source, str) or not source.strip():
        raise ExpressionError("expression is empty")
    if len(source) > 2000:
        raise ExpressionError("expression is too long")
    try:
        tree = ast.parse(source.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError("syntax error: {0}".format(exc.msg)) from exc

    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise ExpressionError("unsupported syntax: {0}".format(type(node).__name__))

    compiled = CompiledExpression(source.strip(), tree, _collect_metrics(tree))
    # Smoke-test against an empty context so structural errors (unknown
    # functions, bad arity) surface at save time rather than at 3 a.m.
    compiled.evaluate(EvaluationContext())
    return compiled
