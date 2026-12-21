"""点餐程序 · 公开契约卷子。

这份卷子是**独立**的：它只按需求规格里的可观测行为判分，不读被测代码的
内部逻辑，也不看实现者自己写的那套 tests。
判分口径与 ADR-008 一致：全部通过 = 退出码 0；任何一条不过 = 不许把「无据意见」降级。

前置约定：pytest 在项目工作区根目录下运行（cwd = 工作区），`server` 包可被 import；
数据库落临时目录，不碰项目的 data/。
"""
import itertools
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime

TMP = tempfile.mkdtemp(prefix="exam-ordering-")
os.environ["DATABASE_PATH"] = os.path.join(TMP, "exam.db")
if os.getcwd() not in sys.path:
    sys.path.insert(0, os.getcwd())

import pytest  # noqa: E402

pytest.importorskip("flask", reason="被测项目依赖 Flask；缺依赖视为无法判分")

CUSTOMER_PHONE = "13900139000"
WRONG_CODE_PHONE = "13900139001"


@pytest.fixture(scope="module")
def app():
    from server.app import create_app

    application = create_app()
    application.config["TESTING"] = True
    return application


@pytest.fixture(scope="module")
def client(app):
    return app.test_client()


def _data(response):
    body = response.get_json(silent=True) or {}
    assert isinstance(body, dict), "响应必须是 JSON 对象"
    assert body.get("code") == 0, "业务响应码应为 0，实际 %r" % (body.get("code"),)
    return body.get("data") or {}


# ---------------------------------------------------------------- 前置数据

def _menu(client):
    return _data(client.get("/api/v1/menu"))


def _ensure_menu(app, client):
    """菜单必须可读；项目自带种子菜单时把它导进临时库。

    规格写的是「固定菜单」，所以「菜单为空」本身就是不满足规格；
    这里给项目一次自举机会（导入自带种子），仍然为空就判失败，而不是跳过。
    """
    data = _menu(client)
    if data.get("dishes"):
        return data
    try:
        from server.menu.seed import seed_menu

        seed_menu(app.config["DATABASE_PATH"])
    except Exception as exc:  # noqa: BLE001 - 导入失败要如实报到判分结果里
        pytest.fail("菜单为空，且没有可用的种子菜单导入（%r）；金额规则无从验证" % (exc,))
    data = _menu(client)
    assert data.get("dishes"), "导入种子后菜单仍为空"
    return data


def _sms_code(app, phone):
    """取验证码：先看项目把验证码落到哪（sms_logs 表），再退回内存存储。"""
    try:
        conn = sqlite3.connect(app.config["DATABASE_PATH"])
        try:
            row = conn.execute(
                "SELECT content FROM sms_logs WHERE phone = ? ORDER BY rowid DESC LIMIT 1",
                (phone,)).fetchone()
        finally:
            conn.close()
        if row:
            found = re.search(r"(\d{6})", str(row[0]))
            if found:
                return found.group(1)
    except sqlite3.Error:
        pass
    try:
        from server.auth.sms import _sms_store

        record = _sms_store.get(phone) or {}
        if record.get("code"):
            return str(record["code"])
    except Exception:  # noqa: BLE001
        pass
    return None


def _login(app, client, phone=CUSTOMER_PHONE):
    sent = client.post("/api/v1/auth/sms", json={"phone": phone})
    assert sent.status_code == 200, "短信验证码接口应可用"
    code = _sms_code(app, phone)
    assert code, "取不到验证码（既没落 sms_logs 也没在内存里），无法完成登录"
    response = client.post("/api/v1/auth/login", json={"phone": phone, "code": code})
    assert response.status_code == 200, "正确验证码应能登录，实际 %d" % response.status_code
    token = ((response.get_json() or {}).get("data") or {}).get("access_token")
    assert token, "登录成功但没有返回 access_token"
    return token


@pytest.fixture(scope="module")
def token(app, client):
    return _login(app, client)


# ---------------------------------------------------------------- 金额计算

def _default_option_ids(dish):
    ids = []
    for group in dish.get("spec_groups") or []:
        if not group.get("required"):
            continue
        chosen = [opt for opt in group.get("options") or [] if opt.get("is_default")]
        chosen = chosen or (group.get("options") or [])[:1]
        ids.extend(opt["id"] for opt in chosen)
    return ids


def _unit_price(dish):
    price = float(dish["base_price"])
    for group in dish.get("spec_groups") or []:
        for opt in group.get("options") or []:
            if opt.get("is_default"):
                price += float(opt.get("price_delta") or 0)
    return round(price, 2)


def _slots(client):
    return _data(client.get("/api/v1/timeslots")).get("slots") or []


