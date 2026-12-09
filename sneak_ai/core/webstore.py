"""浏览器里的键值存储 —— 给 wasm 版兜住"刷新就没了"。

桌面版把 records.json / settings.json 写在磁盘上，关掉重开当然还在。
浏览器里没有能留住的磁盘：pygbag 的 Python 跑在 Emscripten 的内存文件系统上，
`open(path, "w")` 会成功，但页面一刷新就回到初始镜像 —— 写得进去，留不下来。

这不是推测，是查过的：
- 全项目 grep localStorage，0 处；
- pygbag 产物（cdn/ 与 play/）里 grep IDBFS 和 localStorage，也都是 0 处，
  也就是运行时既没挂持久化文件系统，也没替我们存过任何东西。

后果从玩家视角看是三件事：结算页永远显示"新纪录"、菜单永远"暂无纪录"、
每次重开都要重新教一遍按键。本地 exe 版完全正常，所以只有把网页版发给
别人玩的时候才会暴露。

这里只做一件事：把 `platform.window.localStorage` 包成 get / set。
**只在 emscripten 下启用**，桌面版仍然走文件 —— 否则桌面玩家升级一版
就会发现自己的纪录没了，那比不存更糟。

调用写法来自 pygbag 官方示例（wiki: handling-persistent-data-across-sessions）：

    from platform import window
    window.localStorage.setItem(key, value)
    window.localStorage.getItem(key)
"""

import sys

# 键名前缀：localStorage 按"源"共享，页面里只要还有别的东西也往 localStorage
# 写，不带前缀迟早撞名。前缀里带 sneak_ai 是为了这个站以后放别的东西也不冲突。
RECORDS_KEY = "sneak_ai:records"
SETTINGS_KEY = "sneak_ai:settings"


def available() -> bool:
    """当前是不是浏览器里的 wasm 环境。

    判 sys.platform 而不是"能不能 import window"：后者在桌面版要靠异常来
    判断，而异常会被下面每一层的 try 吞掉，一旦哪天真的出错，表现成
    "存档悄悄不工作了"，很难查。平台判断是一次性的、确定的。
    """
    return sys.platform == "emscripten"


def _local_storage():
    """拿到 localStorage 代理；拿不到返回 None。

    延迟 import：桌面版的标准库 platform 没有 window 属性，import 那一行
    就抛 ImportError，而这个模块在桌面版每次启动都会被 records / settings
    调到 —— 放模块顶层会把整个游戏带崩。
    """
    try:
        from platform import window
        return window.localStorage
    except Exception:
        return None


def get(key: str):
    """读一个字符串；没有、读失败、空串，一律返回 None。

    返回 None 而不是空串，是为了让调用方只写一种判断（`if not raw`），
    不必区分"没存过"和"存了个空的"—— 对存档来说这两件事没有区别。
    """
    if not available():
        return None
    ls = _local_storage()
    if ls is None:
        return None
    try:
        value = ls.getItem(key)
    except Exception:
        return None
    if value is None:
        return None
    # pygbag 的 JS 代理有时给回包装对象而不是 str，统一 str() 一次，
    # 否则后面的 json.loads 会收到一个不认识的东西。
    text = str(value)
    return text or None


def set(key: str, value: str) -> bool:
    """写一个字符串；成功返回 True。

    失败不抛异常：隐私模式、配额满（约 5 MB）、浏览器策略禁用存储，都会在
    setItem 这里抛。存档丢了不致命，让它把游戏带崩才致命 —— 而且崩的位置
    会是"通关那一瞬间"，玩家只会看到窗口消失。
    """
    if not available():
        return False
    ls = _local_storage()
    if ls is None:
        return False
    try:
        ls.setItem(key, str(value))
    except Exception:
        return False
    return True
