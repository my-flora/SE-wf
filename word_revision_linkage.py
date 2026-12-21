"""Reviewable downstream edits for the AI 学件 Word capability."""
import re

import design_spec
from workflow_revision import difference

WORD_CASES = (
    ("word-upload", "上传 .docx 后读取原件并比对字节"),
    ("word-parse", "解析 .docx 并核对指定段落的原文"),
    ("word-citation", "按引用位置回查原文，定位错误时重建引用并复测"),
)

TASK_CHANGES = (
    ("资料上传", "验证文本型 .docx 的上传和原件读取；继承课程隔离和现有的拒绝条件。"),
    ("课件解析", "为 .docx 保留可回查原文的段落位置；PDF 与 PPT 沿用原有定位方式。"),
    ("引用跳转", "Word 引用携带段落定位并回查原文；无法定位时显示现有降级提示。"),
    ("问答引用", "Word 引用携带段落定位并回查原文；无法定位时显示现有降级提示。"),
    ("端到端测试", "添加 Word 上传、解析和引用回查的定向验收，复用同一份 .docx。"),
)


def preview(before, after, design, tasks, previous_cases):
    diff = difference(before, after)
    if not any(re.search(r"\b(?:word|docx)\b", line, re.I)
               for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")):
        return None
    baseline = (design or {}).get("markdown", "")
    base = baseline or design_spec.template(after, product="AI 学件")
    rule = ("## Word 资料支持联动\n\n"
            "- 上传接口接收文本型 .docx，并使用现有的课程归档及拒绝规则。\n"
            "- 解析保存文档原文与可回查的位置。引用失败时保留现有的降级提示。\n"
            "- 验收使用同一份 .docx，核对原件、解析内容和引用回查。")
    markdown = base.rstrip() + "\n\n" + rule if rule not in base else base
    changes = []
    for task in tasks:
        note = next((note for pattern, note in TASK_CHANGES if pattern in task.get("title", "")), None)
        if not note:
            continue
        original = task.get("description") or ""
        updated = original if note in original else "\n".join(filter(None, [original, note]))
        changes.append({"id": task["task_id"], "title": task["title"], "before": original, "after": updated,
                        "diff": difference(original, updated)})
    cases = dict(previous_cases)
    cases.update(WORD_CASES)
    case_text = lambda values: "\n".join(f"{key} · {title}" for key, title in values.items())
    return {
        "design_before": baseline, "design_after": markdown, "design_diff": difference(baseline, markdown),
        "tasks": changes, "cases": cases, "test_ids": [key for key, _ in WORD_CASES],
        "test_diff": difference(case_text(previous_cases), case_text(cases)),
    }
