"""W42：浏览器版存档 —— wasm 下走 localStorage，桌面版一个字节都不变。

## 为什么需要这个

网页版上线后有个只有"发给别人玩"才会暴露的问题：游戏把成绩和设置写成
JSON 文件，而浏览器里没有能留住的磁盘。写得进去，刷新即丢。表现是结算页
永远"新纪录"、菜单永远"暂无纪录"、每次重开都重新教一遍按键。

修法是加一条只在 `sys.platform == "emscripten"` 下生效的分支，改走
localStorage。这个测试钉四件事：

1. 桌面版行为不变：仍然写文件，webstore 全程不介入；
2. wasm 下 records / settings 真的走 localStorage，**一次文件都不碰**；
3. 往返内容一致（含 per_level 合并、taught 列表、语言、按键合并）；
4. localStorage 抛异常时静默降级，绝不把游戏带崩。

本地没有浏览器，所以用一个假的 platform 模块 + 假 localStorage 来跑这条
分支。它验证的是"我们的代码有没有正确调用那一层"；浏览器里的真实行为
仍然要上线后实测一次 —— 这两件事不能互相替代。
"""

import json
import os
import sys
import tempfile
import types
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sneak_ai.core import records  # noqa: E402
from sneak_ai.core import settings  # noqa: E402
from sneak_ai.core import webstore  # noqa: E402

FAIL = []

# 进 wasm 态之前先留好退路：真 platform 模块和真 sys.platform
REAL_PLATFORM_MOD = sys.modules.get("platform")
REAL_PLATFORM_STR = sys.platform


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"[OK] {name}")
    else:
        print(f"[FAIL] {name} {detail}")
        FAIL.append(name)


class FakeLS:
    """最小 localStorage：只实现 getItem / setItem，外加两个故障开关。

    故意不实现 removeItem / clear —— 我们的代码只该用到这两个方法，
    多实现一个就等于给"以后悄悄用了别的方法"留了后门。
    """

    def __init__(self):
        self.data = {}
        self.raise_on_set = False
        self.raise_on_get = False

    def getItem(self, key):
        if self.raise_on_get:
            raise RuntimeError("storage blocked")
        return self.data.get(key)

    def setItem(self, key, value):
        if self.raise_on_set:
            raise RuntimeError("quota exceeded")
        self.data[key] = value


def enter_web(ls: FakeLS) -> None:
    """把进程伪装成浏览器里的 wasm 环境。"""
    fake = types.ModuleType("platform")
    fake.window = types.SimpleNamespace(localStorage=ls)
    sys.modules["platform"] = fake
    sys.platform = "emscripten"


def leave_web() -> None:
    sys.platform = REAL_PLATFORM_STR
    if REAL_PLATFORM_MOD is None:
        sys.modules.pop("platform", None)
    else:
        sys.modules["platform"] = REAL_PLATFORM_MOD


def sample_record(score=612, levels=2) -> dict:
    return {
        "score": score,
        "time": 97.4,
        "spotted": 1,
        "kills": 0,
        "rank": "A",
        "when": "2026-12-09 17:20",
        "levels": levels,
        "style": [{"name": "潜行", "value": 120}],
        "style_total": 120,
    }


def test_desktop_untouched() -> None:
    """桌面版：webstore 全程不介入，成绩照旧落文件。"""
    old_file = records.RECORD_FILE
    tmp = Path(tempfile.gettempdir()) / "w42_desktop.json"
    try:
        records.RECORD_FILE = tmp
        check("桌面版 available() 为 False", webstore.available() is False)
        check("桌面版 get 返回 None", webstore.get("x") is None)
        check("桌面版 set 返回 False", webstore.set("x", "1") is False)

        records.submit(sample_record())
        check("桌面版仍然写出了文件", tmp.is_file())
        check("桌面版读回分数", records.load().get("score") == 612)
    finally:
        records.RECORD_FILE = old_file
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def test_wasm_records_roundtrip() -> None:
    """wasm：成绩进 localStorage，且一次文件都不碰。"""
    ls = FakeLS()
    old_path = records.path
    old_file = records.RECORD_FILE
    try:
        # path() 一旦被调用就炸 —— 用来证明 wasm 分支真的没走文件
        records.path = lambda: (_ for _ in ()).throw(
            AssertionError("wasm 下不该碰文件"))
        records.RECORD_FILE = None
        enter_web(ls)

        ok = records.submit(sample_record())
        check("wasm 下 submit 成功", ok is True)
        check("成绩进了 localStorage", webstore.RECORDS_KEY in ls.data)
        check("读回分数一致", records.load().get("score") == 612)
        check("读回时间戳", records.load().get("when") == "2026-12-09 17:20")

        # 单关纪录与整局纪录必须共存（写入口的合并逻辑与载体无关）
        records.submit_level(2, sample_record(score=300, levels=1))
        best = records.load()
        check("整局纪录没被单关成绩冲掉", best.get("score") == 612)
        check("单关纪录也在", records.level_best(best, 2).get("score") == 300)

        # 存档本体得是能被人读懂的 JSON，不是 repr
        raw = ls.data[webstore.RECORDS_KEY]
        check("存的是合法 JSON", isinstance(json.loads(raw), dict))
        check("中文没被转义成 \\u",
              "潜行" in raw, raw[:40])
    finally:
        leave_web()
        records.path = old_path
        records.RECORD_FILE = old_file


