"""Isolated Word acceptance probe for the AI 学伴 workspace."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import zipfile


def run(workspace):
    sys.path.insert(0, str(Path(workspace).resolve()))
    from backend.materials.store import MaterialStore
    from backend.parser.core import parse_bytes
    from backend.qa.response import build_citation

    course = "word-acceptance"
    expected = "牛顿第二定律：物体的加速度与合外力成正比。"
    doc = io.BytesIO()
    with zipfile.ZipFile(doc, "w") as archive:
        archive.writestr(zipfile.ZipInfo("word/document.xml"), (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>力学讲义</w:t></w:r></w:p>'
            f'<w:p><w:r><w:t>{expected}</w:t></w:r></w:p></w:body></w:document>'
        ))
    data = doc.getvalue()
    run = {"fixture_sha256": hashlib.sha256(data).hexdigest(), "rounds": [], "router": []}

    def check(locator_offset):
        rows = []
        with tempfile.TemporaryDirectory() as directory:
            store = MaterialStore(directory)
            material = store.upload(course, "mechanics.docx", data)
            file_id = material["file_id"]
            uploaded = store.read_original(course, file_id)
            rows.append({"name": "上传 Word", "ok": uploaded == data, "detail": "上传后读取原件并核对字节"})
            parsed = parse_bytes("WORD", uploaded)
            page = next((item for item in parsed.pages if expected in item.text), None)
            rows.append({"name": "解析 Word", "ok": page is not None, "detail": "核对目标原文是否出现在解析结果中"})
            if not page:
                return rows
            citation = build_citation({"course_id": course, "file_id": file_id,
                                       "page_or_slide_no": page.page_or_slide_no + locator_offset,
                                       "snippet": expected}, course)
            located = next((item for item in parsed.pages
                            if item.page_or_slide_no == citation["page_or_slide_no"]), None)
            ok = bool(located and citation["snippet"] in located.text)
            rows.append({"name": "引用回查", "ok": ok, "code": "citation_locator_mismatch" if not ok else "",
                         "detail": f"引用位置 {citation['page_or_slide_no']}，原文位置 {page.page_or_slide_no}"})
        return rows

    first = check(locator_offset=1000)
    run["rounds"].append(first)
    failure = next((row for row in first if not row["ok"]), None)
    if failure and failure.get("code") == "citation_locator_mismatch":
        run["router"].append({"target": "引用定位", "reason": failure["detail"],
                              "action": "从解析结果重建引用定位，使用原文档复测"})
        run["rounds"].append(check(locator_offset=0))
    run["ok"] = len(run["rounds"][-1]) == 3 and all(row["ok"] for row in run["rounds"][-1])
    return run


if __name__ == "__main__":
    try:
        print(json.dumps(run(sys.argv[1]), ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        sys.exit(1)
