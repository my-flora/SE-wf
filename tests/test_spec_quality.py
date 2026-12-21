import json
import shutil
import subprocess
import tempfile
import unittest
from base64 import b64decode
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

import app
from spec_document import word_document
import spec_edit
import spec_report
from spec_compare import compare_document

from tests.test_doc_templates import OLD_FORMAT, REQ_TEMPLATE
from spec_quality import inspect_spec
from spec_parser import parse_spec
from requirements_workflow import apply_spec_edit
from spec_risk import choose_baseline

# 解析器样例在附录故意放了错误的 3.9，正常检测样例使用正确编号。
CLEAN = REQ_TEMPLATE.replace("### 3.9", "### 9.4")
DELETED = CLEAN[:CLEAN.index("### 3.1")] + CLEAN[CLEAN.index("### 3.2"):]


class RiskTest(unittest.TestCase):
    def check(self, draft, saved=CLEAN):
        return inspect_spec(draft, baseline=choose_baseline(draft, saved, []))

    def test_removed_section(self):
        for draft in (DELETED, DELETED.replace("3.2", "3.1")):
            report = self.check(draft)
            self.assertEqual(report["risk_count"], 1)
            self.assertEqual(report["risks"][0]["rule_id"], "QC-12")
            self.assertEqual(report["change_summary"]["removed"], 2)
            self.assertEqual([x["count"] for x in report["rule_results"][11:14]], [1, 1, 1])
            self.assertEqual(report["errors"], 0)
            self.assertEqual(report["warnings"], int(draft == DELETED))
            self.assertEqual(self.check(draft)["risks"], report["risks"])
        self.assertFalse(self.check(CLEAN)["risks"])

    def test_priority(self):
        for p, level in [("[P0]", "高风险"), ("[P1]", "中风险"), ("[P2]", "低风险"), ("", "待确认")]:
            saved = CLEAN.replace("[P0] R-001", p + " R-001")
            new = "\n".join(line for line in saved.splitlines() if "R-001 用户" not in line)
            risk, = self.check(new, saved)["risks"]
            self.assertEqual(risk["level"], level)
            self.assertEqual(risk["rule_id"], "QC-13" if p == "[P0]" else "QC-14")

    def test_numbering(self):
        for doc in [REQ_TEMPLATE, CLEAN.replace("3.2", "3.1"), CLEAN.replace("3.2", "3.3"),
                    CLEAN.replace("3.2", "3.0"), CLEAN.replace("3.2", "4.1")]:
            self.assertTrue(any(i["rule_id"] == "QC-11" for i in inspect_spec(doc)["issues"]))

    def test_move_rename_whitespace(self):
        for doc in (CLEAN.replace("3.1 点餐", "3.1 选餐"), CLEAN.replace("### 3.2 支付", ""),
                    CLEAN.replace("\n\n", "\n")):
            self.assertEqual(self.check(doc)["risks"], [])

    def test_saved_baseline(self):
        snapshots = [{"text": CLEAN}, {"text": DELETED}]
        base = choose_baseline(DELETED, DELETED, snapshots)
        self.assertEqual(base["source"], "历史版本 V1")
        self.assertEqual(inspect_spec(DELETED, baseline=base)["risk_count"], 1)
        self.assertEqual(choose_baseline(CLEAN, DELETED, snapshots)["text"], DELETED)
        self.assertIsNone(choose_baseline(CLEAN, CLEAN, []))
        self.assertEqual(choose_baseline(DELETED.rstrip("\n"), DELETED, snapshots)["text"], CLEAN)

    def test_unreliable_id(self):
        old = CLEAN.replace("R-001 用户", "用户")
        self.assertTrue(all(r["level"] == "待确认" for r in self.check(DELETED, old)["risks"]
                            if not r["items"][0]["id"]))
        self.assertFalse(any(r["rule_id"] == "QC-12" for r in self.check(DELETED, old)["risks"]))


