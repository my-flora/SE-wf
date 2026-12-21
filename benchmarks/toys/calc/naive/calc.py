"""calc 笨实现：float + 固定 6 位小数。

这不是"随便写个错的"，而是模型最常交上来的那一版：功能都对，格式全错。
它必须被卷子判死，否则说明卷子只测了"能不能算"。
"""
import sys


def main(argv):
    if len(argv) != 3:
        return 2
    op, left, right = argv
    try:
        a, b = float(left), float(right)
    except ValueError:
        return 2
    if op == "add":
        print(a + b)
    elif op == "sub":
        print(a - b)
    elif op == "mul":
        print(a * b)
    elif op == "div":
        if b == 0:
            print("除数为零")
            return 2
        print(f"{a / b:.6f}")
    else:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
