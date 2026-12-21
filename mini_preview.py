"""把小程序交付物渲染成浏览器里点得动的离线预览。

为什么要有这一层：交付物常常是"后端 Java 服务 + 微信小程序页面"，两样都不进沙盒——
沙盒既没有 index.html 也没有可启动服务，「打开交付应用」就只剩一张文件清单
（现场反复踩过）。而小程序本身没法在浏览器里跑，需要用微信开发者工具。

这里做的是最小可跑运行时：真执行页面 JS（Page / setData / wx.* 全部用浏览器端模拟），
按 WXML 的 wx:if / wx:elif / wx:else / wx:for / {{}} 渲染真实结构，WXSS 按 rpx 换算成 CSS。
点按钮、输入搜索、跳页面都是页面自己的代码在跑；接口请求打到同源 /api/*，
后端没起来时按页面自己的失败分支显示——不伪造数据，只把"能不能点"这件事做出来。
"""
from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

PREVIEW_DIR = ".preview"
MAX_PAGES = 40
MAX_MODULE_BYTES = 512 * 1024

_CLASS_ATTR_RE = re.compile(r'class="([^"]*)"')
_CLASS_LITERAL_RE = re.compile(r"'([^']+)'|\"([^\"]+)\"")
_MUSTACHE_RE = re.compile(r"\{\{.*?\}\}", re.S)
_SELECTOR_RE = re.compile(r"\.([A-Za-z_][\w-]*)")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _write(path: Path, text: str) -> None:
    import local_workspace

    os.makedirs(local_workspace.io_path(path.parent), exist_ok=True)
    local_workspace.write_text(path, text, newline="")


def find_miniprogram(root: Path) -> Path | None:
    """在工作区里找一个像小程序的目录：有 app.json，或者有 pages/*/ 页面。"""
    root = Path(root)
    candidates = [root] + [p for p in sorted(root.iterdir()) if p.is_dir()] if root.is_dir() else []
    for base in candidates:
        if (base / "app.json").is_file():
            return base
        if (base / "pages").is_dir() and any((base / "pages").glob("*/*.wxml")):
            return base
    return None


_DISH_RE = re.compile(
    r'new\s+Dish\(\s*(\d+)L?\s*,\s*"([^"]*)"\s*,\s*"([^"]*)"\s*,\s*new\s+BigDecimal\(\s*"([\d.]+)"\s*\)'
    r'\s*,\s*"([^"]*)"\s*,\s*"([^"]*)"\s*,\s*(true|false)\s*,\s*(true|false)',
)


def _sample_dishes(workspace: Path) -> list[dict]:
    """从交付物自带的测试/样例代码里抽菜品样例，作为"演示数据"。

    不凭空编数据：这些字面量本来就写在交付物的测试里（`new Dish(...)`），
    预览页会明确标注它们来自工作区样例、不是接口真实返回。
    """
    items: list[dict] = []
    seen: set[str] = set()
    for path in sorted(Path(workspace).rglob("*")):
        if path.suffix.lower() not in {".py", ".java", ".json", ".md"}:
            continue
        if any(part in {"node_modules", ".git", "__pycache__", PREVIEW_DIR} for part in path.parts):
            continue
        try:
            if path.stat().st_size > 256 * 1024:
                continue
        except OSError:
            continue
        text = _read(path)
        if "new Dish(" not in text:
            continue
        for match in _DISH_RE.finditer(text):
            dish_id, store, name, price, image, category, sold_out, on_shelf = match.groups()
            key = "%s|%s" % (dish_id, name)
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "dish_id": int(dish_id),
                "name": name,
                "price": float(price),
                "image_url": "" if "example.com" in image else image,
                "category": category,
                "sold_out": sold_out == "true",
                "on_shelf": on_shelf == "true",
                "updated_at": "2024-05-01T10:00:00",
            })
            if len(items) >= 24:
                return items
    return items


