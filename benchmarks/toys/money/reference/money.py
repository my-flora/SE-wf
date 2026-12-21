"""money 参考实现：Decimal + ROUND_HALF_UP，固定保留 N 位。"""
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def main(argv):
    if len(argv) != 2:
        return 2
    raw, digits = argv
    try:
        value = Decimal(raw)
        places = int(digits)
    except (InvalidOperation, ValueError):
        return 2
    if places < 0:
        return 2
    quantum = Decimal(1).scaleb(-places)
    print(format(value.quantize(quantum, ROUND_HALF_UP), "f"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
