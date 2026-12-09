"""HUD：把"玩家看不到但 AI 知道的信息"翻译成可读的界面。

设计原则（潜行游戏的关键）：
1. 玩家必须能判断"我现在安全吗"—— 所以有暴露度条 + 状态文字 + 屏幕边缘红光；
2. 玩家必须能判断"敌人在想什么"—— 所以敌人头顶有 ? / ! 气泡；
3. 信息不能多到变成雷达 —— 所以只给"状态"，不给敌人的规划路径。
"""

import math

import pygame

from .. import constants as C
from ..ai.coordination import Role
from . import records
from . import levels as L
from .ui import TextCache, draw_bar, draw_panel, render

# 结算页的设计尺寸：整张卡片是按 1280x960 的固定像素间距排的（标题 cy-258、
# 评级章 cy-150、提示贴底 44）。窗口比它矮太多时按设计尺寸画好再整体缩放，
# 而不是维护两套版式。
END_DESIGN = (1280, 960)
END_FALLBACK_H = 700        # 低于这个高度才走缩放（1024x768 仍用原生版式）
END_CARD_W = 620            # 结算卡片的宽度：够放下最长的一行失败原因折成两行

# 底栏：4 块等宽、等间隙、铺满左右边距。
# 之前四块的 x 是手写的 12 / 252 / 412 / 596，宽度 232 / 156 / 176 / 150 ——
# 于是间隙是 8 / 4 / 8 三种，右缘停在 746，1280 宽的屏幕上右边空出 534px。
# 单看每块都"没错"，排在一起就是一条歪的、断在三分之二处的横带。
BAR_SLOTS = 4
BAR_GAP = 8
BAR_MARGIN = 12
BAR_H = 50


def _row_y(surf) -> int:
    """把一段文字竖直居中到底栏的单行中线上。

    底栏四块里三块是单行的（弹药/投石/无护盾），文字的落点原本各写各的
    （H-42、H-46、H-46），结果"弹药"比子弹低 6 像素、比另外两块低 4 像素。
    逐块看没错，并排读就是"这几块没对齐"。从中线算，改字号也不会再跑。

    注意这里必须**在调用时**读 C.WINDOW_H：写成模块级常量的话，窗口尺寸
    一变（审计会依次切 1280x960 / 1024x768 / …）它仍然是导入时的那个值，
    底栏会整块掉到屏幕外。
    """
    return C.WINDOW_H - 37 - surf.get_height() // 2


def bar_slot(i: int) -> pygame.Rect:
    """底栏第 i 块的矩形（i = 0..3）。宽度按窗口算，不写死。"""
    total = C.WINDOW_W - BAR_MARGIN * 2 - BAR_GAP * (BAR_SLOTS - 1)
    w = total // BAR_SLOTS
    x = BAR_MARGIN + i * (w + BAR_GAP)
    return pygame.Rect(x, C.WINDOW_H - BAR_H - 12, w, BAR_H)


