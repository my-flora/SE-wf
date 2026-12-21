"""卷子模板：复制到 benchmarks/suites/<任务名>/tests/ 后改名使用。

每个 test_ 对应需求规格第 8 章的一条验收标准。
现在每个用例都必然失败 —— 这是故意的：不填断言，不许算通过。
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="exam-")
os.environ["DATABASE_PATH"] = os.path.join(TMP, "exam.db")
if os.getcwd() not in sys.path:
    sys.path.insert(0, os.getcwd())

import pytest  # noqa: E402

pytest.importorskip("flask", reason="被测项目不是 Flask 时，换成对应框架的 test client")


@pytest.fixture(scope="module")
def client():
    """真实的应用实例（跑在临时库上，不碰项目自己的 data/）。"""
    from server.app import create_app

    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def _data(response):
    """统一取业务响应体里的 data；本项目约定 code=0 为成功。"""
    body = response.get_json(silent=True) or {}
    assert body.get("code") == 0, "业务码应为 0，实际 %r" % (body.get("code"),)
    return body.get("data") or {}


def test_acceptance_1(client):
    """验收 1：← 把规格第 8 章第 1 条原话抄进来。"""
    pytest.fail(
        "未填写：这条验收怎么从外部观察？\n"
        "写法示例：\n"
        "    r = client.get('/api/v1/xxx')\n"
        "    assert r.status_code == 200\n"
        "    assert _data(r)['某个字段'] == 期望值\n"
    )


def test_acceptance_2(client):
    """验收 2：← 把规格第 8 章第 2 条原话抄进来。"""
    pytest.fail("未填写：同上，写 HTTP 调用 + 断言；改坏实现时这条必须变红。")


def test_acceptance_3(client):
    """验收 3：← 把规格第 8 章第 3 条原话抄进来。"""
    pytest.fail("未填写：规格有几条验收，就补到几条 test_。")