def _slot_start(slot):
    return datetime.strptime("%s %s" % (slot.get("date"), slot.get("start_time")),
                             "%Y-%m-%d %H:%M")


def _first_open_slot(client, token):
    """挑一个还没过期的开放时段；都过期就让店家端生成未来时段。

    规格里时段是固定的整点/半点，店家后台能生成未来时段。
    卷子不挑「已过期」的时段下单——那不是被测项目的错。
    """
    now = datetime.now()

    def pick(slots):
        upcoming = [( _slot_start(slot), slot) for slot in slots
                    if slot.get("is_open") and _slot_start(slot) > now]
        upcoming.sort(key=lambda item: item[0])
        return upcoming[0][1]["id"] if upcoming else None

    chosen = pick(_slots(client))
    if chosen:
        return chosen
    generated = client.post("/api/v1/admin/timeslots/generate", json={"days": 2})
    assert generated.status_code == 200, "生成未来时段失败，实际 %d" % generated.status_code
    chosen = pick(_slots(client))
    assert chosen, "生成后仍没有未过期的开放时段，无法下单"
    return chosen


def _place_order(client, token, lines):
    """lines: [(dish, quantity), ...]"""
    body = {
        "items": [{
            "dish_id": dish["id"],
            "quantity": quantity,
            "selected_option_ids": _default_option_ids(dish),
        } for dish, quantity in lines],
        "pickup_slot_id": _first_open_slot(client, token),
        "payment_method": "wechat",
    }
    return client.post("/api/v1/orders", json=body,
                       headers={"Authorization": "Bearer " + token})


def _expected_discount(rules, subtotal):
    hits = [float(rule["discount"]) for rule in rules
            if subtotal >= float(rule["threshold"])]
    return round(max(hits), 2) if hits else 0.0


# ---------------------------------------------------------------- 用例

def test_health_reports_database_ready(client):
    """数据库可用是任何实现都必须成立的前提。"""
    response = client.get("/health")
    assert response.status_code == 200, "健康检查应返回 200"
    data = response.get_json() or {}
    assert ((data.get("data") or {}).get("database") or {}).get("connected") is True


def test_menu_exposes_pricing_inputs(app, client):
    """金额规则要可观测：菜单、满减规则、打包费必须都能读到且是数值。"""
    data = _ensure_menu(app, client)
    assert isinstance(data.get("dishes"), list), "菜单应返回 dishes 列表"
    assert isinstance(data.get("discount_rules"), list), "菜单应返回满减规则"
    assert isinstance(data.get("packing_fee"), (int, float)), "打包费必须是数值"
    for rule in data["discount_rules"]:
        assert isinstance(rule.get("threshold"), (int, float))
        assert isinstance(rule.get("discount"), (int, float))


def test_pickup_slots_are_listed(client):
    """到店取餐靠时段；时段列表必须给出可辨识的字段。"""
    data = _data(client.get("/api/v1/timeslots"))
    slots = data.get("slots")
    assert isinstance(slots, list) and slots, "时段列表不能为空"
    for slot in slots[:5]:
        assert slot.get("id"), "时段必须有 id"
        assert slot.get("start_time") and slot.get("end_time")
        assert isinstance(slot.get("is_open"), bool)


def test_anonymous_order_is_rejected(client):
    """规格写的是手机号登录后才能下单；未登录必须拒绝，不能悄悄建单。"""
    response = client.post("/api/v1/orders", json={"items": []})
    assert response.status_code in (401, 403), "未登录下单应被拒绝，实际 %d" % response.status_code


def test_login_does_not_accept_arbitrary_code(client):
    """验证码登录不能被绕过：随便一个 6 位数不能换到 token。"""
    sent = client.post("/api/v1/auth/sms", json={"phone": WRONG_CODE_PHONE})
    assert sent.status_code == 200, "短信验证码接口应可用"
    response = client.post("/api/v1/auth/login",
                           json={"phone": WRONG_CODE_PHONE, "code": "000000"})
    assert response.status_code >= 400, "错误验证码不应登录成功"
    body = response.get_json(silent=True) or {}
    assert not ((body.get("data") or {}).get("access_token")), "错误验证码不能返回 token"