def _page_list(project: Path, pages_dir: Path) -> list[str]:
    """页面顺序：优先 app.json 的 pages，其次按目录名。"""
    declared: list[str] = []
    app_json = project / "app.json"
    if app_json.is_file():
        try:
            data = json.loads(_read(app_json))
        except json.JSONDecodeError:
            data = {}
        for item in data.get("pages") or []:
            if isinstance(item, str) and (project / (item + ".wxml")).is_file():
                declared.append(item)
    if declared:
        return declared[:MAX_PAGES]
    found = sorted(p.relative_to(project).as_posix()[:-5]
                   for p in pages_dir.glob("*/*.wxml"))
    # 没有 app.json 时按目录名排序，购物车会排在菜单前面；首页优先，别一打开就是空购物车。
    preferred = ("pages/index/index", "pages/menu/menu", "pages/home/home", "pages/list/list")
    found.sort(key=lambda key: (preferred.index(key) if key in preferred else len(preferred), key))
    return found[:MAX_PAGES]


def _collect_modules(project: Path) -> dict[str, str]:
    modules: dict[str, str] = {}
    for path in sorted(project.rglob("*.js")):
        if any(part in {"node_modules", "miniprogram_npm", "__pycache__"} for part in path.parts):
            continue
        try:
            if path.stat().st_size > MAX_MODULE_BYTES:
                continue
        except OSError:
            continue
        modules[path.relative_to(project).as_posix()] = _read(path)
    return modules


def _page_meta(project: Path, key: str) -> dict:
    title = ""
    meta = project / (key + ".json")
    if meta.is_file():
        try:
            data = json.loads(_read(meta))
            title = str(data.get("navigationBarTitleText") or "")
        except json.JSONDecodeError:
            title = ""
    return {
        "key": key,
        "title": title or key.rsplit("/", 1)[-1],
        "wxml": _read(project / (key + ".wxml")),
        "wxss": _read(project / (key + ".wxss")),
    }


def _class_gap(wxml_texts: list[str], styles: str) -> list[str]:
    """WXML 用了、WXSS 里却没定义的 class。

    交付物最常见的隐性缺陷就在这里：`class="item-info"` 写成 `.cart-item-info`，
    样式整段不生效，验收照样过。预览里直接点出来，比让人对着一堆错位猜要快。
    """
    defined = set(_SELECTOR_RE.findall(styles or ""))
    used: set[str] = set()
    for text in wxml_texts:
        for attr in _CLASS_ATTR_RE.findall(text or ""):
            tokens = [m.group(1) or m.group(2) for m in _CLASS_LITERAL_RE.finditer(attr)]
            plain = _MUSTACHE_RE.sub(" ", attr)
            for token in (plain + " " + " ".join(tokens)).split():
                if token and re.fullmatch(r"[A-Za-z_][\w-]*", token):
                    used.add(token)
    missing = sorted(name for name in used - defined if not name.startswith("mp-"))
    return missing[:40]


