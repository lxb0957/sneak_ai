"""主菜单：一启动就进战场，对第一次玩的人来说太粗暴了。

GitHub 上点进来试玩的人，前 10 秒决定他关不关标签页 —— 他需要的是
"这是个什么游戏 / 我要按什么 / 从哪开始"，而不是立刻被 21 个哨兵包夹。

菜单只有一屏，每一行都在回答一个问题：
- 标题 + 一句话 → 这是什么游戏；
- 最佳纪录 → "有人打通过"，给目标感；
- 操作摘要 → 我现在该按什么；
- 关卡选择 → 我想看的是哪一关。

**关卡选择是给评审开的一条路，不是难度菜单。** 五关串起来是一条行动，
但在第 4 关只有 25% 胜率的情况下，"必须先打通四关才能看到第 5 关"等于
让绝大多数第一次点开的人永远看不到这一版真正做的东西。所以每一关都能直接进，
只是从第 2 关起步的局不写进最佳纪录 —— 存档是玩家唯一的数据，
不能让"跳关 35 秒打完"变成一条刷不掉的假纪录（这条规则原本就写在
`_handle_scoring` 里，给 `--level` 用的，这里只是把它搬到界面上）。
"""

import math

import pygame

from .. import constants as C
from . import records
from . import levels as L
from . import i18n
from .ui import TextCache, font

_BG = (14, 16, 20)
_DIM = (140, 150, 162)
_FAINT = (86, 94, 106)
_TEXT = (226, 232, 240)

# 背景遮罩：把地图压到"只剩轮廓"的程度，文字才压得住
# 太亮 → 字和墙缝混在一起；太暗 → 和一整块纯黑没区别（白做）
# 现在文字有卡片兜着，遮罩可以退到 172：地图重新成为"背景"，
# 而不是被压成一片黑。
_BG_VEIL = (7, 9, 13, 172)


