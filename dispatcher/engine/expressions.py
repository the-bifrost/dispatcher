"""Avaliador seguro de expressões baseado em AST para o TransformNode."""

import ast
import operator
from collections.abc import Callable
from typing import Any

MAX_EXPRESSION_LENGTH = 512
MAX_EXPONENT = 100


class ExpressionError(ValueError):
    """Erro lançado quando uma expressão é inválida, insegura ou falha na avaliação."""


_BINARY_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

_COMPARE_OPS: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

_SAFE_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "round": round,
    "abs": abs,
    "min": min,
    "max": max,
    "int": int,
    "float": float,
}


def _validate_node(node: ast.AST) -> None:
    """Valida recursivamente que todos os nós AST pertencem à whitelist segura."""
    if isinstance(node, ast.Expression):
        _validate_node(node.body)
        return

    if isinstance(node, ast.Constant):
        if not isinstance(node.value, int | float | str | bool | type(None)):
            raise ExpressionError(f"Tipo de constante não permitido: {type(node.value).__name__}")
        return

    if isinstance(node, ast.Name):
        if node.id.startswith("_"):
            raise ExpressionError(f"Identificador não permitido: '{node.id}'")
        return

    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BINARY_OPS:
            raise ExpressionError(f"Operador binário não permitido: {type(node.op).__name__}")
        _validate_node(node.left)
        _validate_node(node.right)
        return

    if isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY_OPS:
            raise ExpressionError(f"Operador unário não permitido: {type(node.op).__name__}")
        _validate_node(node.operand)
        return

    if isinstance(node, ast.BoolOp):
        if not isinstance(node.op, ast.And | ast.Or):
            raise ExpressionError(f"Operador booleano não permitido: {type(node.op).__name__}")
        for value in node.values:
            _validate_node(value)
        return

    if isinstance(node, ast.Compare):
        _validate_node(node.left)
        for op in node.ops:
            if type(op) not in _COMPARE_OPS:
                raise ExpressionError(f"Comparador não permitido: {type(op).__name__}")
        for comparator in node.comparators:
            _validate_node(comparator)
        return

    if isinstance(node, ast.IfExp):
        _validate_node(node.test)
        _validate_node(node.body)
        _validate_node(node.orelse)
        return

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCTIONS:
            raise ExpressionError("Apenas chamadas às funções seguras permitidas são aceitas")
        if node.keywords:
            raise ExpressionError("Argumentos nomeados não são suportados em expressões")
        for arg in node.args:
            _validate_node(arg)
        return

    raise ExpressionError(f"Construção AST não permitida: {type(node).__name__}")


def validate_expression(expr: str) -> ast.Expression:
    """Faz o parse e valida estaticamente uma expressão segura."""
    if not isinstance(expr, str) or not expr.strip():
        raise ExpressionError("Expressão deve ser uma string não vazia")

    if len(expr) > MAX_EXPRESSION_LENGTH:
        raise ExpressionError(
            f"Expressão excede o tamanho máximo permitido ({MAX_EXPRESSION_LENGTH} caracteres)"
        )

    try:
        parsed = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"Erro de sintaxe na expressão: {exc.msg}") from exc

    _validate_node(parsed)
    return parsed


def _eval_node(node: ast.AST, variables: dict[str, Any]) -> Any:
    """Avalia um nó AST já validado contra o dicionário de variáveis fornecido."""
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, variables)

    if isinstance(node, ast.Constant):
        return node.value

    if isinstance(node, ast.Name):
        if node.id not in variables:
            raise ExpressionError(f"Variável não encontrada no payload: '{node.id}'")
        return variables[node.id]

    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, variables)
        right = _eval_node(node.right, variables)
        if isinstance(node.op, ast.Pow):
            if not isinstance(right, int | float) or isinstance(right, bool):
                raise ExpressionError("Expoente inválido na operação de potência")
            if abs(right) > MAX_EXPONENT:
                raise ExpressionError(f"Expoente excede o limite seguro (|exp| <= {MAX_EXPONENT})")
        op_func = _BINARY_OPS[type(node.op)]
        try:
            return op_func(left, right)
        except (TypeError, ZeroDivisionError, ValueError, OverflowError) as exc:
            raise ExpressionError(f"Erro ao avaliar operação binária: {exc}") from exc

    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, variables)
        unary_func = _UNARY_OPS[type(node.op)]
        try:
            return unary_func(operand)
        except TypeError as exc:
            raise ExpressionError(f"Erro ao avaliar operação unária: {exc}") from exc

    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for value_node in node.values:
                result = _eval_node(value_node, variables)
                if not result:
                    return result
            return result
        result = False
        for value_node in node.values:
            result = _eval_node(value_node, variables)
            if result:
                return result
        return result

    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, variables)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_node(comparator, variables)
            try:
                matched = _COMPARE_OPS[type(op)](left, right)
            except TypeError as exc:
                raise ExpressionError(f"Comparação inválida: {exc}") from exc
            if not matched:
                return False
            left = right
        return True

    if isinstance(node, ast.IfExp):
        condition = _eval_node(node.test, variables)
        branch = node.body if condition else node.orelse
        return _eval_node(branch, variables)

    if isinstance(node, ast.Call):
        assert isinstance(node.func, ast.Name)
        func = _SAFE_FUNCTIONS[node.func.id]
        args = [_eval_node(arg, variables) for arg in node.args]
        try:
            return func(*args)
        except (TypeError, ValueError) as exc:
            raise ExpressionError(f"Erro ao chamar '{node.func.id}': {exc}") from exc

    raise ExpressionError(f"Construção AST não suportada: {type(node).__name__}")


def evaluate_expression(expr: str, variables: dict[str, Any]) -> Any:
    """Valida e avalia uma expressão segura sobre um dicionário de variáveis."""
    parsed = validate_expression(expr)
    return _eval_node(parsed, variables)