def test_wasm_settings_roundtrip() -> None:
    """wasm：音量/语言/已教提示都要记住，且按键合并不互相覆盖。"""
    ls = FakeLS()
    old_file = settings.SETTINGS_FILE
    try:
        settings.SETTINGS_FILE = None
        enter_web(ls)

        settings.save(muted=True, lang="en", taught={"move", "hide"})
        check("静音记住了", settings.load_muted() is True)
        check("语言记住了", settings.load_lang() == "en")
        check("教过的提示记住了",
              settings.load_taught() == {"move", "hide"})

        # 只改一项，别的不能被清空 —— 这正是"按 M 静音顺手把语言重置了"的坑
        settings.save(assist=True)
        check("改辅助模式没冲掉静音", settings.load_muted() is True)
        check("改辅助模式没冲掉语言", settings.load_lang() == "en")
        check("辅助模式生效", settings.load_assist() is True)
        check("教过的提示还在",
              settings.load_taught() == {"move", "hide"})
    finally:
        leave_web()
        settings.SETTINGS_FILE = old_file


def test_wasm_bad_data_is_empty() -> None:
    """localStorage 里躺着一坨不是 JSON 的东西：当没有，不许崩。"""
    ls = FakeLS()
    try:
        enter_web(ls)
        ls.data[webstore.RECORDS_KEY] = "这不是 json{{{"
        ls.data[webstore.SETTINGS_KEY] = "[1,2,3]"

        check("坏存档当没有记录", not records.load().get("score"))
        check("坏设置当未静音", settings.load_muted() is False)
        check("坏设置当中文", settings.load_lang() == "zh")
        check("坏设置当没教过", settings.load_taught() == set())

        # 坏数据不该阻止新成绩写入
        check("坏存档之后还能写新成绩",
              records.submit(sample_record()) is True)
    finally:
        leave_web()


def test_wasm_storage_failure_silent() -> None:
    """隐私模式 / 配额满：setItem 抛异常也不能把游戏带崩。"""
    ls = FakeLS()
    try:
        enter_web(ls)
        ls.raise_on_set = True
        ok = records.submit(sample_record())
        check("写失败返回 False 而不是抛异常", ok is False)
        settings.save(muted=True)  # 不该抛
        check("设置写失败也不抛", True)

        ls.raise_on_set = False
        ls.raise_on_get = True
        check("读失败返回空记录", not records.load().get("score"))
        check("读失败当未静音", settings.load_muted() is False)
    finally:
        leave_web()


def test_key_namespaced() -> None:
    """键名带前缀：同源下别的页面也在用 localStorage，不能裸奔。"""
    check("records 键带前缀", webstore.RECORDS_KEY.startswith("sneak_ai:"))
    check("settings 键带前缀", webstore.SETTINGS_KEY.startswith("sneak_ai:"))
    check("两个键不同", webstore.RECORDS_KEY != webstore.SETTINGS_KEY)


def main() -> int:
    test_desktop_untouched()
    test_wasm_records_roundtrip()
    test_wasm_settings_roundtrip()
    test_wasm_bad_data_is_empty()
    test_wasm_storage_failure_silent()
    test_key_namespaced()
    if FAIL:
        print(f"\nW42 失败 {len(FAIL)} 项：{FAIL}")
        return 1
    print("\nW42 全部通过：wasm 走 localStorage，桌面版没动，坏数据不崩")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
