"""专家库：全局的「可以请谁来开会」名单，以及每位专家配的大模型。

为什么从项目里搬出来
------------------
角色原来是项目存档里的 `entry.custom_roles`。这在新流程下走不通：新建任务时
项目还不存在，而「开会前先定请谁」这件事恰恰发生在项目创建之前。名单如果只能
挂在项目上，用户就得先建一个空任务、再补选人、再回来写想法——多出的这一步
不是流程，是我们把数据放错了地方。

所以分成两层：
- **专家库（这里）**：有哪些专家、叫什么、盯什么、用哪个模型。跨任务共享。
- **任务存档 `entry.roles`**：这次请了谁（一组 key）。只记选择，不记定义。

定义与选择分开，才有「同一位专家被多个任务请」这件事；也才不会出现
「改了一句职责，上个任务的讨论记录跟着变」——历史记录里的发言者名字是快照。

存储
----
`data/experts.json`，结构：

    {"version": 1,
     "models": {"critic": "deepseek-reasoner"},   # 内置专家的模型覆盖
     "custom": [{"key": "x1a2b3c", "name": "...", "duty": "...", "model": ""}]}

`models` 只存非空值：空＝跟随全局默认，把空值也写进去，改 .env 时旧配置
会永远压住新的默认值，且看不出为什么「明明改了环境变量它还用旧模型」。
"""

import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Sequence

import roles

DATA_DIRNAME = "data"
STORE_NAME = "experts.json"
VERSION = 1


def store_path(root: str = "") -> str:
    root = root or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(root, DATA_DIRNAME, STORE_NAME)


def empty() -> Dict[str, Any]:
    return {"version": VERSION, "models": {}, "custom": []}


def clean(payload: Any) -> Dict[str, Any]:
    """任意输入 → 干净库存。脏数据必须在这里挡住，且**不让调用方看见差异**。

    models 只留内置专家的 key：留着已删除角色的模型配置，下次有人新建一个
    同 key 的条目，会莫名其妙地继承别人的模型。
    """
    data = payload if isinstance(payload, dict) else {}
    raw_models = data.get("models") if isinstance(data.get("models"), dict) else {}
    models: Dict[str, str] = {}
    for key in roles.ROLE_CATALOG:
        value = roles.clean_model(raw_models.get(key["key"]))
        if value:
            models[key["key"]] = value
    return {
        "version": VERSION,
        "models": models,
        "custom": [
            {"key": e["key"], "name": e["name"], "duty": e["duty"], "model": e.get("model", "")}
            for e in roles.clean_custom(data.get("custom"))
        ],
    }


def load(root: str = "") -> Dict[str, Any]:
    """读库存。文件不存在、损坏、权限不足一律回退空库——专家库读不出来时

    不该让整个应用起不来：最坏结果是「自定义专家暂时看不见」，内置八位仍在。
    """
    path = store_path(root)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return clean(json.load(f))
    except (OSError, ValueError):
        return empty()


def save(root: str, payload: Any) -> Dict[str, Any]:
    """清洗后原子写盘，返回落盘的那一份（前端要用它刷新界面）。"""
    data = clean(payload)
    path = store_path(root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".experts-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(temp, path)
    except Exception:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    return data


def catalog(root: str = "", fallback_custom: Any = None) -> List[Dict[str, Any]]:
    lib = load(root)
    return roles.catalog(_merged_custom(lib, fallback_custom), lib["models"])


def specs(keys: Optional[Sequence[Any]] = None, root: str = "",
          fallback_custom: Any = None) -> List[Dict[str, Any]]:
    """任务选的 key → 专家规格（含名字、职责、模型）。

    fallback_custom 是老存档里的 `entry.custom_roles`：那批专家的定义还躺在项目里，
    没有迁移写盘。库里找不到对应 key 时用旧定义补上——历史任务照常能开会，
    而用户一旦在库里改了这位专家，以库为准。
    """
    lib = load(root)
    return roles.specs(keys, _merged_custom(lib, fallback_custom), lib["models"])


def default_specs(root: str = "", fallback_custom: Any = None) -> List[Dict[str, Any]]:
    return specs(None, root, fallback_custom)


def _merged_custom(lib: Dict[str, Any], fallback_custom: Any = None) -> List[Dict[str, Any]]:
    """库里的定义优先，库里没有的才用存档里的旧定义。"""
    out = list(lib.get("custom") or [])
    taken = {e["key"] for e in out}
    for entry in roles.clean_custom(fallback_custom):
        if entry["key"] not in taken:
            out.append(entry)
            taken.add(entry["key"])
    return out


def summary(root: str = "", fallback_custom: Any = None) -> Dict[str, int]:
    lib = load(root)
    return {"builtin": len(roles.ROLE_CATALOG), "custom": len(_merged_custom(lib, fallback_custom))}