class Menu:
    """主菜单画面与输入。self.active 为 False 时进入游戏。"""

    def __init__(self, best: dict, sel: int = 0, assist: bool = False):
        self.active = True
        self.tc = TextCache()
        self.best = best
        self.sel = max(0, min(int(sel), len(L.LEVELS) - 1))
        # 辅助模式开关。菜单只是"改一个布尔"，落盘和生效都在 Game 里 ——
        # 菜单不读存档也不建世界，它连 pygame 之外的东西都不该碰。
        self.assist = bool(assist)
        # draw() 把每块文字的落点记下来。菜单是唯一没人审计的界面，
        # 而它恰好被"多加一行就顶到回车提示上"坑过一次（见下面 rows 的注释）。
        self.rects = []
        # 左右箭头的可点区域：(rect, ±1)。第一帧之前点鼠标也不能崩。
        self._arrows = []
        # 背景图（当前选中关卡的地图剪影）。None = 退化成纯色底，
        # 所以菜单在没有图形环境/截图脚本里单独跑也不会崩。
        self.bg = None
        self._veil = None

    def set_background(self, surf) -> None:
        """换背景图。传 None 立刻回到纯色底。

        为什么背景由 Game 注入而不是菜单自己生成：菜单不建世界、不读关卡数据 ——
        这条边界是刻意的（见模块文档）。菜单只负责"把给它的图铺开并压暗"。
        """
        self.bg = surf

    # ---- 关卡选择 ----
    @property
    def cleared(self) -> int:
        """最佳纪录里打到过第几关（0 = 一关都没通）。"""
        return max(0, min(int(self.best.get("levels") or 0), len(L.LEVELS)))

    def move(self, step: int, sfx) -> None:
        n = len(L.LEVELS)
        if n < 2:
            return
        new = max(0, min(self.sel + step, n - 1))
        if new != self.sel:
            self.sel = new
            sfx.play("pickup", cooldown=0.03, volume=0.28)

    def status_text(self) -> str:
        """选关行右边那句小字：这一关通关没有、本关最佳多少。

        跳关现在**会**记本关成绩（以前是整局都不记，练十遍没反馈），
        但整局总榜仍然只认从第 1 关起步的那一条 —— 这两件事不一样，
        所以这里只说"本关"，"不计总榜"那句放在底部，别把中间这行撑爆。
        """
        row = records.level_best(self.best, self.sel)
        best = f"本关最佳 {row['score']} 分" if row else ""
        if self.sel == 0:
            return f"正式开局 · {best}" if best else "正式开局"
        if self.sel < self.cleared:
            return f"已通关 · {best}" if best else "已通关"
        return f"未通关 · {best}" if best else "未通关 · 可试玩"

    def handle_event(self, ev, sfx) -> None:
        if ev.type == pygame.KEYDOWN:
            if ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                self.active = False
            elif ev.key == pygame.K_LEFT:
                self.move(-1, sfx)
            elif ev.key == pygame.K_RIGHT:
                self.move(1, sfx)
            elif ev.key == pygame.K_m:
                sfx.toggle_mute()
                from . import settings
                settings.save(sfx.muted)
            elif ev.key == pygame.K_l:
                # L = language。切完立刻落盘：下次进来还是这个语言，
                # 否则英文玩家每次开游戏都要重新按一次（和静音同一个毛病）。
                i18n.set_lang(i18n.other_lang())
                from . import settings
                settings.save(lang=i18n.lang())
                sfx.play("pickup", cooldown=0.03, volume=0.28)
            elif ev.key == pygame.K_a:
                # A = assist。不占用方向键 / 回车 / M / ESC 中的任何一个。
                self.assist = not self.assist
                sfx.play("pickup", cooldown=0.03, volume=0.28)
        elif ev.type == pygame.MOUSEBUTTONDOWN:
            # 点在箭头附近 = 换关；点别处 = 开局。箭头被画成可点的样子，
            # 就不能点下去反而直接进游戏 —— 那是最容易让人骂一句的交互。
            for rect, step in self._arrows:
                if rect.collidepoint(ev.pos):
                    self.move(step, sfx)
                    return
            self.active = False

    def foot_text(self, muted: bool) -> str:
        """底部那行小字：音效开关、退出，以及跳关时的成绩范围说明。

        单独抽出来是为了能被测试断言。菜单的文案规则和选关规则一样，
        都属于"说错了玩家就误解"的东西，不该只活在 draw() 里的一个 f-string 中。
        """
        lang_name = "中文" if i18n.lang() == i18n.ZH else "EN"
        foot = (f"M 音效：{'开' if not muted else '关'}    "
                f"A 辅助：{'开' if self.assist else '关'}    "
                f"L 语言：{lang_name}    ESC 退出")
        if self.assist:
            foot += "    · 辅助模式不记纪录"
        if self.sel > 0:
            foot += "    · 跳关只记本关成绩，不进总榜"
        return foot

    def draw(self, screen, muted: bool, t: float) -> None:
        W, H = screen.get_width(), screen.get_height()
        if self.bg is not None:
            self._draw_background(screen, W, H, t)
        else:
            screen.fill(_BG)
        self.rects = []

        def blit(surf, center, name):
            rect = surf.get_rect(center=center)
            screen.blit(surf, rect)
            self.rects.append((name, rect))
            return rect

        n = len(L.LEVELS)
        lv = L.LEVELS[self.sel]

        # ============ 1. 量 ============
        # 每块先渲染出来、量高度，再决定位置。之前是 `H//2 - 116`、`H//2 + 40`
        # 这样一路钉死：没有纪录时"一句话"和"操作表"之间会留一个 57 像素的
        # 空洞，而有了"本关最佳"之后中间那行又会挤到选关行上。菜单没人审计，
        # 这类错只会静静地摆在那儿（见 test_w25 为什么存在）。
        title = self.tc.get("title", "潜 行 协 议", 52, (238, 226, 198),
                            bold=True)
        sub = self.tc.get("sub", "STEALTH PROTOCOL", 17, _FAINT)

        # 辅助模式写在标题下面这句里，而不是只藏在底栏：底栏是"设置",
        # 这一行是"这一局会发生什么"。打开辅助之后就压着回车键开局的人，
        # 至少会在这一行上看到"敌人更弱、成绩不记"。
        desc_text = f"{n} 处设施，一趟走完。"
        if self.assist:
            desc_text += "　· 辅助：敌人更弱，成绩不记"
        desc = self.tc.get(("desc", self.assist), desc_text, 19,
                           (255, 196, 140) if self.assist else _DIM)

        # 最佳纪录：有就展示，给"能通关"的暗示；没有就不占地方
        best = None
        if self.best.get("score"):
            line = (f"最佳纪录  {self.best.get('score', 0)} 分 · "
                    f"{self.best.get('time', 0)} 秒 · "
                    f"{self.best.get('rank', '-')} 评级")
            when = records.when_label(self.best)
            if when:
                line += f"  ·  {when}"
            legacy = records.legacy_label(self.best, n)
            if legacy:
                line += f"  ·  {legacy}"
            best = self.tc.get("best", line, 18, (255, 215, 140))

        rows = [
            "WASD 移动 · Shift 潜行 · Space 冲刺 · 左键 射击",
            "Q / 右键 投石 · Tab 整张地图 · F1 AI 视图",
            "E 拉总闸（第 4 关） · 可捡弹药 / 石子 / 护盾",
        ]
        ctrl = [self.tc.get(f"ctrl_{i}", line, 16, _DIM)
                for i, line in enumerate(rows)]

        label = f"第 {self.sel + 1} 关 · {lv.name}"
        s1 = self.tc.get(("sel", self.sel), label, 19, _TEXT, bold=True)
        s2 = self.tc.get(("sel_st", self.sel, self.cleared),
                         self.status_text(), 15, _FAINT)
        # pad 是箭头和文字之间的空隙。原来两者是贴着画的（箭头占 16px，
        # 文字从 x+16 开始），文字短的时候看不出来，加了"本关最佳 XXX 分"
        # 之后整行变长，贴在一起就显得挤。左右各留 8px，两边对称。
        gap, arrow_w, pad = 14, 16, 8
        sel_w = arrow_w * 2 + pad * 2 + s1.get_width() + gap + s2.get_width()
        sel_h = max(s1.get_height(), s2.get_height())

        pulse = 150 + 90 * (0.5 + 0.5 * math.sin(t * 2.4))
        go = self.tc.get(("go", self.sel),
                         f"回车 潜入第 {self.sel + 1} 关", 24, (120, 240, 190),
                         bold=True).copy()
        go.set_alpha(int(pulse))

        # ============ 2. 排 ============
        # 间距按"信息分组"给，不按行数给：标题组（标题/英文名/一句话）、
        # 纪录、操作表（三行是一组）、选关、开始。
        stack = [(title, 0, "title"), (sub, 12, "sub"), (desc, 22, "desc")]
        if best is not None:
            stack.append((best, 16, "best"))
        for i, s in enumerate(ctrl):
            stack.append((s, 26 if i == 0 else 6, "ctrl"))

        body_h = sum(s.get_height() + g for s, g, _k in stack)
        body_h += (30 if best is not None else 34) + sel_h    # 选关行前的留白
        body_h += 26 + go.get_height()                        # 回车提示
        top = (H - body_h) // 2 - 8

        # ============ 3. 卡片 ============
        # 文字直接压在地图剪影上时，墙块和字的竖笔画会互相干扰 —— 不是读不出，
        # 是"看起来没做完"。一层薄底板把这一列字收成一个东西，
        # 顺带把"这里有内容"和"背景只是背景"分清楚。
        max_w = max([s.get_width() for s, _g, _k in stack]
                    + [sel_w, go.get_width()])
        pad_x, pad_y = 62, 38
        panel = pygame.Rect(0, 0, min(W - 24, max_w + pad_x * 2),
                            body_h + pad_y * 2)
        panel.midtop = (W // 2, top - pad_y)
        plate = pygame.Surface(panel.size, pygame.SRCALPHA)
        # 半透明底板在这套配色里等于没有：卡片和压暗后的地图是同一个黑，
        # 边缘分不出来，字就又变成"浮在空中"。做到接近不透明之后，
        # 卡片才真的像一张盖在地图上的纸 —— 地图留在四周，不进正文。
        pygame.draw.rect(plate, (11, 14, 19, 240), plate.get_rect(),
                         border_radius=8)
        screen.blit(plate, panel.topleft)
        pygame.draw.rect(screen, (62, 71, 86), panel, 1, border_radius=8)

        y = top
        for surf, g, name in stack:
            y += g
            blit(surf, (W // 2, y + surf.get_height() // 2), name)
            y += surf.get_height()

        # ---- 关卡选择 ----
        y += 30 if best is not None else 34
        cy = y + sel_h // 2
        # 左右各一个箭头图形，比"← →"两个字更像可以按的东西
        x = (W - sel_w) // 2
        self._arrows = []
        if n > 1:
            for sign in (-1, 1):
                ax = x if sign < 0 else x + sel_w - arrow_w
                tip = ax + (6 if sign < 0 else 10)
                back = ax + (12 if sign < 0 else 4)
                pygame.draw.polygon(screen, (168, 178, 192), [
                    (tip, cy), (back, cy - 8), (back, cy + 8)])
                self._arrows.append(
                    (pygame.Rect(ax - 6, cy - 14, arrow_w + 12, 28), sign))
        r1 = s1.get_rect(midleft=(x + arrow_w + pad, cy))
        screen.blit(s1, r1)
        self.rects.append(("sel_label", r1))
        r2 = s2.get_rect(midleft=(r1.right + gap, cy))
        screen.blit(s2, r2)
        self.rects.append(("sel_status", r2))
        y += sel_h

        # 回车提示随呼吸微亮：菜单里唯一该动的东西
        y += 26
        blit(go, (W // 2, y + go.get_height() // 2), "go")

        # 底栏：音效开关、语言，以及跳关时的成绩范围说明。
        # 它固定在屏幕底部而不是跟着卡片走 —— 那是"设置"，不是"内容"。
        blit(self.tc.get("mute", self.foot_text(muted), 15, _FAINT),
             (W // 2, H - 40), "mute")

    def _draw_background(self, screen, W: int, H: int, t: float) -> None:
        """铺地图剪影 + 压暗遮罩。

        为什么不做成"模糊虚化"：这个游戏的全部视觉语言都是硬边像素，
        虚化的背景会像另一款游戏。压暗到只剩轮廓，既保住像素感，
        又不会和前景那几行字抢注意力。

        平移幅度刻意做得很小（±12px、约 20 秒一个来回）：
        背景是"活着的"，但看一眼文字不会被它带走视线。
        """
        bw, bh = self.bg.get_size()
        dx = int(math.sin(t * 0.055) * 12)
        dy = int(math.cos(t * 0.042) * 9)
        if bw > W:
            x = max(-(bw - W), min(0, -(bw - W) // 2 + dx))
        else:
            x = (W - bw) // 2
        if bh > H:
            y = max(-(bh - H), min(0, -(bh - H) // 2 + dy))
        else:
            y = (H - bh) // 2
        screen.blit(self.bg, (x, y))

        if self._veil is None or self._veil.get_size() != (W, H):
            self._veil = pygame.Surface((W, H), pygame.SRCALPHA)
            self._veil.fill(_BG_VEIL)
        screen.blit(self._veil, (0, 0))
