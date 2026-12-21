"""预览、Markdown 和 Word 共用同一份检查快照，正文导出仍由 spec_document 负责。"""
from base64 import b64encode
from collections import Counter
from html import escape
import re

from spec_document import package_document, paragraph

TITLE = "需求规格质量检查报告"
TYPES = {"functional": "功能需求", "non_functional": "非功能需求", "interface": "接口需求",
         "data": "数据需求", "other": "其他需求", "constraint": "约束", "acceptance": "验收标准"}
PRIORITIES = {"P0": "P0 核心需求", "P1": "P1 重要需求", "P2": "P2 一般需求"}
STATUS = {"ok": "通过", "warning": "建议优化", "error": "未通过", "skipped": "未执行", "legacy": "旧版兼容"}
STATUS["risk"] = "存在变更风险"
STATUS["pending"] = "待确认"
SEVERITY = {"error": "阻断", "warning": "建议", "risk": "风险提醒", "pending": "待确认"}


def table(headers, rows, **extra):
    return dict(headers=headers, rows=[[str(v) for v in row] for row in rows], **extra)


def distribution(name, counts, labels):
    total = sum(counts.values())
    keys = list(labels) + [k for k in counts if k not in labels]
    rows = [[labels.get(k, k), counts.get(k, 0), f"{counts.get(k, 0)/total:.1%}" if total else "—"]
            for k in keys]
    rows.append(["合计", total, "100%" if total else "—"])
    return table([name, "数量", "占比"], rows, chart=True)


def risk_blocks(r):
    if not r["comparison_available"]:
        return [dict(text="变更风险检查未执行，缺少可比较的保存版本。")]
    baseline = r["baseline"]
    summary = r["change_summary"]
    a, b = summary["before"], summary["current"]
    rows = []

    def add(label, x, y):
        rows.append([label, x, y, f"{y-x:+d}" if x != y else "—"])

    add("功能模块", a["modules"], b["modules"])
    add("需求总数", a["total"], b["total"])
    for group, labels in (("types", TYPES), ("priorities", PRIORITIES)):
        for key, name in labels.items():
            add(name, a[group].get(key, 0), b[group].get(key, 0))
    blocks = [dict(text=f'比较基准为{baseline["source"]} · {baseline["version"]}，确认删除 {summary["removed"]} 条需求。'),
              table(["变化项目", "基准版本", "当前版本", "变化量"], rows)]
    if not r["risks"]:
        blocks.append(dict(text="未发现需求删除风险。"))
    for risk in r["risks"]:
        blocks.append(table(["原编号", "优先级", "所属模块", "原文"],
                            [[i["id"] or "无稳定编号", i["priority"], i["module"], i["original"]]
                             for i in risk["items"]],
                            heading=f'{risk["rule_id"]} · {risk["level"]} · {risk["reason"]}'))
        blocks.append(dict(text=risk["advice"]))
    blocks.append(dict(text="整模块删除合并为一项风险，规则明细同时列出涉及的需求。风险仅供复核，不影响保存和审批。"))
    return blocks


def build_report(report):
    r = report
    meta, stats = r["metadata"], r["statistics"]
    overview = table(["章节完整度", "需求总数", "阻断问题", "优化建议", "变更风险"],
                     [[f'{r["complete"]}/9（{r["complete"]/9:.0%}）' if not r["legacy"] else "旧版免检",
                       r["total"], r["errors"], r["warnings"],
                       r["risk_count"] if r["comparison_available"] else "未执行"]], cards=True)
    chapters = table(["编号", "章节名称", "内容完整性", "问题数", "检查结果"], [
        [f"{n:02d}", c["name"], c["integrity"], c["issue_count"],
         "旧版兼容" if r["legacy"] and not c["issue_count"] else STATUS[c["status"]]]
        for n, c in enumerate(r["chapters"], 1)])
    rules = table(["编号", "检查规则", "严重程度", "问题数", "结果"], [
        [q["rule_id"], q["name"], SEVERITY[q["level"]], q["count"] if q["status"] != "skipped" else "—",
         STATUS[q["status"]]] for q in r["rule_results"]])
    details = []
    seq = Counter()
    for index, item in sorted(enumerate(r["issues"]), key=lambda pair: pair[1]["level"]):
        level = item["level"]
        seq[level] += 1
        code = "ERROR" if level == "error" else "WARN"
        title = f'{SEVERITY[level]} {code}-{seq[level]:03d} · {item["rule_id"]}'
        location = item["chapter"] or "全文"
        if item["line"]:
            location += f' · 第 {item["line"]} 行'
        details.append(table(["问题位置", location], [
            ["需求编号", item["req_id"] or "—"], ["问题原文", item["original_text"] or "无对应原文"],
            ["问题原因", item["reason"]], ["修改建议", item["advice"]]],
            heading=title, issue=index, level=level))
    if not details:
        details.append({"text": "本次已执行的规则未发现阻断问题或优化建议。"})
    coverage = r["coverage"]
    if not coverage["available"]:
        progress = "未执行"
        trace = [dict(text="需求关联检查未执行，缺少可验证的原始需求。")]
    else:
        progress = f'{coverage["progress"]:g}%' if coverage["total"] else "暂无可统计需求"
        matrix = []
        for row in coverage["rows"]:
            links = [rid + ("（失效）" if rid in row["missing"] else "（待复核）" if rid in row["changed"] else "")
                     for rid in row["ids"]]
            method = "人工确认" if row["manual"] else "自动分类" if row["status"] == "无需关联" else (
                "自动匹配" if links else "未匹配")
            matrix.append([row["source"], "、".join(links) or "—", method, row["status"],
                           " · ".join(filter(None, (row["reason"], row["confirmed_at"]))) or "—"])
        trace = [dict(text=f'有效原始需求 {coverage["total"]} 条，已关联 {coverage["linked"]} 条，'
                           f'待处理 {coverage["pending"]} 条。关联进度 {progress}。'),
                 dict(text="、".join(f"{k} {n} 条" for k, n in coverage["counts"].items())),
                 table(["原始需求", "关联编号", "关联方式", "当前状态", "说明及确认时间"], matrix,
                       heading="需求追溯矩阵"),
                 dict(text="每条原始需求只统计一次。本期不涉及与无需关联不计入分母。关联进度不代表功能完成率。")]
    overview["headers"].append("关联进度")
    overview["rows"][0].append(progress)
    skipped = [q["rule_id"] for q in r["rule_results"] if q["status"] == "skipped"]
    notes = [dict(text=r["conclusion"])]
    if r["legacy"]:
        notes.append(dict(text="旧版规格沿用原有审批规则，未强制检查九章模板和占位语。"))
    if skipped:
        notes.append(dict(text="未执行的规则包括 " + "、".join(skipped) + "，不计为通过。"))
    notes.append(dict(text="自动检查仅覆盖已执行的规则。需求是否符合实际业务、能否正式批准，仍需人工评审。"))
    return dict(title=TITLE, info=[["项目名称", meta["project_name"]], ["检查时间", meta["checked_at"]],
                ["正文版本", meta["version"]], ["检查方式", meta["method"]], ["检查结果", r["conclusion"]]],
                sections=[
                    ["1. 质量概览", [overview]],
                    ["2. 章节完整性检查", [chapters]],
                    ["3. 需求统计分析", [
                        distribution("需求类型", stats["types"], TYPES),
                        distribution("优先级", stats["priorities"], PRIORITIES),
                        distribution("功能模块", stats["modules"], {}),
                        dict(text="类型和优先级按全部已解析需求统计。模块占比仅统计功能需求。")]],
                    ["4. 质量规则检查明细", [rules]],
                    ["5. 问题详情与修改建议", details],
                    ["6. 需求追溯与关联分析", trace],
                    ["7. 需求变更风险分析", risk_blocks(r)],
                    ["8. 综合检查结论", notes]])


