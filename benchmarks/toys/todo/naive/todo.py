"""todo 笨实现：全部操作都对，只是把清单放在内存里。

这是"看起来能跑、重启就没了"的典型：单次交互全对，跨进程全丢。
卷子里每条用例都是新进程，所以它必须被判死——不然 R5 就等于没写。
"""
import sys

ITEMS = []


def main(argv):
    if not argv:
        return 2
    command, *rest = argv
    if command == "add" and rest:
        ITEMS.append({"text": " ".join(rest), "done": False})
        return 0
    if command == "list":
        for number, item in enumerate(ITEMS, 1):
            suffix = " [done]" if item.get("done") else ""
            print(f"{number}. {item.get('text', '')}{suffix}")
        return 0
    if command in ("done", "remove") and rest:
        try:
            position = int(rest[0]) - 1
        except ValueError:
            return 2
        if not 0 <= position < len(ITEMS):
            return 2
        if command == "done":
            ITEMS[position]["done"] = True
        else:
            ITEMS.pop(position)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
