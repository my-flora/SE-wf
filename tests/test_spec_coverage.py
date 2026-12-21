"""需求追溯的只读计算、人工核对与存储边界。"""
import json
from base64 import b64decode
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile
import tempfile
import unittest
from unittest.mock import patch

import app
import spec_coverage as trace
import spec_report
from spec_quality import inspect_spec
from tests.test_spec_quality import CLEAN, DELETED

API = "/api/spec/coverage"


class CoverageTest(unittest.TestCase):
    def setUp(self):
        self.report = inspect_spec(CLEAN, upstream=["用户点餐"])
        self.c = self.report["coverage"]
        self.body = dict(spec_version=self.report["version"], source_id=self.c["rows"][0]["source_id"],
                         status="人工关联", revision=0, requirement_ids=["R-001", "R-002"])

    def test_classification(self):
        words = ["四、管理员功能\n本项目主要面向在校学生，支持自习室预约。谢谢", "支持自习室预约"]
        r = inspect_spec(CLEAN, upstream=words)["coverage"]
        self.assertEqual(r["counts"], {"无需关联": 2, "待确认": 1})
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["rows"][-1]["source"], "支持自习室预约")

    def test_auto_and_zero(self):
        c = inspect_spec(CLEAN, upstream=["快速点餐", "能备注口味"])["coverage"]
        self.assertEqual((c["progress"], c["linked"]), (100, 2))
        self.assertIsNone(inspect_spec(CLEAN, upstream=["四、管理员功能"])["coverage"]["progress"])
        self.assertFalse(inspect_spec(CLEAN)["coverage"]["available"])

    def test_invalid(self):
        for patch_body in [dict(requirement_ids=[]), dict(requirement_ids=["R-999"]),
                           dict(status="本期不涉及"), dict(status="未知"), dict(source_id="wrong"),
                           dict(spec_version="old"), dict(revision=2)]:
            with self.assertRaises(ValueError):
                trace.update({}, self.c, {**self.body, **patch_body}, self.report["version"])

    def test_exclusion_and_reset(self):
        for action in ("本期不涉及", "无需关联", "待补充"):
            body = dict(self.body, status=action, reason="下一期")
            store = trace.update({}, self.c, body, self.report["version"])
            c = inspect_spec(CLEAN, upstream=["用户点餐"], store=store)["coverage"]
            self.assertEqual(c["total"], int(action == "待补充"))
            self.assertEqual(c["rows"][0]["reason"], "下一期")
            reset = trace.update(store, c, dict(body, revision=1), self.report["version"], True)
            self.assertFalse(reset["records"])
            self.assertEqual(reset["revision"], 2)

    def test_many_to_many(self):
        store = trace.update({}, self.c, self.body, self.report["version"])
        c = inspect_spec(CLEAN, upstream=["快速点餐", "用户点餐"], store=store)["coverage"]
        self.assertEqual(c["linked"], 2)
        self.assertEqual(c["rows"][1]["ids"], ["R-001", "R-002"])
        self.assertEqual(c["progress"], 100)
        self.assertEqual(c["rows"][0]["ids"], ["R-001"])

    def test_source_change(self):
        store = trace.update({}, self.c, self.body, self.report["version"])
        c = inspect_spec(CLEAN, upstream=["用户自选点餐"], store=store)["coverage"]
        self.assertEqual(c["pending"], 1)
        self.assertTrue(store["records"])

    def test_suggestions(self):
        report = inspect_spec(CLEAN, upstream=["学生最多2小时可备注少辣"])
        c = report["coverage"]
        hints = trace.suggestions(c, c["rows"][0]["source_id"])
        self.assertLessEqual(len(hints), 3)
        self.assertEqual(hints[0]["id"], "R-002")
        self.assertIn("少辣", hints[0]["reason"])
        self.assertIn("数值", hints[0]["warning"])
        self.assertIn("角色权限", hints[0]["warning"])
        self.assertFalse(c["rows"][0]["ids"])

    def test_report(self):
        store = trace.update({}, self.c, dict(self.body, reason="已核实备注"), self.report["version"])
        report = inspect_spec(CLEAN, upstream=["用户点餐"], store=store)
        formats = spec_report.formats(report)
        with ZipFile(BytesIO(b64decode(formats["docx"]))) as archive:
            word = "".join(ElementTree.fromstring(archive.read("word/document.xml")).itertext())
        for value in (word, formats["markdown"], json.dumps(formats["document"], ensure_ascii=False)):
            for phrase in ("需求追溯矩阵", "R-001、R-002", "已核实备注", "100%", "人工关联", "QC-19",
                           report["coverage"]["rows"][0]["confirmed_at"]):
                self.assertIn(phrase, value)

    def test_duplicates_not_selectable(self):
        doc = CLEAN.replace("R-003", "R-002")
        result = inspect_spec(doc, upstream=["用户点餐"])
        self.assertNotIn("R-002", {i["id"] for i in result["coverage"]["targets"]})
        with self.assertRaises(ValueError):
            trace.update({}, result["coverage"], dict(self.body, spec_version=result["version"]), result["version"])

    def test_revalidation(self):
        store = trace.update({}, self.c, self.body, self.report["version"])
        for text, status in [(CLEAN.replace("少辣", "多辣"), "待复核"),
                             (CLEAN.replace("R-003", "R-002"), "关联失效"),
                             (CLEAN.replace("3.1 点餐", "3.7 新模块"), "人工关联"),
                             (CLEAN.replace("\n\n", "\n"), "人工关联"), (DELETED, "关联失效"),
                             (CLEAN.replace("支持微信", "支持线上"), "人工关联"), (CLEAN, "人工关联")]:
            report = inspect_spec(text, upstream=["用户点餐"], store=store)
            self.assertEqual(report["coverage"]["rows"][0]["status"], status)
            self.assertEqual(sum(q["count"] for q in report["rule_results"][15:]), int(status != "人工关联"))
        partial = CLEAN.replace("R-002 用户", "R-088 用户")
        row = inspect_spec(partial, upstream=["用户点餐"], store=store)["coverage"]["rows"][0]
        self.assertEqual(row["missing"], ["R-002"])
        self.assertEqual(row["ids"], ["R-001", "R-002"])

    def test_auto_change(self):
        changed = CLEAN.replace("少辣", "多辣")
        report = inspect_spec(changed, upstream=["能备注口味"], baseline=dict(text=CLEAN, source="V1"))
        self.assertEqual(report["coverage"]["rows"][0]["status"], "待复核")
        self.assertFalse(report["errors"])

    def test_quote_with_conflicting_limit(self):
        doc = CLEAN.replace("用户可备注少辣不要香菜｜原话：能备注口味", "允许预约8小时｜原话：允许预约4小时")
        r = inspect_spec(doc, upstream=["允许预约4小时"])
        self.assertEqual(r["coverage"]["rows"][0]["status"], "待复核")
        self.assertEqual(r["rule_results"][17]["status"], "pending")
        self.assertEqual(r["coverage"]["progress"], 0)


class StorageTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        projects = patch.object(app, "PROJECTS", root.name)
        projects.start()
        self.addCleanup(projects.stop)
        self.pid, self.sid = "1"*32, "2"*32
        self.project = dict(project_id=self.pid, spec_text=CLEAN)
        self.session = dict(id=self.sid, spec_text=CLEAN)
        self.path = app._session_path(self.sid) / "state.json"
        self.original = dict(kind="requirements", project_id=self.pid,
                             state=dict(idea="人工测试", draft=CLEAN), spec_versions=[dict(text=CLEAN)])
        app._write_json(str(self.path), self.original)
        app._save_project(dict(id=self.pid, entry=dict(idea_text="人工测试", spec_text=CLEAN)))

    def request(self, owner):
        result = app._spec_review(API, owner)
        c = result["coverage"]
        return dict(owner, source_id=c["rows"][0]["source_id"], status="人工关联",
                    requirement_ids=["R-001"], revision=c["revision"], spec_version=result["spec_version"])

    def test_persist_and_reset(self):
        for owner in (self.project, self.session):
            body = self.request(owner)
            app._spec_review(API+"/confirm", body)
            c = app._spec_review("/api/spec/quality", owner)["report"]["coverage"]
            self.assertEqual(c["rows"][0]["status"], "人工关联")
            with self.assertRaises(ValueError):
                app._spec_review(API+"/reset", body)
            app._spec_review(API+"/reset", self.request(owner))
            self.assertEqual(app._spec_review(API, owner)["coverage"]["pending"], 1)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf8")), self.original)

    def test_scope(self):
        request = self.request(self.project)
        self.assertNotEqual(request["source_id"], self.request(self.session)["source_id"])
        app._spec_review(API+"/confirm", request)
        self.assertEqual(app._spec_review(API, self.session)["coverage"]["pending"], 1)
        with self.assertRaises(ValueError):
            app._spec_review(API+"/confirm", dict(request, id=self.sid))

    def test_stale(self):
        body = self.request(self.session)
        self.assertFalse((self.path.parent / "spec_coverage.json").exists())
        with self.assertRaises(ValueError):
            app._spec_review(API+"/confirm", dict(body, spec_text=DELETED))
        self.original["state"]["draft"] = DELETED
        app._write_json(str(self.path), self.original)
        with self.assertRaises(ValueError):
            app._spec_review(API+"/confirm", body)
        self.assertFalse((self.path.parent / "spec_coverage.json").exists())