class TraceQualityTest(unittest.TestCase):
    def test_acceptance_ids(self):
        doc = CLEAN.replace("下单后", "针对R-001、R-002和R-999，下单后")
        result = inspect_spec(doc)
        warning, = result["issues"]
        self.assertEqual((warning["rule_id"], warning["req_id"]), ("QC-15", "R-999"))
        self.assertEqual(result["errors"], 0)
        self.assertEqual(inspect_spec(DELETED.replace("下单后", "针对R-001下单后"))["warnings"], 2)

    def test_coverage(self):
        result = inspect_spec(CLEAN, upstream=["快速点餐；能备注口味", "未知来源", "快速点餐"])
        self.assertEqual(result["coverage"]["pending"], 1)
        self.assertEqual([i["ids"] for i in result["coverage"]["rows"]], [["R-001"], ["R-002"], []])
        self.assertEqual(result["rule_results"][15]["status"], "pending")
        self.assertEqual(inspect_spec(CLEAN)["rule_results"][15]["status"], "skipped")
        self.assertEqual(inspect_spec(CLEAN, upstream=["快速点餐"])["rule_results"][15]["status"], "ok")

    def test_risk_export(self):
        result = inspect_spec(DELETED, baseline=choose_baseline(DELETED, CLEAN, []),
                              upstream=["快速点餐", "要能开发票"])
        out = spec_report.formats(result)
        with ZipFile(BytesIO(b64decode(out["docx"]))) as z:
            word = "".join(ElementTree.fromstring(z.read("word/document.xml")).itertext())
        for text in [out["markdown"], word, json.dumps(out["document"], ensure_ascii=False)]:
            for phrase in ["功能模块被删除：点餐", "QC-16", "高风险", "R-002", "需求追溯矩阵",
                           "已关联", "关联失效", "需求变更风险分析", result["baseline"]["version"]]:
                self.assertIn(phrase, text)

    def test_empty_subsection_still_blocks(self):
        doc = DELETED.replace("### 3.2", "### 3.1 点餐\n### 3.2")
        result = inspect_spec(doc, baseline=choose_baseline(doc, CLEAN, []))
        self.assertTrue(any(i["rule_id"] == "QC-03" for i in result["issues"]))
        self.assertIn("未通过", result["conclusion"])

    def test_legacy_no_history(self):
        r = inspect_spec(OLD_FORMAT, False)
        self.assertFalse(r["comparison_available"])
        self.assertFalse(r["risks"])
        self.assertTrue(all(x["status"] == "skipped" for x in r["rule_results"][10:14]))


class VisualComparisonTest(unittest.TestCase):
    def test_swapping_chapters_is_not_formatting(self):
        a, b = "## 1 引言\n目的", "## 2 总体描述\n范围"
        result = compare_document(a + "\n" + b, b + "\n" + a)
        self.assertFalse(result["content_identical"])
        self.assertTrue(result["chapters"][0]["items"][0]["moved"])

    def test_multiline_paragraph(self):
        result = compare_document("## 8 验收标准\n用户提交\n2秒响应", "## 8 验收标准\n用户请求\n1秒响应")
        self.assertEqual(result["summary"]["text"]["changed"], 1)
        self.assertEqual(result["chapters"][0]["items"][0]["after"], "用户请求\n1秒响应")

    def test_same(self):
        result = compare_document(REQ_TEMPLATE, REQ_TEMPLATE)
        self.assertTrue(result["identical"])
        self.assertEqual(result["chapters"], [])

    def test_blank_after_heading(self):
        old = "## 8 验收标准\n\n- 预约成功\n- 不可重复预约"
        result = compare_document(old, old.replace("\n\n", "\n"))
        self.assertFalse(result["identical"])
        self.assertTrue(result["content_identical"])
        self.assertEqual(result["summary"]["formats"], 1)
        self.assertEqual(result["format_changes"][0]["note"], "删除标题下方的空行")
        self.assertEqual(result["format_changes"][0]["chapter"], "8 验收标准")

    def test_markdown_whitespace(self):
        self.assertTrue(compare_document("文字 \n下一行", "文字\n下一行")["content_identical"])
        for old, new in [("文字  \n后文", "文字\n后文"), ("一\n\n二", "一\n二"),
                         ("~~~\n\n代码\n~~~", "~~~\n代码\n~~~"), ("- 项目", "  - 项目")]:
            self.assertFalse(compare_document(old, new)["content_identical"])

    def test_ids_and_highlights(self):
        old = "## 3 功能需求\n- [P1] R-008 预约2小时\n- R-009 取消"
        new = old.replace("P1", "P0").replace("2小时", "4小时").replace("009 取消", "010 查询")
        result = compare_document(old, new)
        self.assertEqual(result["summary"]["requirements"], dict(added=1, removed=1, changed=1))
        change = result["chapters"][0]["items"][0]
        self.assertEqual([s for s, changed in change["right"] if changed], ["0", "4"])

    def test_move_across_chapters(self):
        old = "## 3 功能需求\n### 预约\n- R-001 记录\n## 6 数据需求\n### 存储"
        result = compare_document(old.replace("\n- R-001 记录", "") + "\n- R-001 记录", old)
        self.assertEqual(result["summary"]["chapters"], 2)
        self.assertEqual(result["summary"]["requirements"], dict(added=0, removed=0, changed=1))
        move = result["chapters"][0]["items"][0]
        self.assertTrue(move["moved"])
        self.assertIn("存储", move["source"])
        self.assertIn("预约", move["target"])

    def test_duplicate_ids_and_legacy(self):
        for prefix in ("- R-001 ", "- "):
            old = prefix + "甲\n" + prefix + "乙"
            result = compare_document(old, old.replace("甲", "丙"))
            self.assertEqual(result["summary"]["text"]["changed"], 1)
            self.assertEqual(result["chapters"][0]["items"][0]["before"], prefix + "甲")

    def test_mixed_changes(self):
        old = "## 3 功能需求\n- R-001 预约\n## 8 验收标准\n\n- 30秒"
        result = compare_document(old, old.replace("预约", "查询").replace("\n\n- 30", "\n- 60"))
        self.assertEqual(result["summary"]["text"]["changed"], 1)
        self.assertEqual(result["summary"]["requirements"]["changed"], 1)
        self.assertEqual(result["summary"]["formats"], 1)
        self.assertEqual(len(result["chapters"]), 2)


class PanelNavigationTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 运行前端交互测试")
    def test_full_text_after_chapter_edits(self):
        # 运行真实面板的事件处理器，用最小 DOM 替身隔离网络和浏览器。
        script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const {text, report} = JSON.parse(fs.readFileSync(0, "utf8"));
const elements = new Map();
const element = () => ({
  setAttribute(k,v){this[k]=v}, focus(){}, setSelectionRange(start,end){this.selection=[start,end]},
  querySelectorAll(){return []}, insertAdjacentHTML(){}, showModal(){this.open=true}
});
function el(key) {
  if (!elements.has(key)) elements.set(key,element());
  return elements.get(key);
}
const dialog = Object.assign(element(),{querySelector:el});
const nav = report.chapters.map(element);
el("nav").querySelectorAll = () => el("nav").innerHTML ? nav : [];
const context = vm.createContext({
  document:{createElement:()=>dialog, body:{append(){}}}, window:{addEventListener(){}},
  $:()=>({value:text}), state:{}, esc:String, getComputedStyle:()=>({lineHeight:"24px"}),
  api:async()=>({report})
});
vm.runInContext(fs.readFileSync("web/spec-panel.js","utf8"),context);
(async()=>{
  const a={...report,issues:[{rule_id:"QC-15",req_id:"R-001"}]};
  const b={...report,issues:[{rule_id:"QC-15",req_id:"R-002"}]};
  assert.equal(context.qualityChanges(a,b).added,1);
  assert.equal(context.qualityChanges(a,b).resolved,1);
  assert.match(context.recheckFeedback(a,a),/均未发生变化/);
  await context.openSpecPanel();
  const box=el("textarea"), full=el("[data-full]");
  assert.equal(full["aria-pressed"],"true");
  let expected=text;
  for (const n of [0,4,8]) {
    nav[n].onclick();
    assert.equal(nav[n]["aria-pressed"],"true");
    assert.equal(full["aria-pressed"],"false");
    const original=box.value;
    assert.ok(original.startsWith("## "+(n+1)+" "));
    box.value=original+" 修改"+n;
    box.oninput();
    expected=expected.replace(original,box.value);
    box.scrollTop=200;
    full.onclick();
    full.onclick();
    assert.equal(box.value,expected);
    assert.equal(el("[data-mode]").textContent,"编辑 · 全文");
    assert.equal(box.scrollTop,0);
    assert.equal(full["aria-pressed"],"true");
    assert.ok(nav.every(b=>b["aria-pressed"]==="false"));
  }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                                input=json.dumps(dict(text=REQ_TEMPLATE, report=inspect_spec(REQ_TEMPLATE))),
                                capture_output=True, encoding="utf8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


class ReportTest(unittest.TestCase):
    def test_complete_report(self):
        report = inspect_spec(CLEAN)
        self.assertEqual(report["metadata"]["project_name"], "食堂点餐")
        self.assertEqual(report["conclusion"], "自动检查通过")
        self.assertEqual(len(report["rule_results"]), 20)
        self.assertTrue(all(q["status"] == "ok" for q in report["rule_results"][:11]))
        self.assertTrue(all(q["status"] == "skipped" for q in report["rule_results"][11:14]))
        doc = spec_report.build_report(report)
        self.assertEqual(len(doc["sections"]), 8)
        self.assertEqual(len(doc["sections"][1][1][0]["rows"]), 9)
        self.assertIn("未发现阻断", spec_report.markdown(doc))

    def test_distribution(self):
        r = inspect_spec(REQ_TEMPLATE)
        s = r["statistics"]
        self.assertEqual(s["priorities"], {"P0": 2, "P1": 4, "P2": 1})
        self.assertEqual(s["modules"], {"点餐": 2, "支付": 1})
        self.assertEqual(sum(s["types"].values()), r["total"])
        self.assertIn("42.9%", spec_report.markdown(spec_report.build_report(r)))

    def test_legacy_and_empty(self):
        r = inspect_spec(OLD_FORMAT, False)
        self.assertIn("旧版兼容模式", r["conclusion"])
        self.assertTrue(all(q["status"] == "skipped" for q in r["rule_results"][:4]))
        self.assertIn("未执行", spec_report.markdown(spec_report.build_report(r)))
        empty = inspect_spec("")
        self.assertEqual(empty["rule_results"][8]["status"], "skipped")
        self.assertIn("未通过", spec_report.formats(empty)["markdown"])

    def test_original_line_and_warning(self):
        text = REQ_TEMPLATE.replace("对接微信支付统一下单接口", "系统响应速度要快")
        r = inspect_spec(text)
        self.assertEqual(r["conclusion"], "自动检查通过，建议优化")
        issue = r["issues"][0]
        self.assertEqual(issue["rule_id"], "QC-07")
        self.assertEqual(issue["original_text"], text.splitlines()[issue["line"]-1])
        self.assertEqual(issue["req_id"], "R-005")
        self.assertNotEqual(r["version"], inspect_spec(REQ_TEMPLATE)["version"])

    def test_blockers_and_location(self):
        text = CLEAN.replace("R-003", "R-002").replace("对接微信支付统一下单接口", "TODO")
        report = inspect_spec(text)
        self.assertEqual(report["errors"], 2)
        self.assertEqual(sum(c["issue_count"] for c in report["chapters"]), 2)
        self.assertEqual(sum(q["count"] for q in report["rule_results"]), 2)
        self.assertIn("未通过", report["conclusion"])
        self.assertEqual({i["rule_id"] for i in report["issues"]}, {"QC-04", "QC-05"})
        self.assertIn("R-005 TODO", spec_report.formats(report)["markdown"])

    def test_empty_chapter(self):
        r = inspect_spec(REQ_TEMPLATE.replace("- [P1] R-005 对接微信支付统一下单接口", ""))
        self.assertEqual(r["chapters"][4]["integrity"], "空章")
        self.assertEqual(r["rule_results"][1]["status"], "error")

    def test_same_snapshot_in_exports(self):
        r = inspect_spec(CLEAN.replace("下单后 5 分钟内出餐", "系统正常运行"), True, "食堂 | <A>")
        formats = spec_report.formats(r)
        self.assertIn(r"食堂 \| &lt;A&gt;", formats["markdown"])
        with ZipFile(BytesIO(b64decode(formats["docx"]))) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
            self.assertEqual(len(root.findall(".//{*}tbl")), 8)
            body = "".join(root.itertext())
            self.assertIn("食堂 | <A>", body)
            for value in (r["metadata"]["checked_at"], r["version"], r["conclusion"],
                          "QC-09", "WARN-001", "系统正常运行", "6. 需求追溯与关联分析", "7. 需求变更风险分析", "8. 综合检查结论"):
                self.assertIn(value, body)
                self.assertIn(value, formats["markdown"])


class SpecQualityTest(unittest.TestCase):
    def test_counter_survives_reload(self):
        result = spec_edit.apply_edits(parse_spec(REQ_TEMPLATE).to_dict(), {"removed": ["R-007"]}, [])
        reloaded = parse_spec(result["spec_text"]).to_dict()
        added = spec_edit.apply_edits(reloaded, {"requirements": [{"text": "新增"}]}, [])
        self.assertEqual(added["changes"]["added"], ["R-008"])
        self.assertIn("R-006", added["spec_text"])

    def test_markdown_counter(self):
        old = REQ_TEMPLATE.replace("- [P2] R-007 支持导出月度对账单", "本期不涉及：暂不开发")
        saved = spec_edit.number_draft(REQ_TEMPLATE, old)
        self.assertEqual(parse_spec(saved).req_high_water, 7)
        new = spec_edit.number_draft(saved, saved.replace("## 4", "- [P2] 增加退款功能\n## 4"))
        self.assertIn("R-008 增加退款功能", new)
        self.assertEqual(parse_spec(new).section_notes["other"], "本期不涉及：暂不开发")

    def test_word(self):
        text = REQ_TEMPLATE.replace("对接微信支付统一下单接口", "接口 A&B <特殊字符>")
        with ZipFile(BytesIO(word_document(text, "草稿 V1"))) as archive:
            for name in archive.namelist():
                ElementTree.fromstring(archive.read(name))
            doc = ElementTree.fromstring(archive.read("word/document.xml"))
            self.assertIn("接口 A&B <特殊字符>", "".join(doc.itertext()))
            self.assertIn("草稿 V1", "".join(doc.itertext()))
            self.assertEqual(len(doc.findall(".//{*}hyperlink")), 9)
            self.assertIn(b"PAGE", archive.read("word/footer1.xml"))

    def test_restore(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PROJECTS", tmp):
            sid = "a" * 32
            path = Path(tmp) / "_workflow" / sid / "state.json"
            state = dict(draft=REQ_TEMPLATE, phase="approved", template_required=True)
            session = dict(id=sid, kind="requirements", state=state, revision=0,
                           project_id="", run_id="", workspace_path="")
            app._write_json(str(path), session)
            new = REQ_TEMPLATE.replace("微信支付", "扫码支付")
            edit = dict(id=sid, revision=0, action="edit-spec", draft=new)
            result = app._workflow_session(edit)
            self.assertNotIn("spec_versions", result)
            self.assertEqual(result["edit"]["changes"]["changed"], ["R-003", "R-005"])
            self.assertTrue(app._workflow_session(edit)["stale"])
            restore = dict(id=sid, revision=1, action="restore-spec", index=0)
            restored = app._workflow_session(restore)
            self.assertEqual(restored["state"]["draft"], REQ_TEMPLATE.strip())
            saved = json.loads(path.read_text(encoding="utf8"))
            self.assertEqual(len(saved["spec_versions"]), 3)
            saved["spec_versions"][1]["text"] = new.replace("## 5 接口需求", "")
            app._write_json(str(path), saved)
            with self.assertRaises(ValueError):
                app._workflow_session(dict(restore, index=1, revision=2))
            self.assertEqual(json.loads(path.read_text(encoding="utf8"))["revision"], 2)

    def test_export_numbering_and_scope(self):
        md = REQ_TEMPLATE.replace("R-001 ", "").replace(
            "- [P1] R-005 对接微信支付统一下单接口", "本期不涉及：离线运行")
        report = inspect_spec(md)
        self.assertIn("[P0] R-001 用户可浏览", report["export_text"])
        self.assertIn("本期不涉及：离线运行", report["export_text"])
        self.assertEqual(report["errors"], 0)

    def test_complete(self):
        report = inspect_spec(REQ_TEMPLATE)
        self.assertEqual((report["complete"], report["errors"], report["total"]), (9, 0, 7))

    def test_placeholders(self):
        for value in ("待补充。", "TBD", "TODO", "（待填写）", "暂未填写功能需求"):
            text = REQ_TEMPLATE.replace("对接微信支付统一下单接口", value)
            self.assertEqual(len(parse_spec(text).requirements), 6)
            self.assertEqual(inspect_spec(text)["complete"], 8)
            with self.assertRaises(ValueError):
                apply_spec_edit(dict(phase="approved", template_required=True), text)

    def test_mix(self):
        text = REQ_TEMPLATE.replace("R-005", "R-004").replace("## 6", "TODO\n## 6")
        report = inspect_spec(text)
        self.assertTrue(any(i["reason"].startswith("重复需求编号") for i in report["issues"]))
        self.assertTrue(any(i["reason"] == "无效占位语" for i in report["issues"]))

    def test_advice(self):
        text = CLEAN.replace("下单后 5 分钟内出餐", "系统能够正常运行").replace(
            "高峰时段下单响应小于 2 秒", "系统响应速度要快").replace("对接微信支付统一下单接口", "系统响应速度要快")
        report = inspect_spec(text)
        self.assertEqual((report["warnings"], report["errors"]), (4, 0))
        self.assertTrue(all(i["line"] for i in report["issues"]))