def markdown(doc):
    def row(values):
        cells = [escape(v, quote=False).replace("\\", "\\\\").replace("|", "\\|")
                 .replace("\r", "").replace("\n", "<br>") for v in values]
        return "| " + " | ".join(cells) + " |"

    lines = ["# " + doc["title"], "", "| 基本信息 | 内容 |", "| --- | --- |"]
    lines.extend(row(v) for v in doc["info"])
    for title, blocks in doc["sections"]:
        lines.extend(["", "## " + title])
        for b in blocks:
            lines.append("")
            if "text" in b:
                lines.append(b["text"])
                continue
            if "heading" in b:
                lines.extend(["### " + escape(b["heading"], quote=False), ""])
            lines.extend([row(b["headers"]), row(["---"] * len(b["headers"]))])
            lines.extend(row(v) for v in b["rows"])
    return "\n".join(lines) + "\n"


def word_table(headers, rows):
    # 6.5 英寸可用宽度，按栏分配，长文本自动换行。
    widths = {2: [2000, 7360], 3: [4680, 2340, 2340], 4: [2700, 2220, 2220, 2220],
              5: [1220, 3140, 1800, 1280, 1920], 6: [1760, 1450, 1450, 1450, 1450, 1800]}[len(headers)]
    if headers[0] == "原始需求":
        widths = [3010, 1560, 1240, 1240, 2310]
    borders = "".join(f'<w:{edge} w:val="single" w:sz="4" w:color="D9D9D9"/>'
                      for edge in ("top", "bottom", "left", "right", "insideH", "insideV"))
    parts = [f'<w:tbl><w:tblPr><w:tblW w:w="9360" w:type="dxa"/><w:tblBorders>{borders}</w:tblBorders>'
             '<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>']
    parts.extend(f'<w:gridCol w:w="{w}"/>' for w in widths)
    parts.append("</w:tblGrid>")
    for i, row in enumerate([headers, *rows]):
        parts.append("<w:tr><w:trPr>" + ("<w:tblHeader/>" if not i else "") + "</w:trPr>")
        for j, value in enumerate(row):
            fill = "DDEBF3" if not i else "F4F8FA" if i % 2 == 0 else "FFFFFF"
            align = "right" if re.fullmatch(r"[\d.%]+", value) else "left"
            clean = escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", value))
            parts.append(f'<w:tc><w:tcPr><w:tcW w:w="{widths[j]}" w:type="dxa"/><w:shd w:fill="{fill}"/>'
                         f'</w:tcPr><w:p><w:pPr><w:spacing w:before="60" w:after="60"/><w:jc w:val="{align}"/>'
                         '</w:pPr><w:r><w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体"/>'
                         f'<w:sz w:val="21"/></w:rPr><w:t xml:space="preserve">{clean}</w:t></w:r></w:p></w:tc>')
        parts.append("</w:tr>")
    return "".join(parts) + "</w:tbl>"


def word(doc):
    body = [paragraph(doc["title"], "Title"), word_table(["基本信息", "内容"], doc["info"])]
    for title, blocks in doc["sections"]:
        body.append(paragraph(title, "Heading1"))
        for b in blocks:
            if "text" in b:
                body.append(paragraph(b["text"]))
                continue
            if "heading" in b:
                body.append(paragraph(b["heading"], "Heading2"))
            elif b.get("chart"):
                body.append(paragraph(b["headers"][0] + "分布", "Heading2"))
            body.append(word_table(b["headers"], b["rows"]))
    return package_document(body)


def formats(report):
    doc = build_report(report)
    return dict(document=doc, markdown=markdown(doc), docx=b64encode(word(doc)).decode("ascii"))
