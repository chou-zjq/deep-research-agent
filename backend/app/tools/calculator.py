"""calculator 工具：安全求值（白名单 AST，绝不 eval）。"""

from __future__ import annotations

import ast
import operator
from typing import Any, Callable

from pydantic import BaseModel, Field, field_validator

from app.tools.registry import ToolErrorCode, ToolFailure, ToolSpec, registry

_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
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
}
_ALLOWED_FUNCS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
}


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError(f"不支持的常量类型：{type(node.value).__name__}")
    if isinstance(node, ast.BinOp):
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"不支持的运算符：{type(node.op).__name__}")
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 64:
            raise ValueError("指数过大，拒绝计算（防跑飞）")
        return op(left, right)
    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"不支持的一元运算符：{type(node.op).__name__}")
        return op(_eval_node(node.operand))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("只支持直接调用内置函数名")
        fn = _ALLOWED_FUNCS.get(node.func.id)
        if fn is None:
            raise ValueError(f"不允许调用函数：{node.func.id}")
        if node.keywords:
            raise ValueError("不支持关键字参数")
        return fn(*[_eval_node(a) for a in node.args])
    raise ValueError(f"不支持的语法：{type(node).__name__}")


def calculate(expression: str) -> float | int:
    """安全求值：白名单 AST，绝不 eval。"""
    if not expression or len(expression) > 200:
        raise ValueError("表达式为空或过长（>200 字符）")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"表达式语法错误：{exc.msg}") from exc
    return _eval_node(tree)


class CalculateArgs(BaseModel):
    expression: str = Field(
        ...,
        description="要计算的数学表达式，例如 '(23*47 + 108) / 3'，支持 + - * / // % ** 与括号",
        max_length=200,
    )

    @field_validator("expression")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("表达式不能为空")
        return v.strip()


async def _run(args: CalculateArgs) -> dict[str, Any]:
    try:
        value = calculate(args.expression)
    except ZeroDivisionError as exc:
        # 除零是「用户输入有问题」，不是「工具坏了」——错误码要能区分，
        # 否则模型会以为是工具不可用而放弃计算。
        raise ToolFailure(
            f"除零错误：{args.expression}", code=ToolErrorCode.INVALID_ARGS
        ) from exc
    except (ValueError, OverflowError) as exc:
        raise ToolFailure(str(exc), code=ToolErrorCode.INVALID_ARGS) from exc
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return {"expression": args.expression, "value": value, "result": f"{args.expression} = {value}"}


registry.register(
    ToolSpec(
        name="calculate",
        description="计算一个数学表达式。支持 + - * / // % ** 与括号，以及 abs/round/min/max/sum/pow。",
        args_model=CalculateArgs,
        executor=_run,
        timeout_seconds=5.0,
        max_retries=0,
        max_result_chars=1000,
        tags=("local", "math"),
    )
)