def build(workspace: Path, target: Path) -> dict | None:
    """生成预览站点；工作区里没有小程序就返回 None（交给调用方降级）。"""
    workspace = Path(workspace)
    project = find_miniprogram(workspace)
    if project is None:
        return None
    pages_dir = project / "pages"
    if not pages_dir.is_dir():
        return None
    keys = _page_list(project, pages_dir)
    if not keys:
        return None
    pages = [_page_meta(project, key) for key in keys]
    styles = [_read(project / "app.wxss")]
    # 每页的 wxss 也一次注入：页面 class 前缀互不相干，合并比切页面时换样式稳。
    styles.extend(page["wxss"] for page in pages)
    for component in sorted((project / "components").glob("*/*.wxss")) if (project / "components").is_dir() else []:
        styles.append(_read(component))
    payload = {
        "pages": pages,
        "modules": _collect_modules(project),
        "styles": "\n".join(part for part in styles if part.strip()),
        "projectDir": project.name,
        "mock": {"items": _sample_dishes(workspace)},
        "warnClasses": _class_gap([page["wxml"] for page in pages],
                                  "\n".join(part for part in styles if part.strip())),
    }
    page = _PAGE.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"))
    folder = Path(target) / PREVIEW_DIR
    _write(folder / "index.html", page)
    return {
        "id": "app",
        "title": "小程序预览（离线运行）",
        "root": PREVIEW_DIR,
    }


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>小程序预览</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;font:13px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#1f2328;background:#eef0f4;display:flex;justify-content:center;padding:18px 12px 30px}
  .wrap{width:420px;max-width:100%}
  .bar{display:flex;gap:8px;align-items:center;margin-bottom:10px}
  select,button.b{font:12px/1.6 inherit;padding:5px 8px;border:1px solid #d0d7de;border-radius:6px;background:#fff}
  button.b{cursor:pointer}
  .hint{font-size:11.5px;color:#5b6472;background:#fff7e6;border:1px solid #f3e0b5;border-radius:8px;padding:7px 10px;margin-bottom:10px}
  .hint b{color:#8a5a00}
  .phone{background:#fff;border-radius:22px;border:9px solid #1f2328;box-shadow:0 10px 30px rgba(20,26,36,.18);overflow:hidden;position:relative;height:640px;display:flex;flex-direction:column}
  .nav{flex:none;height:44px;display:flex;align-items:center;justify-content:center;font-weight:600;font-size:13px;background:#f7f8fa;border-bottom:1px solid #eceff3;position:relative}
  .nav .back{position:absolute;left:10px;font-weight:400;color:#57606a;cursor:pointer}
  .screen{flex:1;overflow:auto;position:relative;--rpx:.5px}
  .screen *{box-sizing:border-box}
  .toast{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:rgba(0,0,0,.78);color:#fff;padding:8px 14px;border-radius:8px;font-size:12px;z-index:9;max-width:80%;text-align:center}
  .mp-img-empty{display:inline-block;background:linear-gradient(135deg,#e8ecf3,#d6dce6);border-radius:6px}
  .class-warn{margin:0 0 8px;padding:8px 10px;border:1px solid #f0b429;border-radius:8px;background:#fff8ec;color:#7a4a00;font-size:11.5px;line-height:1.55}
  .class-warn code{background:#fff;padding:0 3px;border-radius:3px}
  details{margin-top:10px;font-size:11.5px;color:#57606a}
  details pre{max-height:220px;overflow:auto;background:#fff;border:1px solid #e2e6ec;border-radius:8px;padding:8px;margin:6px 0 0}
  .log{margin-top:6px;font-size:11px;color:#8b949e}
</style></head>
<body>
<div class="wrap">
  <div class="bar">
    <select id="page-select"></select>
    <button class="b" id="reload">重载页面</button>
    <label class="b" id="demo-wrap" style="display:none;align-items:center;gap:4px;padding:4px 8px">
      <input type="checkbox" id="demo-toggle" checked> 演示数据
    </label>
    <button class="b" id="reset">清空本地数据</button>
  </div>
  <div class="hint" id="hint"></div>
  <div class="class-warn" id="class-warn" style="display:none"></div>
  <div class="phone">
    <div class="nav"><span class="back" id="back" hidden>‹ 返回</span><span id="nav-title"></span></div>
    <div class="screen" id="screen"></div>
  </div>
  <details><summary>当前页面数据（页面自己 setData 出来的结果）</summary><pre id="data-view"></pre></details>
  <div class="log" id="log"></div>
</div>
<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
(function(){
  var RAW = JSON.parse(document.getElementById('payload').textContent);
  var screenEl = document.getElementById('screen');
  var selectEl = document.getElementById('page-select');
  var titleEl = document.getElementById('nav-title');
  var dataView = document.getElementById('data-view');
  var logEl = document.getElementById('log');
  var backEl = document.getElementById('back');
  var hintEl = document.getElementById('hint');
  var byKey = {};
  RAW.pages.forEach(function(page){ byKey[page.key] = page; });

  // ---- 样式：rpx 按 375 宽度换算（1rpx = 0.5px），其余原样 ----
  function toCss(text){
    return String(text || '').replace(/(-?\d*\.?\d+)rpx/g, function(_, num){
      return (parseFloat(num) / 2) + 'px';
    });
  }
  var styleEl = document.createElement('style');
  document.head.appendChild(styleEl);
  styleEl.textContent = toCss(RAW.styles);

  // ---- 模块系统：页面里的 require('../../utils/x.js') 要能跑 ----
  var modules = RAW.modules || {};
  var moduleCache = {};
  function resolvePath(base, spec){
    if (spec.charAt(0) === '/') return spec.slice(1);
    if (spec.charAt(0) !== '.'){          // 不以 ./ 开头的一律按项目根看
      return /\.js$/.test(spec) ? spec : spec + '.js';
    }
    var parts = base.split('/').slice(0, -1).concat(spec.split('/'));
    var out = [];
    for (var i = 0; i < parts.length; i++){
      var part = parts[i];
      if (part === '' || part === '.') continue;
      if (part === '..') { out.pop(); continue; }
      out.push(part);
    }
    var joined = out.join('/');
    return /\.js$/.test(joined) ? joined : joined + '.js';
  }
  function makeRequire(base){
    return function(spec){
      var key = resolvePath(base, spec);
      if (moduleCache[key]) return moduleCache[key].exports;
      var source = modules[key];
      if (source === undefined) throw new Error('预览里找不到模块：' + key);
      var mod = {exports:{}};
      moduleCache[key] = mod;
      var fn = new Function('module','exports','require','wx','Page','Component','App','getApp',
        source + '\n//# sourceURL=' + key);
      fn(mod, mod.exports, makeRequire(key), wx, Page, Component, App, getApp);
      return mod.exports;
    };
  }

  // ---- 小程序全局 ----
  var appDef = null;
  function App(def){ appDef = def || {}; }
  function getApp(){ return appDef || {globalData:{}}; }
  var pageDef = null;
  function Page(def){ pageDef = def || {}; }
  function Component(def){ pageDef = def || {}; }

  var toastTimer = null;
  function toast(text){
    if (!text) return;
    var el = document.createElement('div');
    el.className = 'toast';
    el.textContent = String(text);
    document.querySelector('.phone').appendChild(el);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function(){ el.remove(); }, 1600);
  }

  function rewriteUrl(url){
    try {
      var u = new URL(url, location.href);
      if (u.hostname === '127.0.0.1' || u.hostname === 'localhost' || u.hostname === '0.0.0.0'){
        return u.pathname + u.search;
      }
    } catch (e) { /* 相对路径原样用 */ }
    return url;
  }

  var demoOn = true;
  var demoItems = (RAW.mock && RAW.mock.items) || [];

  function mockRespond(opts, path){
    if (!demoOn || !demoItems.length) return false;
    var body = null;
    if (/\/api\/menu\/today(\?|$)/.test(path) || /\/api\/menu$/.test(path)){
      var keyword = '';
      try { keyword = (new URL(path, location.href).searchParams.get('keyword') || '').trim().toLowerCase(); } catch (e) {}
      var items = demoItems.filter(function(item){
        if (!item.on_shelf) return false;                       // 契约：只返回在架
        return !keyword || String(item.name).toLowerCase().indexOf(keyword) !== -1;
      });
      body = {items: items, total: items.length};
    } else if (/\/api\/menu\/dishes\/(\d+)/.test(path)){
      var id = Number(path.match(/\/api\/menu\/dishes\/(\d+)/)[1]);
      var found = demoItems.filter(function(item){ return item.dish_id === id; })[0];
      body = found || null;
    }
    if (body === null) return false;
    setTimeout(function(){
      if (typeof opts.success === 'function') opts.success({statusCode: 200, data: body, header: {'content-type': 'application/json'}});
      if (typeof opts.complete === 'function') opts.complete({});
    }, 120);
    return true;
  }

  var wx = {
    request: function(opts){
      opts = opts || {};
      var method = String(opts.method || 'GET').toUpperCase();
      var target = rewriteUrl(opts.url || '');
      if (method === 'GET' && mockRespond(opts, target)) return;   // 演示数据只接管只读接口
      var init = {method: method, headers: opts.header || {}};
      if (method !== 'GET' && method !== 'HEAD'){
        init.body = typeof opts.data === 'string' ? opts.data
          : JSON.stringify(opts.data == null ? {} : opts.data);
      }
      fetch(rewriteUrl(opts.url || ''), init).then(function(res){
        return res.text().then(function(text){
          var data = text;
          try { data = JSON.parse(text); } catch (e) { /* 非 JSON 原样返回 */ }
          if (!res.ok){
            if (typeof opts.fail === 'function') opts.fail({statusCode: res.status, data: data, errMsg: 'request:fail'});
          } else {
            if (typeof opts.success === 'function') opts.success({statusCode: res.status, data: data, header: {}});
          }
          if (typeof opts.complete === 'function') opts.complete({});
        });
      }).catch(function(err){
        if (typeof opts.fail === 'function') opts.fail({errMsg: 'request:fail ' + String(err)});
        if (typeof opts.complete === 'function') opts.complete({});
      });
    },
    getStorageSync: function(key){
      try { return localStorage.getItem('mp:' + key) || ''; } catch (e) { return ''; }
    },
    setStorageSync: function(key, value){
      try { localStorage.setItem('mp:' + key, typeof value === 'string' ? value : JSON.stringify(value)); } catch (e) {}
    },
    removeStorageSync: function(key){ try { localStorage.removeItem('mp:' + key); } catch (e) {} },
    clearStorageSync: function(){ try { Object.keys(localStorage).forEach(function(k){ if (k.indexOf('mp:') === 0) localStorage.removeItem(k); }); } catch (e) {} },
    showToast: function(opts){ toast(opts && (opts.title || opts.content)); },
    hideToast: function(){},
    showLoading: function(){},
    hideLoading: function(){},
    showModal: function(opts){ toast(opts && (opts.content || opts.title)); if (opts && typeof opts.success === 'function') opts.success({confirm:true, cancel:false}); },
    navigateTo: function(opts){ go(stripQuery(opts && opts.url)); },
    redirectTo: function(opts){ go(stripQuery(opts && opts.url), true); },
    switchTab: function(opts){ go(stripQuery(opts && opts.url), true); },
    navigateBack: function(){ if (history.length > 1) history.back(); },
    reLaunch: function(opts){ go(stripQuery(opts && opts.url), true); },
    setNavigationBarTitle: function(opts){ if (opts && opts.title) titleEl.textContent = opts.title; },
    stopPullDownRefresh: function(){},
    login: function(opts){ if (opts && typeof opts.success === 'function') opts.success({code: 'preview-code', errMsg: 'login:ok'}); },
    getSystemInfoSync: function(){ return {windowWidth: 375, windowHeight: 592, pixelRatio: 2, platform: 'preview'}; },
    getSystemInfo: function(opts){ if (opts && typeof opts.success === 'function') opts.success(wx.getSystemInfoSync()); },
    canIUse: function(){ return false; },
    setClipboardData: function(opts){ if (opts && typeof opts.success === 'function') opts.success({}); }
  };

  function stripQuery(url){
    return String(url || '').replace(/^\//, '').split('?')[0];
  }

  // ---- 表达式与插值 ----
  function evalExpr(expr, scope){
    try {
      var fn = new Function('__scope', 'with(__scope){ return (' + expr + '); }');
      return fn(scope);
    } catch (e) { return undefined; }
  }
  function interp(text, scope){
    return String(text == null ? '' : text).replace(/\{\{([\s\S]*?)\}\}/g, function(_, expr){
      var value = evalExpr(expr, scope);
      if (value === undefined || value === null) return '';
      if (typeof value === 'object') return JSON.stringify(value);
      return String(value);
    });
  }
  function stripBraces(value){
    var match = String(value || '').match(/^\s*\{\{([\s\S]*)\}\}\s*$/);
    return match ? match[1] : null;
  }

  // ---- WXML → DOM ----
  var TAGS = {view:'div', text:'span', image:'img', button:'button', input:'input',
              picker:'div', form:'div', label:'label', navigator:'div', block:null,
              'scroll-view':'div', 'swiper':'div', 'swiper-item':'div', 'video':'div',
              'icon':'span', 'rich-text':'div', 'textarea':'textarea'};

  function camel(name){
    return name.replace(/-([a-z])/g, function(_, ch){ return ch.toUpperCase(); });
  }

  function bindEvents(el, src, scope){
    ['bindtap','catchtap','bind:tap','catch:tap'].forEach(function(spec){
      var attr = src.getAttribute(spec);
      if (attr) el.addEventListener('click', function(event){ fire(interp(attr, scope), event, {}); });
    });
    ['bindinput','catchinput','bind:input'].forEach(function(spec){
      var attr = src.getAttribute(spec);
      if (attr) el.addEventListener('input', function(event){
        fire(interp(attr, scope), event, {value: event.target.value, cursor: event.target.value.length});
      });
    });
    ['bindconfirm'].forEach(function(spec){
      var attr = src.getAttribute(spec);
      if (attr) el.addEventListener('keydown', function(event){
        if (event.key !== 'Enter') return;
        fire(interp(attr, scope), event, {value: event.target.value});
      });
    });
    ['bindchange','catchchange','bind:change'].forEach(function(spec){
      var attr = src.getAttribute(spec);
      if (attr) el.addEventListener('change', function(event){ fire(interp(attr, scope), event, {}); });
    });
  }

  function fire(name, event, detail){
    if (!ctx.def || typeof ctx.def[name] !== 'function') return;
    var dataset = {};
    var srcEl = event.currentTarget;
    Object.keys(srcEl.dataset || {}).forEach(function(key){ dataset[key] = srcEl.dataset[key]; });
    var payload = {
      type: event.type, timeStamp: Date.now(), detail: detail || {},
      currentTarget: {dataset: dataset, id: srcEl.id || ''},
      target: {dataset: dataset, id: srcEl.id || ''}
    };
    try { ctx.def[name].call(ctx, payload); }
    catch (err) { log('事件 ' + name + ' 出错：' + err.message); }
  }

  function makeElement(src, scope){
    var name = src.tagName.toLowerCase();
    var mapped = TAGS.hasOwnProperty(name) ? TAGS[name] : 'div';
    if (mapped === null){                       // <block> 只渲染子节点
      var frag = document.createDocumentFragment();
      walk(src, frag, scope);
      return frag;
    }
    var el = document.createElement(mapped);
    var attrs = Array.from(src.attributes);
    attrs.forEach(function(attr){
      var key = attr.name;
      if (key.indexOf('wx:') === 0) return;
      var raw = attr.value;
      var expr = stripBraces(raw);
      var value = expr === null ? interp(raw, scope) : evalExpr(expr, scope);
      if (key === 'class' || key === 'style'){
        var text = expr === null ? interp(raw, scope) : (value == null ? '' : String(value));
        if (text.trim()) el.setAttribute(key, text.trim());
        return;
      }
      if (key === 'src'){
        if (value){ el.setAttribute('src', value); }
        else if (mapped === 'img'){ el.className = (el.className + ' mp-img-empty').trim(); el.style.minWidth = '72px'; el.style.minHeight = '72px'; }
        return;
      }
      if (key === 'placeholder'){ el.setAttribute('placeholder', value == null ? '' : value); return; }
      if (key === 'value'){
        if (mapped === 'input' || mapped === 'textarea'){ el.value = value == null ? '' : value; }
        return;
      }
      if (key === 'disabled'){ if (value) el.setAttribute('disabled', 'disabled'); return; }
      if (key === 'type' && mapped === 'input'){ el.setAttribute('type', value === 'number' ? 'number' : 'text'); return; }
      if (key === 'hidden'){ if (value) el.style.display = 'none'; return; }
      if (key.indexOf('data-') === 0){
        el.dataset[camel(key.slice(5))] = value == null ? '' : String(value);
        return;
      }
      if (key === 'mode' || key === 'lazy-load' || key === 'confirm-type' || key === 'maxlength'){
        if (key === 'maxlength') el.setAttribute('maxlength', value == null ? '' : value);
        return;
      }
    });
    bindEvents(el, src, scope);
    walk(src, el, scope);
    return el;
  }

  function walk(srcParent, destParent, scope){
    var chain = null;                        // null=未进入条件链，'on'/'off'=当前链状态
    Array.from(srcParent.childNodes).forEach(function(node){
      if (node.nodeType === 3){
        var text = interp(node.nodeValue, scope);
        if (text.trim() !== '') destParent.appendChild(document.createTextNode(text));
        return;
      }
      if (node.nodeType !== 1) return;
      var src = node;
      var ifAttr = src.getAttribute('wx:if');
      var elifAttr = src.getAttribute('wx:elif');
      var elseAttr = src.getAttribute('wx:else');
      if (ifAttr !== null){
        chain = evalExpr(stripBraces(ifAttr) || ifAttr, scope) ? 'on' : 'off';
        if (chain === 'off') return;
      } else if (elifAttr !== null){
        if (chain !== 'off') return;
        var ok = evalExpr(stripBraces(elifAttr) || elifAttr, scope);
        chain = ok ? 'on' : 'off';
        if (!ok) return;
      } else if (elseAttr !== null){
        if (chain !== 'off') return;
        chain = 'on';
      } else {
        chain = null;
      }
      var forAttr = src.getAttribute('wx:for');
      if (forAttr !== null){
        var list = evalExpr(stripBraces(forAttr) || forAttr, scope);
        if (!Array.isArray(list)) list = [];
        var itemName = src.getAttribute('wx:for-item') || 'item';
        var indexName = src.getAttribute('wx:for-index') || 'index';
        list.forEach(function(value, index){
          var childScope = Object.create(scope);
          childScope[itemName] = value;
          childScope[indexName] = index;
          var made = makeElement(src, childScope);
          if (made) destParent.appendChild(made);
        });
        return;
      }
      var element = makeElement(src, scope);
      if (element) destParent.appendChild(element);
    });
  }

  function buildTree(wxml, data){
    var source = String(wxml || '').replace(/<([a-zA-Z][a-zA-Z0-9-]*)((?:[^>"']|"[^"]*"|'[^']*')*?)\/>/g, '<$1$2></$1>');
    var doc = new DOMParser().parseFromString('<div id="__root">' + source + '</div>', 'text/html');
    var root = doc.getElementById('__root');
    var holder = document.createElement('div');
    walk(root, holder, data);
    return holder;
  }

  // ---- setData / 生命周期 ----
  var ctx = {data: {}, def: null, setData: null};
  var renderQueued = false;

  function setPath(target, path, value){
    var parts = path.replace(/\[(\d+)\]/g, '.$1').split('.').filter(Boolean);
    var cursor = target;
    for (var i = 0; i < parts.length - 1; i++){
      var key = parts[i];
      if (cursor[key] == null || typeof cursor[key] !== 'object') cursor[key] = {};
      cursor = cursor[key];
    }
    cursor[parts[parts.length - 1]] = value;
  }

  function scheduleRender(){
    if (renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(function(){
      renderQueued = false;
      paint();
    });
  }

  function paint(){
    var scrollTop = screenEl.scrollTop;
    screenEl.innerHTML = '';
    try {
      screenEl.appendChild(buildTree(currentPage.wxml, ctx.data));
    } catch (err) {
      var fail = document.createElement('div');
      fail.style.padding = '16px';
      fail.style.color = '#b42318';
      fail.textContent = '页面渲染失败：' + err.message;
      screenEl.appendChild(fail);
    }
    screenEl.scrollTop = scrollTop;
    dataView.textContent = JSON.stringify(ctx.data, null, 2);
  }

  var currentPage = null;
  var stack = [];
  var pageDefs = {};

  function clone(value){
    try { return JSON.parse(JSON.stringify(value == null ? {} : value)); } catch (e) { return {}; }
  }

  // 模块只执行一次，但 Page() 的定义要留住：第二次进同一个页面时模块已在缓存里，
  // 不会再调用 Page()，所以按页面 key 缓存定义。
  function loadPageDef(key){
    if (pageDefs[key]) return pageDefs[key];
    var captured = null;
    var previous = Page;
    Page = function(def){ captured = def || {}; };
    try { makeRequire(key)(key); }
    catch (err) { log('页面脚本执行失败：' + err.message); }
    finally { Page = previous; }
    pageDefs[key] = captured || {data: {}};
    return pageDefs[key];
  }

  function go(key, replace){
    if (!byKey[key]){ log('页面不存在：' + key); return; }
    if (currentPage && !replace) stack.push(currentPage.key);
    var def = byKey[key];
    var definition = loadPageDef(key);
    currentPage = def;
    // 页面实例要以 Page() 定义做原型：页面里的 this.refreshMenu / this.applyFilter
    // 这些方法都在定义对象上，只挂 data/setData 的话 this 上取不到它们。
    ctx = Object.create(definition || {});
    ctx.data = clone(definition.data);
    ctx.def = definition;
    ctx.setData = function(patch){
      Object.keys(patch || {}).forEach(function(path){ setPath(ctx.data, path, patch[path]); });
      scheduleRender();
    };
    titleEl.textContent = def.title;
    backEl.hidden = stack.length === 0;
    selectEl.value = key;
    dataView.textContent = '{}';
    screenEl.innerHTML = '';
    paint();
    try { if (typeof definition.onLoad === 'function') definition.onLoad.call(ctx, {}); } catch (err) { log('onLoad 出错：' + err.message); }
    try { if (typeof definition.onShow === 'function') definition.onShow.call(ctx); } catch (err) { log('onShow 出错：' + err.message); }
  }

  function log(text){
    logEl.textContent = text;
  }

  RAW.pages.forEach(function(page){
    var option = document.createElement('option');
    option.value = page.key;
    option.textContent = page.title;
    selectEl.appendChild(option);
  });
  selectEl.addEventListener('change', function(){ go(selectEl.value, true); });
  document.getElementById('reload').addEventListener('click', function(){
    stack = [];
    go(selectEl.value, true);
  });
  var demoWrap = document.getElementById('demo-wrap');
  var demoToggle = document.getElementById('demo-toggle');
  if (demoItems.length){
    demoWrap.style.display = 'inline-flex';
    demoWrap.style.alignItems = 'center';
  } else {
    demoToggle.checked = false;
    demoOn = false;
  }
  demoToggle.addEventListener('change', function(){
    demoOn = !!demoToggle.checked;
    stack = [];
    go(selectEl.value, true);
  });
  document.getElementById('reset').addEventListener('click', function(){
    try { Object.keys(localStorage).forEach(function(k){ if (k.indexOf('mp:') === 0) localStorage.removeItem(k); }); } catch (e) {}
    toast('本地数据已清空');
    go(selectEl.value, true);
  });
  backEl.addEventListener('click', function(){
    var previous = stack.pop();
    if (previous) go(previous, true);
    backEl.hidden = stack.length === 0;
  });

  function esc(text){
    return String(text == null ? '' : text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  var classWarnEl = document.getElementById('class-warn');
  if (RAW.warnClasses && RAW.warnClasses.length){
    classWarnEl.style.display = 'block';
    classWarnEl.innerHTML = '<b>样式对不上：</b>WXML 里有 ' + RAW.warnClasses.length +
      ' 个 class 在 WXSS 里找不到定义 —— ' +
      RAW.warnClasses.slice(0, 14).map(function(name){ return '<code>' + esc(name) + '</code>'; }).join('、') +
      (RAW.warnClasses.length > 14 ? ' 等' : '') +
      '。这些类没有样式，页面元素就会挤成一团——问题在交付物自身的类名和 WXSS 对不上，改任意一边让名字一致即可（预览本身没渲染错）。';
  }

  hintEl.innerHTML = '离线预览：页面脚本是真的在跑（点按钮、输入、跳页都走页面自己的代码），' +
    '样式按 <b>rpx</b> 换算；接口请求打到本页同源的 <code>/api/*</code>，' +
    '后端没起来时按页面自己的失败分支显示。' +
    (demoItems.length
      ? '勾选「演示数据」时，只读接口（菜单列表/详情）用交付物自带测试里的样例数据回放，' +
        '<b>其余接口仍然打真实后端</b>，所以下单这类写操作会按页面自己的失败分支走。'
      : '<b>不伪造数据</b>。');

  // 支持用 #pages/menu/menu 直接定位到某一页，便于把某一页的链接发给别人。
  var initialKey = (location.hash || '').replace(/^#/, '');
  go(byKey[initialKey] ? initialKey : RAW.pages[0].key, true);
})();
</script>
</body></html>
"""
