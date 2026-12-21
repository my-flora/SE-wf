"""todo 参考实现：状态落在脚本同目录的 todo.json。"""
import json
import sys
from pathlib import Path

STORE = Path(__file__).with_name("todo.json")


def load():
    try:
        data = json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def save(items):
    STORE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")


def index_of(raw, items):
    try:
        number = int(raw)
    except (TypeError, ValueError):
        return None
    return number - 1 if 1 <= number <= len(items) else None


def main(argv):
    if not argv:
        return 2
    command, *rest = argv
    items = load()
    if command == "add" and rest:
        items.append({"text": " ".join(rest), "done": False})
        save(items)
        return 0
    if command == "list":
        for number, item in enumerate(items, 1):
            suffix = " [done]" if item.get("done") else ""
            print(f"{number}. {item.get('text', '')}{suffix}")
        return 0
    if command in ("done", "remove") and rest:
        position = index_of(rest[0], items)
        if position is None:
            return 2
        if command == "done":
            items[position]["done"] = True
        else:
            items.pop(position)
        save(items)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
