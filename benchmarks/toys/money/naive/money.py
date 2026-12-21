"""money 笨实现：float + 内置 round()。

看起来完全满足需求（"四舍五入到 2 位"），实际是二进制舍入：
round(2.675, 2) = 2.67，round(1.005, 2) = 1.0。必须被卷子判死。
"""
import sys


def main(argv):
    if len(argv) != 2:
        return 2
    raw, digits = argv
    try:
        value = float(raw)
        places = int(digits)
    except ValueError:
        return 2
    if places < 0:
        return 2
    print(round(value, places))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
