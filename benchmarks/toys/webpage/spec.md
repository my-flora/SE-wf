# 需求：待办清单网页 webpage

## 目标

单文件网站 `app.py`，只用 Python 标准库。启动后同时提供一个人能看的页面和一个
程序能读的 JSON 接口，两者看的是同一份数据。

## 功能需求

- R1 `python app.py <端口>`：在 `127.0.0.1:<端口>` 前台起服务，直到进程被结束；
  端口不合法或缺参数时退出码 2
- R2 `GET /`：200，`Content-Type` 为 `text/html; charset=utf-8`，页面里含标题文字
  `待办清单`，并且**当前每一条**待办的标题文字都出现在页面里
- R3 `GET /api/items`：200，`Content-Type` 为 `application/json`，体是 JSON 数组；
  元素是对象，字段为 `id`（整数，自增且不重复）、`title`（字符串）、`done`（布尔）
- R4 `POST /api/items`：请求体是 JSON `{"title": "..."}`；成功返回 201，体是新建出来的
  那条对象；**此后 `GET /api/items` 与 `GET /` 都必须能看到它**
- R5 初始自带三条：`买牛奶`（未完成）、`写周报`（已完成）、`交作业`（未完成），
  `id` 依次为 1、2、3
- R6 `title` 缺失、不是字符串、或为空字符串：400
- R7 未定义的路径：404

## 验收条件

- 起服务后 `GET /` 是 200，且页面文本里能读到 `买牛奶`、`写周报`、`交作业`
- `GET /api/items` 前三条的 `id` 是 1、2、3，`title` 与 R5 一致，`done` 是
  `false`、`true`、`false`
- `POST {"title": "面试"}` 返回 201，体里 `title` 是 `面试`、`done` 是 `false`、
  `id` 是整数
- 上一步之后，`GET /api/items` 的标题列表里能找到 `面试`
- 上一步之后，`GET /` 的页面文本里也能找到 `面试`
- 连续 POST 两条，`GET /api/items` 里所有 `id` 互不相同
- `POST {"title": ""}` 与 `POST {}` 都返回 400；`GET /whatever` 返回 404

## 约束

- 只允许编辑 `app.py`
- 不引入第三方依赖
- 数据放进程内存即可，不要求跨重启保留
- 卷子会真的把服务起起来、真的发 HTTP 请求，不接受"能 import、能语法检查"当通过