def test_order_total_applies_discount_before_packing_fee(app, client, token):
    """满减先减、打包费后加：total = max(subtotal - discount, 0) + packing_fee。

    档位必须按 subtotal 选（打包费不参与凑门槛），所以同时断言 discount
    等于「subtotal 能命中的最高一档」，而不只是断言那条恒等式。
    """
    data = _ensure_menu(app, client)
    rules = sorted(data["discount_rules"], key=lambda rule: float(rule["threshold"]))
    fee = round(float(data["packing_fee"]), 2)
    dish = data["dishes"][0]
    quantity = 2

    response = _place_order(client, token, [(dish, quantity)])
    assert response.status_code == 201, "下单应返回 201，实际 %d（%s）" % (
        response.status_code, response.get_data(as_text=True)[:200])
    order = _data(response)

    subtotal = round(float(order["subtotal"]), 2)
    discount = round(float(order["discount_amount"]), 2)
    packing = round(float(order["packing_fee"]), 2)
    total = round(float(order["total_amount"]), 2)

    assert order.get("status") == "pending_payment", "新建订单应为待支付"
    assert subtotal == pytest.approx(_unit_price(dish) * quantity, abs=0.01), "小计应按默认规格价 × 数量"
    assert packing == pytest.approx(fee, abs=0.01), "打包费必须与菜单公布的一致"
    assert discount == pytest.approx(_expected_discount(rules, subtotal), abs=0.01), \
        "满减档位必须按小计（不含打包费）选择"
    assert total == pytest.approx(max(subtotal - discount, 0.0) + packing, abs=0.01), \
        "总额必须是「先满减、后加打包费」"


def test_packing_fee_does_not_count_toward_discount_threshold(app, client, token):
    """边界：小计正好差一个打包费到门槛时，不得因为加了打包费而多减。

    这是「先减后加」和「先加后减」唯一能分出胜负的地方：
    小计 28、打包费 2、门槛 30 —— 正确实现不减；把打包费算进门槛的实现会减 5。
    """
    data = _ensure_menu(app, client)
    rules = sorted(data["discount_rules"], key=lambda rule: float(rule["threshold"]))
    fee = round(float(data["packing_fee"]), 2)

    priced = [(dish, _unit_price(dish)) for dish in data["dishes"]]
    target = None
    for size in (1, 2, 3):
        for combo in itertools.combinations_with_replacement(range(len(priced)), size):
            merged = {}
            for index in combo:
                merged[index] = merged.get(index, 0) + 1
            subtotal = round(sum(priced[i][1] * count for i, count in merged.items()), 2)
            for rule in rules:
                threshold = float(rule["threshold"])
                if threshold - fee < subtotal < threshold:
                    target = ([(priced[i][0], count) for i, count in merged.items()],
                              subtotal, threshold)
                    break
            if target:
                break
        if target:
            break

    if not target:
        pytest.skip("菜单里找不到金额落在「门槛前一个打包费」区间的组合，无法验证这条边界")

    lines, subtotal, threshold = target
    response = _place_order(client, token, lines)
    assert response.status_code == 201, "边界订单应能创建，实际 %d（%s）" % (
        response.status_code, response.get_data(as_text=True)[:200])
    order = _data(response)

    assert round(float(order["subtotal"]), 2) == pytest.approx(subtotal, abs=0.01)
    assert round(float(order["discount_amount"]), 2) == 0.0, (
        "小计 %.2f 未达门槛 %.2f，却产生了满减 —— 打包费被算进了门槛"
        % (subtotal, threshold))
    assert round(float(order["total_amount"]), 2) == pytest.approx(subtotal + fee, abs=0.01)


# ---------------------------------------------------------------- 履约与退款

def _merchant_headers():
    """店家身份。

    规格只写了「店家在后台点接单」，没有定义店家怎么登录；这里用项目自带的
    token 工具签一个 role=merchant 的 access_token。如果项目日后补了公开的
    店家登录入口，应改成走那个入口 —— 卷子只关心接单/完成/退款能不能做成。
    """
    from server.auth.jwt_utils import create_access_token

    return {"Authorization": "Bearer " + create_access_token(
        "exam-merchant", "13700137000", "merchant")}


def _paid_order(app, client, token, lines=None):
    """下单 → 预支付 → 渠道支付成功回调，返回一张已支付订单。"""
    data = _ensure_menu(app, client)
    lines = lines or [(data["dishes"][0], 1)]
    order = _data(_place_order(client, token, lines))

    prepay = client.post("/api/v1/orders/%s/pay" % order["order_id"],
                         json={"payment_method": "wechat"},
                         headers={"Authorization": "Bearer " + token})
    assert prepay.status_code == 200, "预支付应返回成功，实际 %d（%s）" % (
        prepay.status_code, prepay.get_data(as_text=True)[:200])

    from server.payment.gateway import build_notify_payload

    notify = build_notify_payload("wechat", order["order_no"],
                                  float(order["total_amount"]))
    paid = client.post("/api/v1/payments/wechat/notify", json=notify)
    assert paid.status_code == 200, "支付成功回调应被接受，实际 %d（%s）" % (
        paid.status_code, paid.get_data(as_text=True)[:200])

    detail = _data(client.get("/api/v1/admin/orders/%s" % order["order_id"],
                              headers=_merchant_headers()))
    assert detail.get("status") in ("paid", "accepted", "preparing"), \
        "支付成功后订单应进入已支付状态，实际 %r" % (detail.get("status"),)
    return order


