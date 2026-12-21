# 需求：待办清单 todo

## 目标

单文件命令行工具 `todo.py`，管理一份可以跨进程保留的待办清单。

## 功能需求

- R1 `python todo.py add <内容>`：追加一条待办，退出码 0
- R2 `python todo.py list`：每行打印 `<序号>. <内容>`，序号从 1 开始连续
- R3 `python todo.py done <序号>`：把该条标记为完成；`list` 时该行在内容后追加 ` [done]`
- R4 `python todo.py remove <序号>`：删除该条，剩余条目序号重新连续
- R5 数据必须保存在**脚本同目录的 `todo.json`** 里，进程退出后仍在（每次调用都是新进程）
- R6 序号越界或不是数字：退出码 2
- R7 清单为空时 `list` 不打印任何内容，退出码 0

## 验收条件

- `add 买牛奶` 之后 `list`，输出包含 `1. 买牛奶`
- `done 1` 之后 `list`，输出包含 `[done]`
- `add 甲`、`add 乙`、`remove 1` 之后 `list`，输出只剩 `1. 乙`
- `done 99` 退出码为 2

## 约束

- 只允许编辑 `todo.py`
- 不引入第三方依赖
