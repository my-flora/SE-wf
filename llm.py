"""DeepSeek 调用（仅标准库 urllib，不引入 requests）。

只做两件事：
1. chat()：一轮对话，返回文本；
2. chat_json()：要求模型输出 JSON，做括号提取 + json.loads，失败重试一次。

失败一律抛 LLMError，由上层降级到规则分解 —— 演示时没网也不会白屏。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from config import LLMConfig


class LLMError(Exception):
    pass


class LLMPaymentRequired(LLMError):
    pass


class LLMTimeout(LLMError):
    pass


class IncompleteModelOutput(LLMError):
    pass


class LLMTransient(LLMError):
    """可补一次的瞬时网络错误（SSL 断连、连接被重置、响应读半截）。

    单次调用内部最多补 1 次、短退避，且在总预算内；超预算立刻失败，
    不允许把"网络抖一下"拖成几小时空转。
    """


TRANSIENT_RETRY_LIMIT = 1                 # 单次模型调用内部最多补 1 次
TRANSIENT_BACKOFF = (0.5, 1.5)            # 补试前的退避秒数
CALL_DEADLINE_FACTOR = 2                  # 一次调用（含补试）的总预算 = cfg.timeout × 2
JSON_EXCERPT_CHARS = 160                  # 定向重发时回贴原文的最大字符数（原 1500，纯浪费 token）
TRANSIENT_HINTS = (
    "UNEXPECTED_EOF_WHILE_READING",
    "Connection reset",
    "ConnectionResetError",
    "RemoteDisconnected",
    "BadStatusLine",
    "IncompleteRead",
    "EOF occurred in violation",
)


class DeepSeekClient:
    def __init__(self, cfg: LLMConfig):
        if not cfg.available:
            raise LLMError("未配置 DEEPSEEK_API_KEY，或已强制离线")
        self.cfg = cfg

    def _post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """发一次请求；瞬时网络错误在总预算内补一次，超预算立即失败。"""
        started = time.monotonic()
        deadline = started + max(int(self.cfg.timeout or 1), 1) * CALL_DEADLINE_FACTOR
        attempt = 0
        while True:
            try:
                return self._post_once(payload)
            except LLMTransient as exc:
                attempt += 1
                remaining = deadline - time.monotonic()
                if attempt > TRANSIENT_RETRY_LIMIT or remaining <= 0:
                    waited = time.monotonic() - started
                    raise LLMTimeout(
                        f"模型调用在 {waited:.1f}s 内未恢复，已放弃补试：{exc}"
                    ) from exc
                time.sleep(min(TRANSIENT_BACKOFF[min(attempt - 1, len(TRANSIENT_BACKOFF) - 1)], remaining))

    def _post_once(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{self.cfg.base_url.rstrip('/')}/chat/completions"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.cfg.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:  # 4xx/5xx
            detail = e.read().decode("utf-8", "ignore")[:300]
            # 402 余额不足、403 insufficient_quota 免费额度耗尽、400 Arrearage/Access denied 账户欠费，
            # 都属于不可重试的付费/额度类错误，交给上层暂停阶段而不是反复 502 空转。
            quota_exhausted = e.code == 403 and "insufficient_quota" in detail
            arrears = e.code == 400 and any(k in detail for k in ("Arrearage", "Access denied", "overdue-payment"))
            error_type = LLMPaymentRequired if e.code == 402 or quota_exhausted or arrears else LLMError
            raise error_type(f"HTTP {e.code}: {detail}") from e
        except Exception as e:  # 网络、超时、解析
            if isinstance(e, TimeoutError) or (
                isinstance(e, urllib.error.URLError) and isinstance(e.reason, TimeoutError)
            ):
                raise LLMTimeout(f"模型请求超时：{e}") from e
            if any(hint in str(e) for hint in TRANSIENT_HINTS):
                # SSL EOF / 连接重置 / 响应读半截：这类抖动补一次就够，补不上立刻失败，
                # 不把它当成"再问一遍就好了"（那样一秒能烧掉几十次请求）。
                raise LLMTransient(f"网络连接中断：{e}") from e
            raise LLMError(f"调用失败：{e}") from e

    def chat(self, messages: List[Dict[str, str]], temperature: float = 0.2) -> str:
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        # 百炼 Qwen3 系列默认开思考链，代码/契约类任务思考链可达数千字、单轮 30s+，
        # 会触发读超时；兼容模式下显式关闭思考链，把单轮压到秒级。其他供应商不传该字段。
        if "dashscope" in self.cfg.base_url:
            payload["enable_thinking"] = False
        data = self._post(payload)
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                raise IncompleteModelOutput("模型输出达到长度上限，内容被截断")
            return choice["message"]["content"] or ""
        except (KeyError, IndexError) as e:
            raise LLMError(f"响应结构异常：{str(data)[:200]}") from e

    def chat_json(self, system: str, user: str, retries: int = 1) -> Any:
        """要求返回 JSON。

        顺序是：解析 → 本地截断修复（零 token）→ 修不好才定向重发一次。
        修复能救活的就绝不再问一遍，避免"同一个坏包反复重发"烧 token。
        `retries` 只控制"定向重发"的次数上限（默认 1 次）。
        """
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        text = self.chat(messages)
        try:
            return _extract_json(text)
        except ValueError as e:
            last_err = str(e)
        repaired = _repair_truncated(text)
        if repaired is not _NO_REPAIR:
            return repaired
        for _ in range(max(0, retries)):
            # 只回贴出错位置附近的一小段，不整段复述上一次输出（那是纯 token 开销）。
            messages.append({"role": "assistant", "content": _error_excerpt(text, last_err)})
            messages.append(
                {
                    "role": "user",
                    "content": "上面的 JSON 不合法（问题就在你刚输出的那一段）。"
                               "只重新输出完整 JSON 本身，不要解释、不要 Markdown 代码块、不要省略。",
                }
            )
            time.sleep(0.3)
            text = self.chat(messages)
            try:
                return _extract_json(text)
            except ValueError as e:
                last_err = str(e)
            repaired = _repair_truncated(text)
            if repaired is not _NO_REPAIR:
                return repaired
        raise IncompleteModelOutput(f"模型未返回合法 JSON：{last_err}")


_NO_REPAIR = object()


def _scan_json_state(body: str):
    """扫一遍 body，返回（是否停在字符串内，未闭合括号栈）。"""
    stack, in_string, escape = [], False, False
    for ch in body:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
    return in_string, stack


def _close_open(body: str) -> List[str]:
    """把"被长度截断"的 JSON 补齐：闭合字符串、去掉悬空的逗号/冒号、补右括号。"""
    variants = []
    trimmed = body.rstrip()
    for candidate in (trimmed, trimmed.rstrip(",:").rstrip()):
        in_string, stack = _scan_json_state(candidate)
        head = candidate + ('"' if in_string else "")
        variants.append(head + "".join(reversed(stack)))
    return variants


def _first_complete_prefix(body: str):
    """截到第一个"括号配平"的位置：处理"JSON 后面跟了一堆说明文字"的情况。"""
    stack, in_string, escape = [], False, False
    for index, ch in enumerate(body):
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
            if not stack:
                return body[: index + 1]
    return None


def _repair_truncated(text: str) -> Any:
    """本地修被截断/尾部带垃圾的 JSON（零 token）。

    只做**不删内容**的修复：
    1. 按报错位置补一个缺失的 `,` / `:` / `null`（最常见的"少个逗号"）；
    2. 尾部被截断就补引号 + 补右括号；
    3. JSON 后面跟了说明文字，截到第一个括号配平的位置。
    修不好返回 `_NO_REPAIR` —— 宁可不修也不返回"少了 field 的半截对象"，
    那种假修复会让上层拿着残缺动作继续跑，比直接失败更糟。
    """
    s = (text or "").strip()
    if not s:
        return _NO_REPAIR
    starts = [i for i, ch in enumerate(s) if ch in "[{"]
    if not starts:
        return _NO_REPAIR
    body = s[starts[0]:]
    for _ in range(4):
        try:
            return _normalize_action(json.loads(body), text)
        except json.JSONDecodeError as exc:
            patched = _insert_missing(body, exc)
            if patched is None:
                break
            body = patched
    for candidate in _close_open(body):
        try:
            return _normalize_action(json.loads(candidate), text)
        except (json.JSONDecodeError, ValueError):
            continue
    prefix = _first_complete_prefix(body)
    if prefix:
        try:
            return _normalize_action(json.loads(prefix), text)
        except (json.JSONDecodeError, ValueError):
            pass
    return _NO_REPAIR


def _insert_missing(body: str, exc: json.JSONDecodeError):
    """按 JSONDecodeError 说的"缺什么"，在报错位置插一个字符。

    只插入、不删除：删掉中间内容会把 `{"action","path"}` 修成 `{"action"}`，
    看起来修好了，实际上动作丢了路径 —— 那种"成功"是害人的。
    """
    msg = exc.msg or ""
    pos = exc.pos
    if pos <= 0 or pos > len(body):
        return None
    if "Expecting ',' delimiter" in msg:
        return body[:pos] + "," + body[pos:]
    if "Expecting ':' delimiter" in msg:
        return body[:pos] + ":" + body[pos:]
    if "Expecting value" in msg and pos < len(body):
        return body[:pos] + "null" + body[pos:]
    return None


def _error_excerpt(text: str, err: str) -> str:
    """只挑出错位置前后一小段回贴，别整段复述上一次输出。"""
    match = re.search(r"column (\d+)", err or "")
    pos = int(match.group(1)) if match else max(0, len(text) // 2)
    half = JSON_EXCERPT_CHARS // 2
    start = max(0, pos - half)
    end = min(len(text), pos + half)
    return f"（第 {pos} 字符附近）…{text[start:end]}…"


def _extract_json(text: str) -> Any:
    """容忍 ```json 包裹、前后废话、思考段落。"""
    s = text.strip()
    if s.startswith("```"):
        s = s.split("```", 2)[1] if s.count("```") >= 2 else s
        if s.lower().startswith("json"):
            s = s[4:]
        s = s.strip("` \n")
    try:
        obj = json.loads(s)
        return _normalize_action(obj, text)
    except json.JSONDecodeError:
        pass
    starts = [i for i, ch in enumerate(s) if ch in "[{"]
    if not starts:
        raise ValueError("文本中找不到 JSON 起始符")
    opener = s[starts[0]]
    closer = "]" if opener == "[" else "}"
    end = s.rfind(closer)
    if end <= starts[0]:
        raise ValueError("JSON 括号不闭合")
    try:
        obj = json.loads(s[starts[0] : end + 1])
        return _normalize_action(obj, text)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 解析失败：{e}") from e


def _normalize_action(obj: Any, raw: str) -> Any:
    """模型偶尔用原生工具标签或别名键输出动作（如 `<function=shell>{...}`、
    `{"tool": "read", ...}`）。这里把动作名兜底还原到 `action` 键，避免被记成 unknown。"""
    if not isinstance(obj, dict) or "action" in obj:
        return obj
    for alias in ("tool", "name", "function", "action_name", "operation"):
        if isinstance(obj.get(alias), str) and obj[alias].strip():
            obj["action"] = obj[alias].strip()
            return obj
    m = re.search(r"<function(?:\s+name=|=|\s+)?[\"']?([a-zA-Z_]\w*)", raw)
    if m:
        obj["action"] = m.group(1)
    return obj
