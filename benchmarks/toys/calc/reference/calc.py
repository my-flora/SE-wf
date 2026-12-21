"""calc 参考实现：Decimal 保证 R4/R5 的格式，退出码按 R6/R7 给。"""
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SIX = Decimal("0.000001")


def render(value):
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "0E-6") else text


def emit(value):
    print(render(value))
    return 0


def main(argv):
    if len(argv) != 3:
        print("用法：calc.py add|sub|mul|div 数字 数字", file=sys.stderr)
        return 2
    op, left, right = argv
    try:
        a, b = Decimal(left), Decimal(right)
    except (InvalidOperation, ValueError):
        print("参数不是数字", file=sys.stderr)
        return 2
    if op == "add":
        return emit(a + b)
    if op == "sub":
        return emit(a - b)
    if op == "mul":
        return emit(a * b)
    if op == "div":
        if b == 0:
            print("除数为零")
            return 2
        return emit((a / b).quantize(SIX, ROUND_HALF_UP))
    print("不支持的运算", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