class HUD:
    def __init__(self):
        self.tc = TextCache()
        self.fps_smooth = 60.0
        self._overlay = None
        self._tip: str = ""
        self._tip_left: float = 0.0
        self._tip_life: float = 1.0
        self._tip_age: float = 0.0
        # 复盘页的版式缓存：块的位置由"总高度反推"算出来，内容不变就不该
        # 每帧重算一遍（还要新建六七个临时 Surface）。存的是 brief **对象
        # 本身**，用 is 比较 —— 换了一局 brief 会被重建，缓存自然失效。
        self._rv_src = None
        self._rv_rect = None
        self._rv_placed: list = []
        self._review_canvas = None
        # 结算页版式缓存（签名 + 块清单 + 卡片高度），见 _end_layout
        self._end_sig = None
        self._end_blocks: list = []
        self._end_card_h = 0

    def show_tip(self, text: str, life: float = 4.0) -> None:
        """引导提示：一次只显示一条，新的直接顶掉旧的。"""
        self._tip = text
        self._tip_life = life
        self._tip_left = life
        self._tip_age = 0.0

    # ============ 主 HUD ============
    def draw(self, screen, world, player, t: float, dt: float, muted: bool) -> None:
        self.fps_smooth += (1.0 / max(dt, 1e-6) - self.fps_smooth) * 0.05
        self._draw_status_panel(screen, world)
        self._draw_power(screen, world)
        self._draw_exposure(screen, world, t)
        self._draw_stamina(screen, player)
        self._draw_ammo(screen, player)
        self._draw_stones(screen, player)
        self._draw_shield(screen, player)
        self._draw_center_notice(screen, world, t, muted)
        self._draw_tip(screen, dt)
        self._draw_hint(screen)

    def _draw_status_panel(self, screen, world) -> None:
        box = pygame.Rect(12, 12, 322, 128)
        draw_panel(screen, box, alpha=185)

        # 关卡号并进目标行，不另起一行：状态面板是定高的（12,12,322,128），
        # 四行已经排满，加第五行要么压到下面的"尸体已暴露"，要么整块重排。
        # 前缀只有"第N关｜"四个多字，20px 字号下约 70px，放得下。
        # 辅助模式的角标并进目标行：状态面板是定高的，四行已经排满，
        # 再插一行就会压到"尸体已暴露"。前缀只多 6 个字（20px 下约 60px），
        # 目标行本来就有余量，且它必须**常驻** —— 玩家不能打着打着忘了
        # "这一局不算纪录"，结算页看到"暂无新纪录"才知道。
        head = "辅助｜" if getattr(world, "assist", False) else ""
        tag = (head + f"第{world.level_index + 1}关｜"
               if world.level_name else head + "目标：")
        if world.state == C.STATE_INFILTRATE:
            # 多节点关卡要把"还剩几个"写出来：只写"潜入数据终端"会让玩家
            # 拿完第一个之后以为该撤了，然后发现撤离点不亮（第 3 关的常见困惑）。
            total = len(world.terminals)
            if total > 1:
                left = len(world.remaining())
                goal, gcol = tag + f"数据节点 {total - left}/{total}", C.COL_TERMINAL
            else:
                goal, gcol = tag + "潜入数据终端", C.COL_TERMINAL
        else:
            goal, gcol = tag + "返回撤离点", C.COL_EXFIL
        screen.blit(
            self.tc.get("goal", goal, 20, gcol, bold=True), (26, 22)
        )

        line = f"用时 {world.elapsed:6.1f}s    被发现 {world.spotted} 次"
        screen.blit(self.tc.get("time", line, 18, C.COL_TEXT), (26, 52))

        chasing = sum(1 for e in world.enemies if e.alive and e.role != Role.PATROL)
        alive = sum(1 for e in world.enemies if e.alive)
        downed = len(world.enemies) - alive
        # "在岗 18/21" 而不是"哨兵 21"：玩家真正关心的是"还有几个人挡着路"，
        # 总数只在开局有意义，打起来之后它是废话。
        line2 = (f"在岗 {alive}/{len(world.enemies)}    追击/包抄 {chasing}"
                 + (f"    倒地 {downed}" if downed else ""))
        screen.blit(self.tc.get("count", line2, 18, C.COL_TEXT_DIM), (26, 78))

        # 尸体被同僚发现：这是"开枪"的即时代价，必须写出来，
        # 否则玩家只会感觉"杀完之后突然到处都有人"，学不到"要躲着杀"。
        if world.bodies_found:
            extra = f"尸体已暴露 {world.bodies_found} 次"
            screen.blit(self.tc.get("body", extra, 16, (255, 122, 110)), (26, 104))

        # 报警倒计时**不在这块面板里**：它原来是右对齐到面板内缘、y 在 22 和 46
        # 之间二选一，而 46 那一档正好压在 y=52 的"用时/被发现"行上 ——
        # 实测两块文字在 x=223~226、y=52~68 叠了 3x16 像素，读起来是
        # "被发现 0 次全图警觉 19s"。现在挪到屏幕顶部中央，接在警报横幅
        # 淡出之后（见 _draw_center_notice），语义上也更顺：横幅是"发生了"，
        # 胶囊是"还在持续"。

    def _draw_power(self, screen, world) -> None:
        """总闸状态条：只在有闸的关卡出现（前三关一行都不多画）。

        为什么值得单独占一条：这条信息是有时效的 —— 黑灯还剩几秒决定
        玩家"再摸一个补给"还是"马上走"。塞进已经排满四行的状态面板里，
        它就会变成角落里的小字，而这是整关最需要随时能瞄一眼的数字。
        """
        if not world.power:
            return
        unused = sum(1 for n in world.power if not n.get("used"))
        if world.in_blackout:
            text = f"断电 {world.blackout_left:4.1f}s · 哨兵视野 ×{world.blackout_view:.2f}"
            col = (120, 220, 150)
        elif unused:
            text = f"总闸 {unused}/{len(world.power)} · 靠近按 E"
            col = (255, 196, 96)
        else:
            text = "总闸已用尽 · 剩下的路只能靠等"
            col = (150, 142, 132)
        # 接在暴露条（12,140,322,52 → 底边 192）下面，不压它
        box = pygame.Rect(12, 198, 322, 28)
        draw_panel(screen, box, alpha=160)
        screen.blit(self.tc.get("power", text, 16, col, bold=True), (24, 204))

    def _draw_exposure(self, screen, world, t: float) -> None:
        """暴露度条：全场最高可疑度。这是玩家判断"能不能动"的唯一依据。"""
        box = pygame.Rect(12, 140, 322, 52)
        draw_panel(screen, box, alpha=170)

        threat = world.threat
        if threat < C.SUSPICION_CURIOUS:
            color, label = C.COL_SAFE, "暴露"
        elif threat < C.SUSPICION_CONFIRM:
            color, label = C.COL_SUSPECT, "起疑"
        else:
            color, label = C.COL_DANGER, "已被发现"

        # 标签宽度随字体/文案变化，所以进度条位置按实际文字宽度算，
        # 否则换个字体（或"已被发现"这种长标签）就会跟条子叠在一起。
        # 16px 而非 17px：这块面板只有 52px 高，要塞下"标签 + 进度条 + 状态行"
        # 三行，17px 的标签行高 23 会把状态行顶出面板底边。
        label_surf = self.tc.get("exp_label", label, 16, color, bold=True)
        screen.blit(label_surf, (26, 148))
        bar_x = 26 + label_surf.get_width() + 10
        bar = pygame.Rect(bar_x, 151, max(60, box.right - 14 - bar_x), 12)
        draw_bar(screen, bar, threat, color)

        # 阈值刻度：0.35 起疑 / 0.70 确认 —— 让玩家知道"还差多少被发现"
        for ratio in (C.SUSPICION_CURIOUS, C.SUSPICION_CONFIRM):
            x = bar.x + int(bar.width * ratio)
            pygame.draw.line(screen, (16, 18, 22), (x, bar.y), (x, bar.bottom), 1)

        if world.seeing:
            # 带上复数的处理：1 个说"哨兵"，多个说"哨兵们"，中文不该出现"1 个哨兵们"
            n = world.seeing
            note, ncol = f"{n} 个哨兵正看着你" if n > 1 else "有哨兵正看着你", C.COL_DANGER
        elif threat >= C.SUSPICION_CURIOUS:
            note, ncol = "有哨兵在找你", C.COL_SUSPECT
        else:
            note, ncol = "未被察觉", C.COL_TEXT_DIM
        # 13px + y=172：16px 粗体标签占 148~170，13px 行高 18，
        # 172+18=190 正好收在面板底边 192 之内。整块面板的纵向预算 =
        # 6(上边距) + 22(标签) + 2(间隙) + 18(状态行) + 4(下边距) = 52。
        screen.blit(self.tc.get("seeing", note, 13, ncol), (26, 172))

    def _draw_stamina(self, screen, player) -> None:
        box = bar_slot(0)
        draw_panel(screen, box, alpha=170)
        ratio = player.stamina / C.STAMINA_MAX
        if ratio > 0.5:
            color = (110, 200, 255)
        elif ratio > 0.2:
            color = C.COL_SUSPECT
        else:
            color = C.COL_DANGER
        label = self.tc.get("stam_label", "体力", 16, C.COL_TEXT)
        screen.blit(label, (box.x + 14, C.WINDOW_H - 56))
        # 条从标签右缘一直拉到面板内缘：底栏是"一眼扫过去"的东西，
        # 条越长越容易看出还剩多少。原来的固定 152px 在 1280 宽下只占了
        # 面板的一半，右半边空着 —— 四块并排时那种空会连成一条缝。
        bar_x = max(box.x + 64, box.x + 14 + label.get_width() + 10)
        draw_bar(screen, pygame.Rect(bar_x, C.WINDOW_H - 53,
                                     box.right - 14 - bar_x, 12), ratio, color)
        if player.sprinting:
            screen.blit(self.tc.get("sprint", "冲刺中 · 噪音大", 13, C.COL_SUSPECT),
                        (box.x + 14, C.WINDOW_H - 32))
        elif ratio < 0.05:
            screen.blit(self.tc.get("tired", "力竭 · 停下恢复", 13, C.COL_DANGER),
                        (box.x + 14, C.WINDOW_H - 32))

    def _draw_ammo(self, screen, player) -> None:
        """弹药：8 发画成 8 颗子弹。

        和石子用同一种"实体计数"而不是数字 —— 玩家在紧张时要的是
        "还剩两发"这个量，不是"2"这个符号。打空时整块面板变红。
        """
        # 槽位数必须按**上限**画（AMMO_CAP），不是按初始携带量：
        # 沿途能补给到 8 发，面板还只画 5 格的话，玩家捡满了也看不出来。
        slots = max(C.WEAPON_AMMO, C.AMMO_CAP)
        box = bar_slot(1)
        draw_panel(screen, box, alpha=170)
        left = player.ammo
        color = C.COL_TEXT if left > 0 else C.COL_DANGER
        label = self.tc.get(f"ammo_label_{left > 0}", "弹药" if left else "空仓",
                            17, color)
        screen.blit(label, (box.x + 14, _row_y(label)))
        # 子弹**右对齐**到面板内缘：四块底栏里，标签在左、读数在右，
        # 这样不管标签是"弹药"还是 "EMPTY"，子弹的右边缘都停在同一条线上，
        # 扫视时不会因为语言切换而左右跳。
        step = 11
        first = box.right - 14 - (slots - 1) * step - 5
        if first < box.x + 14 + label.get_width() + 8:
            # 窄窗口（800x600）里放不下就往左挤，别压住标签
            step = max(7, (box.right - 14 - (box.x + 14 + label.get_width() + 8))
                       // max(1, slots - 1))
            first = box.right - 14 - (slots - 1) * step - 5
        for i in range(slots):
            cx = first + i * step
            cy = C.WINDOW_H - 37
            rect = pygame.Rect(cx, cy - 7, 5, 15)
            if i < left:
                pygame.draw.rect(screen, (206, 176, 104), rect, border_radius=2)
                pygame.draw.rect(screen, (246, 226, 170),
                                 (cx, cy - 7, 5, 4), border_radius=2)
            else:
                pygame.draw.rect(screen, (58, 62, 70), rect, 1, border_radius=2)

    def _draw_stones(self, screen, player) -> None:
        """石子余量：把"还剩几次主动干扰"直接画成实体圆点。

        不用数字而用圆点：玩家在紧张时需要的是"还有 2 个"这种一眼即得的量，
        而不是读一个数字。用完时标签变红，同样是一眼。
        """
        # 同样按上限（STONE_CAP）画槽位，能补给到 5 颗就得看得见 5 格
        slots = max(C.STONE_COUNT, C.STONE_CAP)
        box = bar_slot(2)
        draw_panel(screen, box, alpha=170)
        left = player.stones
        label = "投石" if left > 0 else "用尽"
        color = C.COL_TEXT if left > 0 else C.COL_DANGER
        label_surf = self.tc.get(f"stone_label_{left > 0}", label, 17, color)
        screen.blit(label_surf, (box.x + 14, _row_y(label_surf)))
        # 圆点右对齐（理由同弹药）
        step = 20
        first = box.right - 14 - 6 - (slots - 1) * step
        if first - 6 < box.x + 14 + label_surf.get_width() + 8:
            step = max(13, (box.right - 14 - 6 - (box.x + 14
                                                  + label_surf.get_width() + 8))
                       // max(1, slots - 1))
            first = box.right - 14 - 6 - (slots - 1) * step
        for i in range(slots):
            cx = first + i * step
            cy = C.WINDOW_H - 37
            if i < left:
                pygame.draw.circle(screen, (196, 188, 170), (cx, cy), 6)
                pygame.draw.circle(screen, (236, 230, 216), (cx - 2, cy - 2), 2)
            else:
                pygame.draw.circle(screen, (60, 65, 74), (cx, cy), 6, 1)

    def _draw_shield(self, screen, player) -> None:
        """护盾：用一个六边形 + 文字，而不是"盾 1"这种抽象数字。

        护盾只在被抓住的瞬间生效，是整局最关键的一张牌 ——
        它必须是玩家余光里一直在的状态，不能藏在菜单里。
        没拿到时画成暗的轮廓：让玩家知道"地图上有这个东西"，而不是完全没有概念。
        """
        box = bar_slot(3)
        draw_panel(screen, box, alpha=170)
        held = getattr(player, "shield", 0) > 0
        color = C.COL_PICKUP_SHIELD if held else (96, 104, 116)
        sh_lab = self.tc.get(f"shield_label_{held}",
                             "护盾" if held else "无护盾", 17, color)
        screen.blit(sh_lab, (box.x + 14, _row_y(sh_lab)))
        # 六边形也右对齐，和子弹、圆点共用同一条右边界
        cx, cy = box.right - 26, C.WINDOW_H - 37
        pts = []
        for i in range(6):
            a = math.pi / 6 + i * math.pi / 3
            pts.append((cx + math.cos(a) * 11, cy + math.sin(a) * 11))
        if held:
            pygame.draw.polygon(screen, C.COL_PICKUP_SHIELD, pts, 2)
            pygame.draw.circle(screen, C.COL_PICKUP_SHIELD, (cx, cy), 4, 1)
        else:
            pygame.draw.polygon(screen, (80, 86, 96), pts, 1)

    def _draw_center_notice(self, screen, world, t: float, muted: bool) -> None:
        """屏幕顶部中央：报警横幅 / 当前处境。"""
        # 结算页会铺满整屏，横幅/处境文字必须让位。这条检查原来写在
        # 横幅**之后**（只管"潜行中"那行），于是过关瞬间如果警报还在响，
        # 横幅会压在结算卡片顶上；窗口矮一点（1024x768）就直接穿过标题。
        if world.state in (C.STATE_VICTORY, C.STATE_DEFEAT):
            return

        if world._alert_timer > 0:
            a = min(1.0, world._alert_timer / 1.0)
            # 窄窗口（1366x768 笔记本会降到 896x672）里，38px 的横幅左沿会扎进
            # 左上角那摞面板（12,12 起到 226）。先缩字号，缩了还压就整体下移。
            size = 38 if C.WINDOW_W >= 1100 else 26
            txt = self.tc.get(f"alert_banner_{size}", "警报 · 敌人已警觉", size,
                              (255, 118, 96), bold=True)
            txt.set_alpha(int(255 * a))
            rect = txt.get_rect(center=(C.WINDOW_W // 2, 86))
            # 加一块深色底板：纯红字压在深灰地板上对比度太低，远处根本读不出来
            plate = rect.inflate(52, 20)
            if plate.left < 340:       # 340 = 左上角面板右沿 334 + 一点缝
                rect = txt.get_rect(center=(C.WINDOW_W // 2, 238 + plate.h // 2))
                plate = rect.inflate(52, 20)
            bg = pygame.Surface(plate.size, pygame.SRCALPHA)
            bg.fill((12, 14, 18, int(150 * a)))
            screen.blit(bg, plate.topleft)
            pygame.draw.rect(screen, (150, 40, 34), plate, 1, border_radius=4)
            screen.blit(txt, rect)
            return

        # 横幅淡出之后，同一个位置换成倒计时胶囊：玩家要知道封锁还剩几秒
        # 才能决定"等它过去"还是"趁现在冲"。它原来挤在左上角状态面板里，
        # 和"用时/被发现"那一行叠字 —— 位置换了，信息一条没少。
        if world.alert and world.alert_left > 0:
            left = world.alert_left
            color = (255, 120, 100) if left > 5 else (255, 190, 90)
            txt = self.tc.get("alert_pill", f"全图警觉 {left:.0f}s", 20, color,
                              bold=True)
            rect = txt.get_rect(center=(C.WINDOW_W // 2, 86))
            plate = rect.inflate(38, 14)
            bg = pygame.Surface(plate.size, pygame.SRCALPHA)
            bg.fill((14, 12, 14, 205))
            pygame.draw.rect(bg, (*color, 190), bg.get_rect(), width=1,
                             border_radius=plate.h // 2)
            screen.blit(bg, plate.topleft)
            screen.blit(txt, rect)

        if world.state != C.STATE_INFILTRATE and world.state != C.STATE_EXFILTRATE:
            return

        # 持续的处境文字（随暴露度变色 + 轻微呼吸）
        # 不能贴着底边居中：W11 加了护盾面板（x 596~746），居中在 640 的文字
        # 正好压住"护盾"标签。抬到底栏上方，与面板错开。
        threat = world.threat
        if threat >= C.SUSPICION_CONFIRM:
            text, color = "暴露！快找掩体", C.COL_DANGER
            alpha = 200 + int(55 * (0.5 + 0.5 * math.sin(t * 9)))
        elif threat >= C.SUSPICION_CURIOUS:
            text, color = "有人在起疑…", C.COL_SUSPECT
            alpha = 220
        else:
            text, color = "潜行中", (150, 215, 188)
            # 130 太淡：压在深色地板上几乎看不见。有底板兜底后
            # 200 已经足够"低调"，同时保证一眼读得到。
            alpha = 200
        surf = self.tc.get("notice", text, 22, color, bold=True)
        surf = surf.copy()
        surf.set_alpha(alpha)
        rect = surf.get_rect(center=(C.WINDOW_W // 2, C.WINDOW_H - 96))
        # 底部这行字直接压在地板上，"潜行中"那种低饱和绿在暖色地板上几乎消失。
        # 底板透明度**不跟着文字走**：文字可以淡（它是状态，不该抢戏），
        # 但底板必须够实，否则"淡淡的一层灰"叠在深色地板上等于没画。
        #
        # 形状从"方角 + 10px 内边距"改成胶囊：原来那块方板在底栏上方孤零零
        # 悬着，看着像一个没接线的按钮。圆角 + 细边之后它才读作"状态标签"，
        # 而不是"可以点的东西"。
        plate = rect.inflate(38, 12)
        bg = pygame.Surface(plate.size, pygame.SRCALPHA)
        bg.fill((10, 12, 16, 168))
        pygame.draw.rect(bg, (*color, 90), bg.get_rect(), width=1,
                         border_radius=plate.h // 2)
        screen.blit(bg, plate.topleft)
        screen.blit(surf, rect)

        if muted:
            m = self.tc.get("muted", "已静音 (M)", 15, C.COL_TEXT_DIM)
            screen.blit(m, (C.WINDOW_W - m.get_width() - 18, C.WINDOW_H - 26))

    def _tip_rect(self):
        """引导气泡的落点。结算页要用它来避让，所以单独抽出来算。

        两边必须走同一个函数：以前结算页用 18px 量"最佳纪录"的宽度，
        浮动气泡却是 16px 画的，估算就永远对不上，避让也就永远差一点。
        """
        if not self._tip:
            return None
        surf = self.tc.get("tip", self._tip, 16, (208, 220, 234))
        return surf.get_rect(center=(C.WINDOW_W // 2, C.WINDOW_H - 138))

    def _draw_tip(self, screen, dt: float) -> None:
        """上下文引导提示：资源不是白送的，走近了才教你怎么用。

        位置在处境文字上方，避开底栏面板；前 0.3 秒淡入、最后 0.6 秒淡出。
        """
        if self._tip_left <= 0.0 or not self._tip:
            return
        self._tip_left -= dt
        # 用独立的"已显示时长"计时，不要从剩余时长反推：
        # 之前写 age = life - left，第一帧 age≈0.017s，正好落进"淡入 0.3 秒"
        # 分支，alpha 被算成 14 —— 文字几乎全透明，玩家只看到一块底板。
        self._tip_age += dt
        alpha = 255
        if self._tip_age < 0.3:
            alpha = int(255 * self._tip_age / 0.3)
        elif self._tip_left < 0.6:
            alpha = int(255 * max(0.0, self._tip_left) / 0.6)
        surf = self.tc.get("tip", self._tip, 16, (208, 220, 234))
        surf = surf.copy()
        surf.set_alpha(max(0, min(255, alpha)))
        rect = self._tip_rect()
        plate = rect.inflate(24, 10)
        bg = pygame.Surface(plate.size, pygame.SRCALPHA)
        # 底板不随淡入淡出变透明（理由同处境文字）：文字可以淡，
        # 但底板一淡就等于没画。用固定 190 让提示在出现期间始终读得清。
        bg.fill((10, 12, 16, 190))
        pygame.draw.rect(bg, (86, 100, 122, 220), bg.get_rect(),
                         width=1, border_radius=5)
        screen.blit(bg, plate.topleft)
        screen.blit(surf, rect)

    def _draw_hint(self, screen) -> None:
        """常驻快捷键提示：**不画**。

        试过三个位置都失败：顶部居中压状态面板、顶部右对齐压小地图、
        底部右侧压引导提示。根本原因是它"永远是最大的一块文字"，
        而屏幕上任何一条横带都塞不下它。

        教训是：**常驻的说明书本身就是噪声**。键位在主菜单第一屏就写全了，
        玩家真忘了可以 ESC 回菜单看一眼 —— 不需要在战斗画面上
        长期占一条 500px 宽的横带。
        """
        return


    # ============ 屏幕边缘危险指示 ============
    def draw_threat_markers(self, screen, cam, world, t: float) -> None:
        """追击中的敌人不在视野内时，在屏幕边缘画一个指向它的箭头。

        这是"被包抄"这种协同 AI 行为的可感知化 —— 否则玩家只会觉得
        "怎么突然有人从背后出现"，而不是"他们在包围我"。

        W12 扩展：**起疑但还没确认**的哨兵也画，但用较小的弱箭头。
        原因：玩家最难判断的就是"我已经被瞄上了、但还没被锁定"这一档，
        而它恰恰是最该马上躲的时刻。只标追兵等于"火烧起来才报警"。
        """
        cx, cy = C.WINDOW_W / 2, C.WINDOW_H / 2
        margin = 40
        for e in world.enemies:
            if not e.alive:
                continue
            confirmed = e.role != Role.PATROL
            curious = e.suspicion >= C.SUSPICION_CURIOUS
            if not (confirmed or curious):
                continue
            sx, sy = cam.world_to_screen(e.x, e.y)
            if 0 <= sx <= C.WINDOW_W and 0 <= sy <= C.WINDOW_H:
                continue
            dx, dy = sx - cx, sy - cy
            if dx == 0 and dy == 0:
                continue
            ang = math.atan2(dy, dx)
            hw = C.WINDOW_W / 2 - margin
            hh = C.WINDOW_H / 2 - margin
            kx = hw / abs(dx) if abs(dx) > 1e-6 else 1e9
            ky = hh / abs(dy) if abs(dy) > 1e-6 else 1e9
            k = min(kx, ky)
            px, py = cx + dx * k, cy + dy * k

            if confirmed:
                color = C.COL_ROLE.get(e.role.value, C.COL_ENEMY)
                size = 13
                base_alpha = 90
                span = 120
            else:
                # 起疑：暗黄、小一号、更淡 —— 明确区分"在找你"和"冲你来"
                color = C.COL_SUSPECT
                size = 9
                base_alpha = 45
                span = 80
            pulse = 0.55 + 0.45 * math.sin(t * 6.0)
            tip = (px + math.cos(ang) * size, py + math.sin(ang) * size)
            left = (px + math.cos(ang + 2.4) * size, py + math.sin(ang + 2.4) * size)
            right = (px + math.cos(ang - 2.4) * size, py + math.sin(ang - 2.4) * size)
            arrow = pygame.Surface((int(size * 3), int(size * 3)), pygame.SRCALPHA)
            local = [(x - px + size * 1.5, y - py + size * 1.5) for x, y in (tip, left, right)]
            pygame.draw.polygon(arrow, (*color, int(base_alpha + span * pulse)), local)
            screen.blit(arrow, (px - size * 1.5, py - size * 1.5))

    # ============ 结算页 ============
    def _defeat_reason(self, world) -> str:
        """把"被抓"翻译成一句能学到东西的话。

        三档信息，优先给最有指导性的那个：
        1. 谁抓的（角色）—— 巡逻兵/追兵/包抄，区别直接说明"你踩的是巡逻线还是已被锁定"；
        2. 从哪个方向来 —— 告诉玩家该回头看；
        3. 抓住你时它有多近 —— 0.6 格，等于贴着。
        全部拿不到就返回空串，不硬编一句废话。
        """
        e = getattr(world, "captured_by", None)
        p = world.player
        if e is None or p is None:
            return ""
        role_name = {"patrol": "巡逻哨兵", "chase": "追兵", "flank": "包抄手",
                     "search": "搜索队"}.get(e.role.value, "哨兵")
        dx, dy = e.x - p.x, e.y - p.y
        # 方位必须写成"它在你的哪一边"，不能写成"从哪侧抓住你"：
        # 后者主语含糊，玩家会理解反（以为是自己从东边走过去）。
        if abs(dx) > abs(dy):
            where = "东边" if dx > 0 else "西边"
        else:
            where = "南边" if dy > 0 else "北边"
        if e.role.value == "patrol" and e.suspicion < C.SUSPICION_CONFIRM:
            why = "它还没确认你的位置，是你在它眼皮底下走过去了"
        else:
            why = "它已经盯着你，直到把你堵住"
        return f"{role_name}从你{where}贴上来抓住了你 —— {why}"

    def _progress_text(self, world) -> str:
        """失败时的"你走到哪了"：比一个 0 分更能告诉玩家"就差一点"。"""
        if getattr(world, "has_data", False):
            return "已拿到数据 · 回撤途中"
        if world.state == C.STATE_DEFEAT and world.elapsed <= 0.1:
            return "刚开局"
        return "潜入途中"

    def draw_end(self, screen, world, best: dict, new_record: bool, t: float,
                 best_label: str = "最佳纪录") -> None:
        """结算页是静态的（只有"新纪录"在闪），所以遮罩和文字全部走缓存，
        不要在停留的这几秒里每帧重新渲染一遍。

        `best_label` 由调用方决定拿哪条纪录：正式局是跨五关的"最佳纪录"，
        跳关局是这一关的"本关最佳"。文案跟着数据走，而不是让结算页
        自己猜"这个 dict 是哪一种"——它没有足够的信息去猜。

        缩放与否**由卡片自身的实际高度决定**，不再用固定的窗口高度阈值：
        卡片高度随内容变（拿到几项风格分、有没有新纪录），最坏情况 781px，
        768 高的笔记本窗口里只剩 5px 余量 —— 那种"刚好塞进去"是最容易
        在别的字号/语言下崩掉的版式。量出来放不下就整页等比缩。
        """
        _blocks, need_h = self._end_layout(world, best, new_record, best_label)
        if need_h + 48 > C.WINDOW_H or END_CARD_W + 48 > C.WINDOW_W:
            self._draw_end_scaled(screen, world, best, new_record, t, best_label)
            return
        self._draw_end_card(screen, world, best, new_record, t, best_label)

    def _draw_end_scaled(self, screen, world, best: dict, new_record: bool,
                         t: float, best_label: str = "最佳纪录") -> None:
        """矮窗口：按设计尺寸画到离屏画布，再等比缩进窗口。

        结算页是**纵向堆叠的固定像素版式**（标题在 cy-258、评级章在 cy-150、
        提示贴底 44），窗口矮到 672（1366x768 笔记本降级后的尺寸）时，标题会
        顶出上沿、并被左上角的状态面板啃掉一角。重排一版小尺寸版式要动上百个
        偏移量，收益不匹配：等比缩小整张卡片，字号缩到 0.7 倍仍然可读，
        信息和 1280x960 完全一致。
        """
        W, H = END_DESIGN
        canvas = pygame.Surface(END_DESIGN, pygame.SRCALPHA)
        old = (C.WINDOW_W, C.WINDOW_H)
        C.WINDOW_W, C.WINDOW_H = W, H      # 卡片里的居中/贴底都读这两个常量
        try:
            self._draw_end_card(canvas, world, best, new_record, t, best_label)
        finally:
            C.WINDOW_W, C.WINDOW_H = old
        k = min(C.WINDOW_W / W, C.WINDOW_H / H)
        scaled = pygame.transform.smoothscale(canvas, (int(W * k), int(H * k)))
        screen.blit(scaled, scaled.get_rect(
            center=(C.WINDOW_W // 2, C.WINDOW_H // 2)))

    def _wrap_text(self, text: str, size: int, color, max_w: int) -> list:
        """按像素宽度折行。中文没有空格可断，只能逐字量。

        失败原因是一整句话（"巡逻哨兵从你东边贴上来抓住了你 —— 它还没确认
        你的位置，是你在它眼皮底下走过去了"），17px 下宽 580px。在 1280 的
        屏幕上放得下，但它是一条**横贯屏幕的细线**，读起来不像台词，
        更像一行日志。折成两行之后，它才回到"结算页在跟你说话"的位置。
        """
        lines, cur = [], ""
        for ch in str(text):
            trial = cur + ch
            if cur and render(trial, size, color).get_width() > max_w:
                lines.append(cur)
                cur = ch
            else:
                cur = trial
        if cur:
            lines.append(cur)
        return lines

    def _end_layout(self, world, best: dict, new_record: bool, best_label: str):
        """把结算页排成一张带真实行高的块清单，并算出卡片尺寸。

        为什么改成"先量后画"：原来这一页是一串 `cy-258`、`cy-150`、`cy+4`
        的硬编码偏移，行数一变（拿到几项风格分、有没有新纪录、是不是失败）
        就靠一堆手算的 nudge 去躲底栏 —— 躲得过来，但每改一次都是在赌。
        现在所有块按顺序往下堆，卡片高度由内容反推，加一行不用动任何偏移量。

        返回值有缓存：结算页是静态的，同一局的版式不该每帧重算
        （折行要逐字渲染几十次，60fps 下那个开销是看得见的）。
        """
        victory = world.state == C.STATE_VICTORY
        bonus = world.style_bonus() if victory else []
        penalised = victory and world.style_total() < sum(v for _, v in bonus)
        sig = (world.state, round(world.elapsed, 1), world.spotted, world.kills,
               world.bodies_found, world.score() if victory else -1,
               tuple(bonus), penalised, bool(new_record),
               best.get("score") if best else None, best_label)
        if self._end_sig == sig and self._end_blocks:
            return self._end_blocks, self._end_card_h

        if victory:
            title, tcol = "任务完成", (120, 240, 190)
            rank = world.rank()
            rcol = {"S": (255, 215, 0), "A": (120, 240, 190),
                    "B": (120, 200, 255), "C": (200, 200, 200)}[rank]
        else:
            title, tcol = "任务失败", (255, 84, 64)
            rank, rcol = "-", (200, 200, 200)

        W = END_CARD_W
        inner = W - 88                     # 左右各 44 的内边距
        # (surface, 上方间距, 落点方式)：center = 水平居中，full = 内容区左对齐
        blocks = [(self.tc.get("end_title", title, 56, tcol, bold=True), 0, "center")]

        if victory:
            blocks.append((self.tc.get("end_rank", rank, 96, rcol, bold=True),
                           12, "center"))
            blocks.append((self.tc.get("end_rank_label", "评级", 15,
                                       (138, 148, 164)), 6, "center"))
        else:
            reason = self._defeat_reason(world)
            if reason:
                for i, line in enumerate(self._wrap_text(reason, 17,
                                                         (255, 170, 150), inner)):
                    blocks.append((self.tc.get(f"end_reason_{i}", line, 17,
                                               (255, 170, 150)),
                                   20 if i == 0 else 3, "center"))

        # 分隔线：标题区和数据区之间要有一道，否则"任务完成"和下面那张表
        # 会读成一段连续的文本
        rule = pygame.Surface((inner, 1), pygame.SRCALPHA)
        rule.fill((*tcol, 46))
        blocks.append((rule, 20, "full"))

        stats = []
        # 辅助模式放第一行：结算页是"这一局的结果"，而"这一局不算数"
        # 比用时/被发现都更该先读到。
        if getattr(world, "assist", False):
            stats.append(("辅助模式", "开 · 不计纪录"))
        stats += [("用时", f"{world.elapsed:.1f} 秒"),
                  ("被发现", f"{world.spotted} 次"),
                  ("击倒", f"{world.kills} 人")]
        # 只在真发生过时才占一行：S 档玩家不该看到"尸体暴露 0 次"
        if world.bodies_found:
            stats.append(("尸体暴露", f"{world.bodies_found} 次"))
        # 得分只在通关时显示。失败也给分是错的：得分衡量的是"完成任务的效率"，
        # 任务没完成就没有效率可言 —— 而且"被秒抓却拿 880 分"比 0 分更像 bug。
        stats.append(("得分", str(world.score())) if victory
                     else ("进度", self._progress_text(world)))
        for i, (label, value) in enumerate(stats):
            l = self.tc.get(f"stat_l{i}", label, 18, (146, 156, 172))
            v = self.tc.get(f"stat_v{i}", value, 21, C.COL_TEXT, bold=True)
            h = max(l.get_height(), v.get_height())
            row = pygame.Surface((inner, h), pygame.SRCALPHA)
            # 标签右对齐到中线、数值左对齐到中线：数值列左对齐时小数点
            # 对不齐，比较大小的动作要重新数位数。
            row.blit(l, l.get_rect(midright=(inner // 2 - 14, h // 2)))
            row.blit(v, v.get_rect(midleft=(inner // 2 + 14, h // 2)))
            blocks.append((row, 16 if i == 0 else 8, "full"))

        if bonus:
            blocks.append((self.tc.get("style_head", "风格分", 14,
                                       (132, 142, 158)), 18, "center"))
            for i, (name, val) in enumerate(bonus):
                blocks.append((self.tc.get(f"style_{i}", f"{name}  +{val}", 16,
                                           (140, 208, 178)), 5, "center"))
            if penalised:
                # 出现了反向扣分（反复被同一人发现）：单独说清楚，
                # 否则玩家会算不明白"分项加起来对不上总分"
                blocks.append((self.tc.get("style_pen", "反复被发现  −40", 16,
                                           (232, 128, 118)), 5, "center"))

        rule2 = pygame.Surface((inner, 1), pygame.SRCALPHA)
        rule2.fill((120, 130, 148, 40))
        blocks.append((rule2, 20, "full"))

        # 最佳纪录：**有分数才显示**。原来只判 `if best:`，而 best 是
        # records.load() 的返回值 —— 一局没打过时它是
        # {"style":…, "levels":0, "per_level":{}}，非空但没有任何成绩，
        # 于是页面上印出"最佳纪录 0 分 · 0 秒 · - 评级"。
        # 那不是"没有纪录"，那是坏数据。
        if best and best.get("score"):
            text = (f"{best_label}  {best.get('score', 0)} 分  ·  "
                    f"{best.get('time', 0)} 秒  ·  {best.get('rank', '-')} 评级")
            when = records.when_label(best)
            if when:
                text += f"  ·  {when}"
            legacy = records.legacy_label(best, len(L.LEVELS))
            if legacy:
                text += f"  ·  {legacy}"
            blocks.append((self.tc.get("end_best", text, 17, (255, 215, 140)),
                           0, "center"))
        else:
            blocks.append((self.tc.get("end_best", f"{best_label}  暂无", 17,
                                       (118, 128, 144)), 0, "center"))

        if new_record and victory:
            blocks.append((self.tc.get("end_new", "★ 新纪录 ★", 24,
                                       (255, 226, 120), bold=True), 10, "new"))

        # 提示从亮黄降到"沙色"：它原来和标题同一种视觉重量，
        # 一页上有两样最亮的东西，眼睛会先落在"按什么键"上。
        blocks.append((self.tc.get("end_hint",
                                   "TAB 复盘    ·    R 再来一局    ·    ESC 回主菜单",
                                   18, (198, 190, 154)), 22, "center"))

        total = sum(s.get_height() + gap for s, gap, _k in blocks)
        # 只算高度、不在这里定位：卡片画在哪个窗口尺寸下由调用方决定
        # （原生 or 先画到 1280x960 再缩），版式本身与窗口无关。
        self._end_sig, self._end_blocks, self._end_card_h = sig, blocks, total + 76
        return blocks, self._end_card_h

    def _draw_end_card(self, screen, world, best: dict, new_record: bool,
                       t: float, best_label: str = "最佳纪录") -> None:
        if self._overlay is None or self._overlay.get_size() != (C.WINDOW_W, C.WINDOW_H):
            self._overlay = pygame.Surface((C.WINDOW_W, C.WINDOW_H), pygame.SRCALPHA)
            self._overlay.fill((0, 0, 0, 196))
        screen.blit(self._overlay, (0, 0))

        blocks, card_h = self._end_layout(world, best, new_record, best_label)
        rect = pygame.Rect(0, 0, END_CARD_W, card_h)
        rect.center = (C.WINDOW_W // 2, C.WINDOW_H // 2)
        cx = rect.centerx

        # 卡片：比原来那层纯文字多一个容器。没有它的时候，标题和数字是直接
        # 浮在游戏画面上的，左上角还杵着"在岗 17/17" —— 一页账算得像弹幕。
        draw_panel(screen, rect, alpha=234)
        # 顶部一条 3px 强调线：绿=通关、红=失败，缩到 0.6 倍也认得出
        tcol = (120, 240, 190) if world.state == C.STATE_VICTORY else (255, 84, 64)
        pygame.draw.rect(screen, tcol, (rect.x + 2, rect.y + 1, rect.w - 4, 3),
                         border_radius=2)

        y = rect.y + 38
        for surf, gap, kind in blocks:
            y += gap
            if kind == "full":
                screen.blit(surf, (rect.x + 44, y))
            elif kind == "new":
                # "新纪录"是这一页上唯一会动的东西：别的都在报数，它在庆祝
                pulse = 0.55 + 0.45 * math.sin(t * 5)
                s = surf.copy()
                s.set_alpha(int(120 + 135 * pulse))
                screen.blit(s, s.get_rect(center=(cx, y + surf.get_height() // 2)))
            else:
                screen.blit(surf, surf.get_rect(
                    center=(cx, y + surf.get_height() // 2)))
            y += surf.get_height()

    # ============ 复盘页（结算页按 TAB）============
    def draw_review(self, screen, brief: dict, t: float) -> None:
        """复盘页：逐关拆解 + 关键时刻。

        为什么不和结算页共用一套偏移量：结算页的行数是固定的（用时/被发现/
        击倒/得分），复盘页的行数随"打了几关""抓到几个瞬间"变，钉死偏移迟早
        撞上第四条。所以这里**先量后画** —— 所有块渲染完、算出总高度，再从
        垂直中心往上铺。窗口比设计尺寸小时整页等比缩（和结算页同一个策略），
        缩到 0.8 倍仍然可读，而重排一版小尺寸版式的收益不匹配。
        """
        if self._overlay is None:
            self._overlay = pygame.Surface((C.WINDOW_W, C.WINDOW_H), pygame.SRCALPHA)
            self._overlay.fill((0, 0, 0, 185))
        screen.blit(self._overlay, (0, 0))

        W, H = END_DESIGN
        if self._review_canvas is None or self._review_canvas.get_size() != END_DESIGN:
            self._review_canvas = pygame.Surface(END_DESIGN, pygame.SRCALPHA)
        canvas = self._review_canvas
        canvas.fill((0, 0, 0, 0))

        rect, placed = self._review_layout(brief)
        draw_panel(canvas, rect, alpha=208)
        for surf, pos in placed:
            canvas.blit(surf, pos)

        # 只在需要时缩放；不放大（像素风的字放大只会糊，且原生 1:1 最清楚）
        k = min(C.WINDOW_W / W, C.WINDOW_H / H, 1.0)
        if k >= 0.999 and (C.WINDOW_W, C.WINDOW_H) == END_DESIGN:
            screen.blit(canvas, (0, 0))
        else:
            scaled = pygame.transform.smoothscale(canvas, (int(W * k), int(H * k)))
            screen.blit(scaled, scaled.get_rect(
                center=(C.WINDOW_W // 2, C.WINDOW_H // 2)))

    # 三列之间的两道空隙。34/30 是"够分开、又不至于读成两张表"的距离。
    _RV_G1 = 34
    _RV_G2 = 30

    def _review_layout(self, brief: dict):
        """把所有块排好位置，返回 (面板矩形, [(surface, (x, y))])。

        单独一个函数是为了**能测**：`test_w30` 直接检查"任意两块不重叠、
        整页在设计尺寸内"，不用截图也不用眼看。版式错了是静默的 ——
        文字叠字不会报错，只会让人读不懂。

        两条硬规矩，改版式时别破：

        1. 列宽按内容量出来，不写死。原来三列钉在 660 宽的透明板上，
           内容只用到 300 多，右边三百多像素是一整片空 —— 面板跟着
           那块空板子一起宽，整页看着像"没写完"。
        2. 整页共用一条左边缘。改成按内容量宽之后，如果每块各自居中，
           列就不再对齐（宽度不同的块中心对齐，左边缘必然错开）。
           所以：先算出一列的宽度 `col_w`，所有正文块左对齐到同一条线，
           标题/副标题/脚注在这条线围成的区间里居中。
        """
        if self._rv_src is brief and self._rv_placed:
            return self._rv_rect, self._rv_placed

        W, H = END_DESIGN
        levels = brief.get("levels") or []
        events = brief.get("events") or []
        done = bool(levels) and bool(levels[-1].get("completed"))

        # ---- 1. 量列宽 ----
        h0 = self.tc.get("rv_h0", "关卡", 14, (120, 130, 145))
        h1 = self.tc.get("rv_h1", "用时", 14, (120, 130, 145))
        h2 = self.tc.get("rv_h2", "本关发生", 14, (120, 130, 145))
        rows = [(self._review_name(row), self._review_time(row),
                 self._review_cnt(row)) for row in levels]
        evs = [(self.tc.get(f"rv_et{i}", f"{float(when):.1f}s", 18,
                            (255, 215, 140), bold=True),
                self.tc.get(f"rv_el{i}", str(label), 18, (226, 232, 240)))
               for i, (when, label) in enumerate(events)]

        c1 = max([h0.get_width()] + [r[0].get_width() for r in rows])
        # 第二列是数字列：右边缘必须对齐，所以宽度取"最宽的那个"
        c2 = max([h1.get_width()] + [r[1].get_width() for r in rows]
                 + [e[0].get_width() for e in evs])
        c3 = max([h2.get_width()] + [r[2].get_width() for r in rows]
                 + [e[1].get_width() for e in evs])
        # 空事件那句"没什么可记的"也得算进去，否则它会顶出面板
        noev = self.tc.get("rv_noev", "这一局没有触发任何值得记录的事件",
                           16, C.COL_TEXT_DIM)
        c3 = max(c3, noev.get_width())

        x2 = c1 + self._RV_G1 + c2          # 第二列右边缘
        x3 = x2 + self._RV_G2               # 第三列左边缘
        col_w = x3 + c3

        # ---- 2. 按量好的列宽拼块 ----
        blocks = []          # (surface, 上方留白, 对齐方式)
        blocks.append((self.tc.get("rv_title", "复 盘", 42, (226, 232, 240),
                                   bold=True), 0, "center"))
        sub = (f"{'通关' if done else '失败'} · 累计 "
               f"{float(brief.get('elapsed', 0.0)):.1f} 秒 · {len(levels)} 关")
        blocks.append((self.tc.get("rv_sub", sub, 17, C.COL_TEXT_DIM), 4,
                       "center"))

        blocks.append((self._review_label("rv_sec1", "逐关", col_w), 20, "left"))
        blocks.append((self._review_header(h0, h1, h2, col_w, x2, x3), 4,
                       "left"))
        for name, when, cnt in rows:
            blocks.append((self._review_row(name, when, cnt, col_w, x2, x3), 3,
                           "left"))

        blocks.append((self._review_label("rv_sec2", "关键时刻", col_w), 22,
                       "left"))
        if evs:
            for i, (t, s) in enumerate(evs):
                blocks.append((self._review_event(t, s, col_w, x2, x3), 3,
                               "left"))
        else:
            blocks.append((noev, 6, "left"))

        blocks.append((self.tc.get("rv_foot",
                                   "TAB 返回结算    ·    R 再来一局    ·    ESC 回主菜单",
                                   17, (255, 255, 120)), 24, "center"))

        # ---- 3. 竖直堆叠 ----
        total = sum(s.get_height() + gap for s, gap, _a in blocks)
        y = max(16, (H - total) // 2)
        # 正文列宽取所有块的较大者：脚注比表格宽时，表格不能被挤得换行
        col_span = max(col_w, max(s.get_width() for s, _g, _a in blocks))
        left = (W - col_span) // 2
        placed = []
        for surf, gap, align in blocks:
            y += gap
            x = left if align == "left" else left + (col_span - surf.get_width()) // 2
            placed.append((surf, (x, y)))
            y += surf.get_height()

        ink_l = min(pos[0] for _, pos in placed)
        ink_r = max(pos[0] + s.get_width() for s, pos in placed)
        ink_t = min(pos[1] for _, pos in placed)
        ink_b = max(pos[1] + s.get_height() for s, pos in placed)
        rect = pygame.Rect(ink_l - 46, ink_t - 32,
                           (ink_r - ink_l) + 92, (ink_b - ink_t) + 62)
        rect.clamp_ip(pygame.Rect(0, 0, W, H))

        self._rv_src, self._rv_rect, self._rv_placed = brief, rect, placed
        return rect, placed

    def _review_header(self, h0, h1, h2, col_w: int, x2: int, x3: int):
        """表头。列位由 `_review_layout` 量出来，这里只管摆。"""
        h = max(h0.get_height(), h1.get_height(), h2.get_height())
        surf = pygame.Surface((col_w, h), pygame.SRCALPHA)
        surf.blit(h0, (0, h - h0.get_height()))
        surf.blit(h1, (x2 - h1.get_width(), h - h1.get_height()))
        surf.blit(h2, (x3, h - h2.get_height()))
        return surf

    def _review_label(self, key: str, text: str, col_w: int):
        """分区标题：贴在表格左边缘，而不是整页居中。

        居中看起来像"下一段的标题"，左对齐才像"这一段属于上面那张表"——
        复盘页的两个分区都在讲同一件事（这一局发生过什么），
        让它们和表格共用一条左边线，比各自居中更像一份东西。
        """
        surf = pygame.Surface((col_w, 22), pygame.SRCALPHA)
        s = self.tc.get(key, text, 15, (255, 215, 140), bold=True)
        surf.blit(s, (0, 0))
        return surf

    def _review_name(self, row: dict):
        return self.tc.get(
            f"rv_n{row.get('idx')}",
            str(row.get("name") or f"第 {int(row.get('idx', 0)) + 1} 关"),
            18, (226, 232, 240))

    def _review_time(self, row: dict):
        completed = bool(row.get("completed", True))
        when = f"{float(row.get('time', 0.0)):.1f} 秒"
        if not completed:
            when += "（未完成）"
        # 18px 的"（未完成）"会把第二列撑到 130 宽，整张表跟着变宽。
        # 代价是值得的：这一列的意义就是"哪一关没走完"，不能省。
        return self.tc.get(f"rv_t{row.get('idx')}_{completed}", when, 18,
                           (200, 210, 225) if completed else (255, 150, 130))

    def _review_cnt(self, row: dict):
        return self.tc.get(f"rv_c{row.get('idx')}",
                           self._review_counters(row), 16, C.COL_TEXT_DIM)

    def _review_row(self, name, when, cnt, col_w: int, x2: int, x3: int):
        """一行逐关拆解：关卡名 / 本关用时 / 本关发生过什么。

        三列共用一块底板的宽度，按量出来的列位摆 —— 居中的表，每行左边缘
        都不一样，读起来像三段互不相干的文字。
        """
        h = max(name.get_height(), when.get_height(), cnt.get_height())
        surf = pygame.Surface((col_w, h), pygame.SRCALPHA)
        surf.blit(name, (0, (h - name.get_height()) // 2))
        surf.blit(when, (x2 - when.get_width(), (h - when.get_height()) // 2))
        surf.blit(cnt, (x3, (h - cnt.get_height()) // 2))
        return surf

    @staticmethod
    def _review_counters(row: dict) -> str:
        """本关的行为计数，只报非零项。

        全零的关卡写"没被发现过，也没动手"而不是"被发现 0 · 击倒 0 · 石子 0
        · 开枪 0"：后者看起来像一张没填完的表，而前者是一句结论 ——
        一关无声无息地过去，本身就是这局最值得说的事。
        """
        parts = []
        for key, label in (("spotted", "被发现"), ("kills", "击倒"),
                           ("stones_thrown", "石子"), ("shots_fired", "开枪")):
            n = int(row.get(key, 0) or 0)
            if n:
                parts.append(f"{label} {n}")
        return "  ·  ".join(parts) if parts else "没被发现过，也没动手"

    def _review_event(self, t, s, col_w: int, x2: int, x3: int):
        """一条关键时刻。时刻右对齐到和"用时"同一条线，说法落在第三列。

        关键时刻和逐关表不是两张表：它们回答的是同一个问题的一半
        （"哪一关慢"和"哪一刻出事"）。让时刻和画面共用第二列的右边缘，
        眼睛才不用在两套坐标之间来回换。
        """
        h = max(t.get_height(), s.get_height())
        surf = pygame.Surface((col_w, h), pygame.SRCALPHA)
        surf.blit(t, (x2 - t.get_width(), (h - t.get_height()) // 2))
        surf.blit(s, (x3, (h - s.get_height()) // 2))
        return surf
