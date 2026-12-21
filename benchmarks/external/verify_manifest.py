"""题库内容指纹校验（锁 sha 的另一半）。

`PROVENANCE.md` 里的 commit sha 说明"数据从哪来"，说明不了"手里这份还是不是那一份"。
上游可以 force-push、我们自己也可能顺手改一个卷子让它变绿——两种都会让分数失去意义。
所以这里存一份 sha256 清单，逐个比对。

用法：

    py -3 benchmarks/external/verify_manifest.py            # 比对，任何不一致退出码 1
    py -3 benchmarks/external/verify_manifest.py --write     # 重新生成清单（**故意改题时才用**）

`--write` 不是"修一下"，是"宣布这套数据从此是新的一份"：改完要在 `docs/评测基线.txt`
里写清为什么改、改完对历史分数意味着什么。悄悄重写清单等于把判据换掉还留着旧分数。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "MANIFEST.sha256"
# 清单自己不能进清单（自指哈希不存在），缓存目录也不该进
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".behave"}
SKIP_NAMES = {MANIFEST.name}


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def walk():
    """把 `benchmarks/external/` 下的数据文件按相对路径排好返回。"""
    for path in sorted(HERE.rglob("*")):
        if path.is_dir():
            continue
        if SKIP_DIRS & set(part for part in path.relative_to(HERE).parts):
            continue
        if path.name in SKIP_NAMES or path.name.endswith(".pyc"):
            continue
        yield path.relative_to(HERE).as_posix(), path


def write():
    lines = ["%s  %s" % (digest(path), rel) for rel, path in walk()]
    MANIFEST.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("已写清单：%s（%d 个文件）" % (MANIFEST, len(lines)))
    return 0


def verify():
    if not MANIFEST.exists():
        print("没有清单：%s。先跑 --write 生成一份。" % MANIFEST)
        return 2
    expected = {}
    for raw in MANIFEST.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        sha, _, rel = raw.partition("  ")
        if rel:
            expected[rel] = sha
    actual = {rel: digest(path) for rel, path in walk()}

    changed = sorted(rel for rel in set(expected) & set(actual) if expected[rel] != actual[rel])
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))

    for rel in changed:
        print("被改动：%s" % rel)
    for rel in missing:
        print("丢了：  %s" % rel)
    for rel in extra:
        print("多出来：%s" % rel)

    if changed or missing or extra:
        print("\n结论：不一致（改动 %d ｜ 丢失 %d ｜ 多出 %d）。" % (len(changed), len(missing), len(extra)))
        print("若这次改动是**故意**的，跑 --write 重写清单，并在 docs/评测基线.txt 记一笔；")
        print("若不是故意的，说明卷子被动过——用改动前的分数没有意义。")
        return 1
    print("结论：%d 个文件全部一致（commit sha 见两个 PROVENANCE.md）。" % len(actual))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="题库内容指纹校验")
    parser.add_argument("--write", action="store_true", help="重新生成 MANIFEST.sha256")
    args = parser.parse_args(argv)
    return write() if args.write else verify()


if __name__ == "__main__":
    sys.exit(main())