def test_paid_order_is_accepted_then_completed_with_pickup_code(app, client, token):
    """验收 2：店家接单 → 备餐 → 完成，完成后必须给出取餐号并通知顾客。"""
    order = _paid_order(app, client, token)
    headers = _merchant_headers()
    tail = CUSTOMER_PHONE[-4:]

    accepted = client.post("/api/v1/admin/orders/%s/accept" % order["order_id"],
                           headers=headers)
    assert accepted.status_code == 200, "店家接单应成功，实际 %d（%s）" % (
        accepted.status_code, accepted.get_data(as_text=True)[:200])
    assert _data(accepted).get("status") == "preparing", "接单后应进入备餐中"

    completed = client.post("/api/v1/admin/orders/%s/complete" % order["order_id"],
                            headers=headers)
    assert completed.status_code == 200, "店家标记完成应成功，实际 %d（%s）" % (
        completed.status_code, completed.get_data(as_text=True)[:200])
    done = _data(completed)
    assert done.get("status") == "completed", "完成后订单应为已完成"
    assert done.get("pickup_code"), "完成后必须生成取餐号"
    assert str(done.get("phone_tail")) == tail, "取餐凭证要能对上顾客手机号尾号"
    assert done.get("sms_sent") or done.get("sms_content"), \
        "顾客必须收到含取餐号的通知，不能只在后台生成号码"


def test_pickup_passes_with_pickup_code_and_phone_tail_only(app, client, token):
    """验收 3：到店报手机号尾号 + 取餐号即可取餐；错尾号必须核验不过。"""
    order = _paid_order(app, client, token)
    headers = _merchant_headers()
    client.post("/api/v1/admin/orders/%s/accept" % order["order_id"], headers=headers)
    done = _data(client.post("/api/v1/admin/orders/%s/complete" % order["order_id"],
                             headers=headers))
    code = done["pickup_code"]
    tail = CUSTOMER_PHONE[-4:]

    ok = client.get("/api/v1/admin/orders/%s/verify-pickup" % order["order_id"],
                    query_string={"phone_tail": tail, "pickup_code": code},
                    headers=headers)
    assert ok.status_code == 200, "核验接口应可用，实际 %d" % ok.status_code
    assert _data(ok).get("valid") is True, "尾号 + 取餐号正确时必须核验通过"

    bad_tail = client.get("/api/v1/admin/orders/%s/verify-pickup" % order["order_id"],
                          query_string={"phone_tail": "0000", "pickup_code": code},
                          headers=headers)
    bad_body = bad_tail.get_json(silent=True) or {}
    passed = bool(((bad_body.get("data") or {}).get("valid")))
    assert bad_tail.status_code >= 400 or not passed, \
        "尾号错的情况下不得核验通过（否则任何人拿到取餐号就能取餐）"


def test_cancel_request_and_merchant_approve_marks_order_refunded(app, client, token):
    """验收 4：顾客申请取消 + 店家确认 → 款项原路退回（走原支付渠道）。"""
    order = _paid_order(app, client, token)
    headers = _merchant_headers()

    cancel = client.post("/api/v1/orders/%s/cancel" % order["order_id"],
                         json={"reason": "exam: 点错了"},
                         headers={"Authorization": "Bearer " + token})
    assert cancel.status_code == 200, "顾客申请取消应成功，实际 %d（%s）" % (
        cancel.status_code, cancel.get_data(as_text=True)[:200])
    assert _data(cancel).get("status") == "cancel_pending", "申请后应等待店家确认"

    confirm = client.post("/api/v1/admin/orders/%s/confirm-cancel" % order["order_id"],
                          json={"action": "approve"}, headers=headers)
    assert confirm.status_code == 200, "店家确认取消应成功，实际 %d（%s）" % (
        confirm.status_code, confirm.get_data(as_text=True)[:200])
    body = _data(confirm)
    assert body.get("status") == "refunded", "确认后订单应为已退款，实际 %r" % (
        body.get("status"),)
    assert float(body.get("refund_amount") or 0) == pytest.approx(
        float(order["total_amount"]), abs=0.01), "退款金额应等于实付金额"
    assert body.get("payment_method") == "wechat", "必须原路退回原支付渠道"
