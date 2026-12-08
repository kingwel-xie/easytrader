# -*- coding: utf-8 -*-

import re
import time

import pywinauto
import pywinauto.clipboard
import pywinauto.mouse
from pywinauto import Desktop, findwindows

from easytrader import grid_strategies
from easytrader.log import logger
from . import clienttrader


class HTClientTrader(clienttrader.BaseLoginClientTrader):
    grid_strategy = grid_strategies.Xls

    @property
    def broker_type(self):
        return "ht"

    def login(self, user, password, exe_path, comm_password=None, **kwargs):
        """
        :param user: 用户名
        :param password: 密码
        :param exe_path: 客户端路径, 类似
        :param comm_password:
        :param kwargs:
        :return:
        """
        self._editor_need_type_keys = False

        logger.info("准备登录同花顺客户端: %s", exe_path)
        started = time.time()
        try:
            self._app = pywinauto.Application().connect(
                path=self._run_exe_path(exe_path), timeout=1
            )
            logger.info("客户端已在运行，直接连接（%.1fs）", time.time() - started)
        # pylint: disable=broad-except
        except Exception:
            logger.info("客户端未运行，启动交易软件...")
            self._app = pywinauto.Application().start(exe_path)

            # wait login window ready：设置上限，避免窗口起不来时无限忙等
            logger.info("等待登录窗口就绪...")
            deadline = time.time() + 120
            while True:
                try:
                    self._app.top_window().Edit1.wait("ready")
                    break
                except RuntimeError:
                    if time.time() > deadline:
                        raise TimeoutError("等待同花顺登录窗口超时（120 秒）")
                    time.sleep(0.2)
            logger.info("输入账号密码并提交登录")
            self._app.top_window().Edit1.set_focus()
            self._app.top_window().Edit1.type_keys(user)
            self._app.top_window().Edit2.type_keys(password)

            self._app.top_window().button0.click()

            logger.info("等待交易主窗口...")
            self._app = pywinauto.Application().connect(
                path=self._run_exe_path(exe_path), timeout=10
            )
        self._main = self._app.window(title="网上股票交易系统5.0")
        # 不能等待 ready：登录后弹出的“导航/通知”窗口会禁用主窗口，
        # 导致 ready（visible + enabled）永远无法满足
        self._main.wait("exists visible", timeout=100)
        # 新版客户端登录后约 3 秒才弹出“导航”窗口，需要多观察几秒
        self._close_prompt_windows(watch_seconds=6)
        # 弹窗关闭后主窗口应恢复可用
        self._main.wait("ready", timeout=10)
        logger.info("登录完成，耗时 %.1fs", time.time() - started)

    @property
    def balance(self):
        self._switch_left_menus(self._config.BALANCE_MENU_PATH)

        return self._get_balance_from_statics()

    def _get_balance_from_statics(self):
        result = {}
        for key, control_id in self._config.BALANCE_CONTROL_ID_GROUP.items():
            try:
                result[key] = float(
                    self._main.child_window(
                        control_id=control_id, class_name="Static"
                    ).window_text()
                )
            except findwindows.ElementNotFoundError:
                # 新版华泰客户端会隐藏部分资金字段（如“资金余额”）
                logger.debug(
                    "未找到资金字段 %s (control_id=%s)，已跳过", key, control_id
                )

        # 资金余额 = 可用金额 + 冻结资金，客户端未展示时由两者计算得出
        if "资金余额" not in result and {"可用金额", "冻结资金"} <= result.keys():
            result["资金余额"] = result["可用金额"] + result["冻结资金"]

        return result

    # ===== 网格条件单（lct webview）=====

    _LCT_TITLE = "华泰理财通（专业版）"
    _LCT_CLASS = "Chrome_WidgetWin_1"
    _LCT_TREE_MAX_DEPTH = 18
    _lct_tree_cache = None

    def _lct_window(self, timeout=10):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                app = pywinauto.Application(backend="uia").connect(
                    class_name=self._LCT_CLASS, title=self._LCT_TITLE, timeout=2
                )
                win = app.window(class_name=self._LCT_CLASS, title=self._LCT_TITLE)
                win.wait("exists", timeout=2)
                self._lct_invalidate()
                return app, win
            except Exception as exc:
                last = exc
                time.sleep(0.5)
        raise RuntimeError("未找到条件单窗口（{}），请先在交易客户端打开条件单".format(last))

    def _lct_focus(self, win):
        try:
            if win.is_minimized():
                win.restore()
        except Exception:
            pass
        # 网格表单较长，非最大化时下方字段会被裁掉（滚动与下拉都不可靠），
        # 统一先最大化，保持与已验证流程一致的布局。
        try:
            if not win.is_maximized():
                win.maximize()
                time.sleep(0.6)
        except Exception:
            pass
        try:
            win.set_focus()
        except Exception:
            try:
                win.click_input(coords=(400, 400))
            except Exception:
                pass
        # 窗口可能刚从最小化恢复，给渲染留一点时间
        time.sleep(0.3)
        self._lct_invalidate()

    def _lct_invalidate(self):
        """页面结构变化后让控件树缓存失效。"""
        self._lct_tree_cache = None

    def _lct_tree_alive(self, win):
        """控件树是否可用（有任意元素带真实矩形）。

        CEF 窗口被遮挡或页面整页重绘时，所有元素的 UIA 矩形都是 (0,0,0,0)，
        这时按可见性判断会把整页当成空页面，得先把窗口拉到前台再重扫。
        """
        nodes = self._lct_elements(win)
        return any(self._lct_visible(node[3]) for node in nodes)

    def _lct_elements(self, win, control_types=None):
        """返回当前窗口的控件快照，并按调用方要求的类型过滤。

        CEF 页面里 descendants(control_type=X) 每查一种类型都要整树遍历一次
        （0.4~1.1s），而一次全量 descendants() 约 0.9s、仅 200 多个节点，还能
        覆盖所有类型。所以这里只取一份全量快照缓存起来，再在本地按 control_types
        过滤，语义与逐类型查询一致。
        """
        key = id(win)
        cache = self._lct_tree_cache
        if cache is not None and cache[0] == key:
            nodes = cache[1]
        else:
            try:
                els = win.descendants()
            except Exception:
                els = []
            nodes = []
            for el in els:
                try:
                    info = el.element_info
                except Exception:
                    continue
                try:
                    rect = el.rectangle()
                except Exception:
                    rect = None
                nodes.append((0, el, info, rect))
            self._lct_tree_cache = (key, nodes)

        if not control_types:
            return nodes
        allowed = set(control_types)
        return [node for node in nodes if node[2].control_type in allowed]

    def _lct_nodes(self, win):
        """诊断用：菜单类元素。"""
        return self._lct_elements(win, ("ListItem", "MenuItem", "TabItem"))

    def _lct_find(self, win, name=None, control_type=None, predicate=None):
        types = (control_type,) if control_type else ("Edit", "Button", "Text", "ListItem", "TabItem")
        for _, el, info, rect in self._lct_elements(win, types):
            if name is not None and (info.name or "").strip() != str(name).strip():
                continue
            if control_type and info.control_type != control_type:
                continue
            if predicate and not predicate(el, info, rect):
                continue
            return el, info, rect
        return None, None, None

    def _lct_find_all(self, win, name=None, control_type=None, predicate=None):
        types = (control_type,) if control_type else ("Edit", "Button", "Text", "ListItem", "TabItem")
        res = []
        for _, el, info, rect in self._lct_elements(win, types):
            if name is not None and (info.name or "").strip() != str(name).strip():
                continue
            if control_type and info.control_type != control_type:
                continue
            if predicate and not predicate(el, info, rect):
                continue
            res.append((el, info, rect))
        return res

    def _lct_visible(self, rect):
        return rect is not None and not (rect.left == 0 and rect.top == 0 and rect.right == 0)

    def _lct_in_viewport(self, win, rect, min_size=8):
        """元素必须有真实尺寸且完整落在窗口可视区域内。

        CEF 里滚出视口的元素 UIA 矩形是 (0,0,0,0)，直接点击会点到屏幕
        左上角（等于没点），所以点击/确认类操作必须走这套判断。
        """
        if rect is None:
            return False
        if rect.right - rect.left < min_size or rect.bottom - rect.top < min_size:
            return False
        try:
            wr = win.rectangle()
        except Exception:
            return True
        return (rect.left >= wr.left and rect.right <= wr.right
                and rect.top >= wr.top and rect.bottom <= wr.bottom)

    def _lct_find_in_viewport(self, win, name, control_types=("Text", "Button")):
        for depth, el, info, rect in self._lct_elements(win, control_types):
            if info.control_type not in control_types:
                continue
            if (info.name or "").strip() != str(name).strip():
                continue
            if not self._lct_in_viewport(win, rect):
                continue
            return el, rect
        return None, None

    def _lct_click_rect(self, el, rect):
        """按矩形中心用鼠标点击。

        CEF 元素的 click_input 有时并不会真正点下去（UIA 侧没有可点击
        区域），这里统一用屏幕坐标点击，失败再退回 click_input。
        """
        coords = (int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2))
        try:
            pywinauto.mouse.click(coords=coords)
        except Exception:
            el.click_input()
        time.sleep(0.8)
        self._lct_invalidate()

    def _lct_click_effect(self, win, name, timeout=2.5):
        """判断点击是否有反应：出现弹窗按钮，或按钮本身消失（页面已跳转）。"""
        deadline = time.time() + timeout
        while True:
            self._lct_invalidate()
            for depth, el, info, rect in self._lct_elements(win, ("Button",)):
                if info.control_type == "Button" and self._lct_in_viewport(win, rect):
                    return True
            el, rect = self._lct_find_in_viewport(win, name)
            if el is None:
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.3)

    def _lct_click_submit(self, win, name="提交条件单", timeout=25.0):
        """滚动到“提交条件单”并点击。

        表单比窗口高，按钮初始在视口外（矩形为 0），必须先滚动到真实可见
        再点击，否则等于点在屏幕左上角。点击前重新激活窗口——窗口失焦时
        第一次点击只会把窗口激活，不会传给页面。

        表单比窗口高，“提交条件单”在最底部，所以先向下滚；每滚一次都要重扫
        一页控件（约 1s），向下找命中率最高，向上只是兜底。
        """
        deadline = time.time() + timeout
        for notches, rounds in ((-6, 3), (3, 4)):
            for _ in range(rounds):
                if not self._lct_tree_alive(win):
                    logger.warning("控件树暂不可用（窗口可能被遮挡），先激活窗口")
                    try:
                        win.set_focus()
                    except Exception:
                        pass
                    self._lct_invalidate()
                    time.sleep(0.5)
                    continue
                el, rect = self._lct_find_in_viewport(win, name)
                if el is not None:
                    for _ in range(3):
                        try:
                            win.set_focus()
                        except Exception:
                            pass
                        self._lct_click_rect(el, rect)
                        logger.info("点击“%s” (%d,%d)", name, rect.left, rect.top)
                        if self._lct_click_effect(win, name):
                            return True
                        logger.warning("点击“%s”后页面无反应，重试", name)
                        el, rect = self._lct_find_in_viewport(win, name)
                        if el is None:
                            return True
                    return False
                if time.time() >= deadline:
                    break
                self._lct_scroll(win, notches=notches)
            if time.time() >= deadline:
                break
        return False

    def _lct_nav_candidates(self, win, name, allow_contains=True):
        """按优先级给出菜单候选项：精确名 → 子节点名 → 名称包含。"""
        exact, child, contains = [], [], []
        for depth, el, info, rect in self._lct_elements(win, ("ListItem", "MenuItem", "TabItem", "Text", "Button")):
            if info.control_type not in ("ListItem", "MenuItem", "TabItem", "Text", "Button"):
                continue
            n = (info.name or "").strip()
            if info.control_type in ("ListItem", "MenuItem", "TabItem"):
                if n == name:
                    exact.append((0, depth, el))
                    continue
                try:
                    for c in el.children():
                        if (c.element_info.name or "").strip() == name:
                            child.append((1, depth, el))
                            break
                except Exception:
                    pass
                if allow_contains and name in n:
                    contains.append((2, depth, el))
            elif allow_contains and name in n:
                contains.append((3, depth, el))
        return exact + child + contains

    def _lct_click_nav(self, win, name, timeout=4.0, allow_contains=True):
        deadline = time.time() + timeout
        while True:
            candidates = self._lct_nav_candidates(win, name, allow_contains=allow_contains)
            if candidates:
                candidates.sort(key=lambda x: (x[0], x[1]))
                el = candidates[0][2]
                try:
                    el.click_input()
                except Exception:
                    try:
                        el.invoke()
                    except Exception:
                        pass
                else:
                    time.sleep(0.6)
                    self._lct_invalidate()
                    return True
            if time.time() >= deadline:
                return False
            time.sleep(0.3)
            self._lct_invalidate()

    def _lct_click_menu(self, win, name, timeout=4.0):
        """只点左侧菜单项（MenuItem），避免误点列表里的同名文本。"""
        deadline = time.time() + timeout
        while True:
            for depth, el, info, rect in self._lct_elements(win, ("MenuItem",)):
                if (info.name or "").strip() != name:
                    continue
                if not self._lct_visible(rect):
                    continue
                try:
                    el.click_input()
                except Exception:
                    try:
                        el.invoke()
                    except Exception:
                        pass
                else:
                    time.sleep(0.6)
                    self._lct_invalidate()
                    return True
            if time.time() >= deadline:
                return False
            time.sleep(0.3)
            self._lct_invalidate()

    def _lct_on_grid_page(self, win):
        """判断当前是否已经停在网格条件单表单页。

        注意不能靠“证券代码输入框”判断：我的条件单页面的搜索框也叫
        “请输入证券代码或拼音简称”，会误判成已打开网格页。
        """
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            if (info.name or "").strip() not in ("每笔买入数量", "每笔卖出数量", "初始基准价"):
                continue
            if self._lct_visible(rect):
                return True
        return False

    def _lct_find_edit_by_label(self, win, label, exact=True, occurrence=0):
        """按标签定位同一行右侧的输入框：只遍历节点列表一次。

        同名文本在页面上可能有多处（右侧“参数解释”面板里也有“初始基准价”
        这类标题），所以按位置从上到下依次尝试，取第一个右侧确实存在
        输入框的标签，而不是盲目取最上面那个。
        """
        nodes = self._lct_elements(win, ("Text", "Edit"))
        labels = []
        edits = []
        for depth, el, info, rect in nodes:
            if not self._lct_visible(rect):
                continue
            if info.control_type == "Text":
                name = (info.name or "").strip()
                ok = (name == label) if exact else name.startswith(label)
                if ok:
                    labels.append((rect.top, rect.left, rect))
            elif info.control_type == "Edit":
                edits.append((el, info, rect))
        labels.sort()
        for _, _, lr in labels[occurrence:]:
            best = None
            for el, info, rect in edits:
                if rect.bottom <= lr.top - 2 or rect.top >= lr.bottom + 10:
                    continue
                if rect.left < lr.left - 5:
                    continue
                score = (abs((rect.top + rect.bottom) / 2 - (lr.top + lr.bottom) / 2), rect.left)
                if best is None or score < best[0]:
                    best = (score, el, info, rect)
            if best is not None:
                return best[1], best[2], best[3]
        return None, None, None

    def _lct_scroll(self, win, notches=-4, coords=None):
        # 坐标必须相对当前窗口计算：窗口可能未最大化或被移动，
        # 固定屏幕坐标会滚到别的程序上去。
        if coords is None:
            try:
                r = win.rectangle()
                coords = (
                    int(r.left + (r.right - r.left) * 0.164),
                    int(r.top + (r.bottom - r.top) * 0.55),
                )
            except Exception:
                coords = (250, 700)
        pywinauto.mouse.scroll(coords=coords, wheel_dist=notches)
        time.sleep(0.45)
        self._lct_invalidate()

    def _lct_reconnect(self):
        app, win = self._lct_window(timeout=5)
        self._lct_focus(win)
        return app, win

    def _lct_set_edit_value(self, el, value):
        iface = getattr(el, "iface_value", None)
        if iface is None:
            raise RuntimeError("edit does not support Value pattern")
        iface.SetValue(str(value))

    def _lct_read_edit(self, el):
        try:
            return el.iface_value.CurrentValue
        except Exception:
            try:
                return el.window_text()
            except Exception:
                return ""

    def _lct_find_code_edit(self, win):
        """证券代码输入框：占位名在不同版本/状态下不同，按名称包含 + 标签兜底。"""
        for depth, el, info, rect in self._lct_elements(win, ("Edit",)):
            if "证券代码" in (info.name or ""):
                return el
        el, _, _ = self._lct_find_edit_by_label(win, "证券代码", exact=False)
        return el

    def _lct_enter_code(self, win, code_el, security, attempts=2, timeout=8):
        """填入证券代码并回车确认生效。

        偶尔行情没及时刷新（页面只有代码没有名称、基准价仍为空），第一次会白等
        timeout 秒；这里清空重输再试一次，比直接报错稳妥。
        """
        from pywinauto.keyboard import send_keys
        code = str(security).strip()
        for i in range(attempts):
            if i:
                logger.warning("证券代码 %s 未生效，清空后重新输入（第 %d 次）", code, i + 1)
                self._lct_invalidate()
                code_el = self._lct_find_code_edit(win) or code_el
                try:
                    self._lct_set_edit_value(code_el, "")
                    time.sleep(0.1)
                except Exception:
                    pass
            code_el.click_input()
            time.sleep(0.1)
            self._lct_set_edit_value(code_el, code)
            time.sleep(0.1)
            send_keys("{ENTER}")
            self._lct_invalidate()
            time.sleep(0.3)
            if self._lct_wait_code_ready(win, code, timeout=timeout):
                return True
        return False

    def _lct_wait_code_edit(self, win, timeout=8):
        deadline = time.time() + timeout
        while True:
            el = self._lct_find_code_edit(win)
            if el is not None:
                return el
            if time.time() >= deadline:
                return None
            time.sleep(0.3)
            self._lct_invalidate()

    def _lct_snapshot_names(self, win):
        """诊断用：列出当前可见的输入框与主要元素名称。"""
        edits, texts = [], []
        for depth, el, info, rect in self._lct_elements(win, ("Edit", "Text", "Button", "ListItem", "TabItem")):
            if not self._lct_visible(rect):
                continue
            n = (info.name or "").strip()
            if not n:
                continue
            if info.control_type == "Edit":
                edits.append(n)
            elif info.control_type in ("Text", "Button", "ListItem", "TabItem"):
                texts.append(n)
        return edits[:20], texts[:30]

    def _lct_lookup_edit(self, win, label, exact=True):
        el, _, _ = self._lct_find_edit_by_label(win, label, exact=exact)
        return el

    def _lct_set_field(self, win, label, value, exact=True):
        """定位并填写一个输入框。

        优先复用缓存；找不到时刷新一次重试。填写本身通常不改变控件结构，
        因此成功后不再清缓存，避免每个字段都重扫整页文本。
        """
        el = self._lct_lookup_edit(win, label, exact)
        if el is None:
            self._lct_invalidate()
            el = self._lct_lookup_edit(win, label, exact)
        if el is None:
            return False
        try:
            el.click_input()
        except Exception:
            # 句柄可能已过期：刷新后重试一次
            self._lct_invalidate()
            el = self._lct_lookup_edit(win, label, exact)
            if el is None:
                return False
            el.click_input()
        time.sleep(0.1)
        self._lct_set_edit_value(el, str(value))
        time.sleep(0.1)
        return True

    def _lct_click_text(self, win, name, exact=True, visible_only=True, timeout=0.0,
                        invalidate=True):
        """点击文本控件（CEF 里的“按钮”多是 Text）。

        invalidate=False 用于点了也不会改变页面结构的情况（如截止时间快捷项），
        省掉一次整树重扫。
        """
        deadline = time.time() + timeout
        while True:
            items = []
            for depth, el, info, rect in self._lct_elements(win, ("Text",)):
                if info.control_type != "Text":
                    continue
                n = (info.name or "").strip()
                ok = (n == name.strip()) if exact else (name in n)
                if not ok:
                    continue
                if visible_only and not self._lct_visible(rect):
                    continue
                items.append((rect.top, rect.left, el))
            if items:
                items.sort()
                items[0][2].click_input()
                time.sleep(0.4)
                if invalidate:
                    self._lct_invalidate()
                return True
            if time.time() >= deadline:
                return False
            # 页面重渲染后元素会短暂缺失，稍等再找
            time.sleep(0.3)
            self._lct_invalidate()

    def _lct_quantity_mode(self, win):
        """是否处于委托数量模式。

        按标签判断而不是数量单位：可转债的单位是“张”，股票是“手”，
        金额模式则是“元”，单位文字不可靠。数量模式的标签是“每笔买入数量”，
        金额模式是“每笔买入金额”。
        """
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            if not (info.name or "").strip().startswith("每笔买入数量"):
                continue
            if self._lct_visible(rect):
                return True
        return False

    def _lct_ensure_top(self, win):
        """回到表单顶部；已经在顶部时不做无用的滚动（滚动比查询还慢）。"""
        for depth, el, info, rect in self._lct_elements(win):
            if info.control_type != "Text":
                continue
            if (info.name or "").strip() != "选择股票":
                continue
            if self._lct_visible(rect) and rect.top < 400:
                return win
            break
        for _ in range(2):
            self._lct_scroll(win, notches=10)
        return win

    def _lct_wait_code_ready(self, win, security, timeout=8):
        """等代码生效：页面出现“代码 名称”，或初始基准价已按最新价填充。"""
        code = str(security).strip()
        deadline = time.time() + timeout
        while True:
            self._lct_invalidate()
            for depth, el, info, rect in self._lct_elements(win, ("Text", "Edit")):
                if info.control_type == "Text":
                    name = (info.name or "").strip()
                    if len(name) > len(code) and name.startswith(code):
                        return True
                elif info.control_type == "Edit":
                    if not self._lct_visible(rect):
                        continue
                    if (info.name or "").strip() != "初始基准价":
                        continue
                    v = self._lct_read_edit(el)
                    if v and v not in ("", "0", "--"):
                        return True
            if time.time() >= deadline:
                return False
            time.sleep(0.3)

    def set_grid_condition_buy(
        self,
        security,
        up_percent,
        down_percent,
        buy_amount,
        sell_amount,
        base_price=None,
        max_position=None,
        min_position=None,
        deadline_days=365,
        dry_run=False,
    ):
        """设置并提交华泰理财通的网格条件单。

        约束（当前版本）：
        - step_mode 固定为按百分比
        - 委托方式固定为普通
        - 买卖价格沿用客户端默认值
        - 截止时间固定为 1 年
        - 高级设置默认关闭
        """
        security = str(security).strip()
        if not security:
            raise ValueError("security 不能为空")
        for name, val in ("up_percent", up_percent), ("down_percent", down_percent):
            if float(val) <= 0:
                raise ValueError("{} 必须大于 0".format(name))
        for name, val in ("buy_amount", buy_amount), ("sell_amount", sell_amount):
            if int(val) <= 0 or int(val) % 10 != 0:
                raise ValueError("{} 必须为 10 的正整数倍".format(name))

        deadline_days = 365
        deadline_map = {1: "1天", 7: "7天", 30: "30天", 365: "1年", 1095: "3年"}
        if int(deadline_days) not in deadline_map:
            raise ValueError("deadline_days 仅支持 1/7/30/365/1095")

        logger.info(
            "网格条件单参数: security=%s up=%s%% down=%s%% buy=%s sell=%s deadline=%s dry_run=%s",
            security, up_percent, down_percent, buy_amount, sell_amount, deadline_days, dry_run,
        )

        started = time.time()
        _, win = self._lct_window(timeout=10)
        self._lct_focus(win)

        # 只有出现网格表单字段时才认为“已在网格页”，否则按引导路径导航
        code_el = None
        if self._lct_on_grid_page(win):
            logger.info("网格条件单页面已打开 (%.1fs)", time.time() - started)
            win = self._lct_ensure_top(win)
            code_el = self._lct_wait_code_edit(win, timeout=3)
        else:
            for name in ("智能条件单", "买入条件单"):
                if not self._lct_click_nav(win, name, timeout=4.0):
                    self._lct_invalidate()
                    items = []
                    for depth, el, info, rect in self._lct_nodes(win):
                        n = (info.name or "").strip()
                        if n:
                            items.append(n)
                    raise RuntimeError("未找到导航项：{}（当前可见菜单：{}）".format(
                        name, " / ".join(items[:20])))
                logger.info("点击导航项: %s (%.1fs)", name, time.time() - started)
            if not self._lct_click_menu(win, "网格交易"):
                if not self._lct_click_nav(win, "网格交易", timeout=3.0):
                    raise RuntimeError("未找到导航项：网格交易")
            logger.info("已进入网格条件单页面 (%.1fs)", time.time() - started)
            win = self._lct_ensure_top(win)
            code_el = self._lct_wait_code_edit(win, timeout=6)

        if code_el is None:
            edits, texts = self._lct_snapshot_names(win)
            raise RuntimeError("未找到证券代码输入框（输入框：{}；可见元素：{}）".format(
                " / ".join(edits), " / ".join(texts)))
        logger.info("已定位证券代码输入框 (%.1fs)", time.time() - started)
        if not self._lct_enter_code(win, code_el, security):
            raise RuntimeError("证券代码 {} 未生效，请确认代码正确且客户端已加载行情".format(security))

        if not self._lct_quantity_mode(win):
            self._lct_click_text(win, "委托数量", timeout=2.5)
            time.sleep(0.3)
            self._lct_invalidate()
            if not self._lct_quantity_mode(win):
                edits, texts = self._lct_snapshot_names(win)
                raise RuntimeError("未能切换到“委托数量”模式（输入框：{}）".format(
                    " / ".join(edits) or "无"))
        if not self._lct_click_text(win, "按百分比", timeout=2.5):
            logger.warning("未找到“按百分比”选项，按当前模式继续")

        if base_price is not None and str(base_price).strip() != "":
            if not self._lct_set_field(win, "初始基准价", base_price):
                raise RuntimeError("未找到初始基准价输入框")

        if not self._lct_set_field(win, "每上涨至", up_percent, exact=False):
            raise RuntimeError("未找到上涨步长输入框")
        if not self._lct_set_field(win, "每下跌至", down_percent, exact=False):
            raise RuntimeError("未找到下跌步长输入框")

        ok_buy = self._lct_set_field(win, "每笔买入数量", int(buy_amount))
        ok_sell = self._lct_set_field(win, "每笔卖出数量", int(sell_amount))
        if not ok_buy or not ok_sell:
            self._lct_click_text(win, "委托数量")
            ok_buy = self._lct_set_field(win, "每笔买入数量", int(buy_amount))
            ok_sell = self._lct_set_field(win, "每笔卖出数量", int(sell_amount))
        if not ok_buy or not ok_sell:
            raise RuntimeError("未找到买入/卖出数量输入框，请确认页面处于“委托数量”模式")

        if max_position is not None and str(max_position).strip() != "":
            if not self._lct_set_field(win, "最大持仓", int(max_position)):
                raise RuntimeError("未找到最大持仓输入框")
        if min_position is not None and str(min_position).strip() != "":
            if not self._lct_set_field(win, "最小底仓", int(min_position)):
                raise RuntimeError("未找到最小底仓输入框")

        label = deadline_map[int(deadline_days)]
        if not self._lct_click_text(win, label, invalidate=False):
            logger.warning("未找到截止时间快捷项 %s，尝试保留默认", label)

        # 模式校验：按百分比模式下“每上涨至 X元卖出”应约等于 基准价*(1+up%)；
        # 按差价模式下则为 基准价+up，用派生价兜底确认模式真的切过去了。
        try:
            base_v = None
            base_el = self._lct_lookup_edit(win, "初始基准价", exact=True)
            if base_el is not None:
                base_v = float(self._lct_read_edit(base_el))
            up_label = None
            for depth, el, info, rect in self._lct_elements(win, ("Text",)):
                n = (info.name or "").strip()
                if n.startswith("每上涨至") and "元卖出" in n:
                    up_label = n
                    break
            if base_v and up_label:
                m = re.search(r"([0-9]+(?:\.[0-9]+)?)元", up_label)
                if m:
                    derived = float(m.group(1))
                    expect = base_v * (1 + float(up_percent) / 100)
                    if abs(derived - expect) > 0.02:
                        raise RuntimeError(
                            "步长模式校验失败：“按百分比”未生效（{}，期望约 {:.3f}）".format(up_label, expect))
        except RuntimeError:
            raise
        except Exception:
            pass

        summary = {"security": security, "step_mode": "percent", "qty_mode": "quantity",
                   "up_percent": str(up_percent), "down_percent": str(down_percent),
                   "buy_amount": str(int(buy_amount)), "sell_amount": str(int(sell_amount)),
                   "max_position": None if max_position is None else str(int(max_position)),
                   "min_position": None if min_position is None else str(int(min_position)),
                   "deadline_days": int(deadline_days)}
        logger.info("网格单参数已填写: %s", summary)

        if dry_run:
            return {"message": "dry_run", **summary}

        # 滚到底部提交
        if not self._lct_click_submit(win, name="提交条件单"):
            raise RuntimeError("未找到“提交条件单”按钮，请检查页面是否已滚动到底部")

        # 提交后可能是“审核页 → 确认提交”两段式，也可能直接弹提示框
        dialogs, confirm_clicked = self._lct_handle_submit_result(win)
        logger.info("网格条件单提交完成，耗时 %.1fs（确认页=%s 提示=%s）",
                    time.time() - started, confirm_clicked, dialogs)
        return {"message": "submitted", "confirm_clicked": confirm_clicked,
                "result_text": dialogs, **summary}

    # 提示框的按钮名：不含“确认”，避免和审核页的“确认提交”混淆。
    # “前往查看”是提交成功结果框的按钮（点它会跳到条件单列表，作为最后兜底）。
    _LCT_DIALOG_BUTTONS = ("确定", "我知道了", "关闭", "前往查看")
    _LCT_FAIL_WORDS = ("失败", "不可", "非法", "错误", "异常", "不能", "暂停", "不支持", "不足")
    _LCT_OK_WORDS = ("成功", "已提交", "已受理", "已设置", "已生成", "已创建", "委托编号", "条件单编号")

    def _lct_text_snapshot(self, win):
        names = set()
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            n = (info.name or "").strip()
            if n:
                names.add(n)
        return names

    def _lct_dialog_texts(self, win, btn_rect, before):
        """收集弹窗区域内的新文本。
        整页做差集会被页面上不断刷新的公告列表污染，这里按“弹窗确定按钮”
        的位置圈一个范围（弹窗位于按钮左上方），只取范围内的新增文本。
        """
        left = btn_rect.left - 520
        top = btn_rect.top - 360
        texts = []
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            name = (info.name or "").strip()
            if not name or name in before:
                continue
            if rect.right < left or rect.left > btn_rect.right:
                continue
            if rect.bottom < top or rect.top > btn_rect.bottom:
                continue
            texts.append(name)
        return texts

    def _lct_dialog_frame(self, win, btn_rect, before):
        """按“新增文本 + 按钮”圈出提示框，返回其右上角坐标 (x, y)。

        CEF 提示框右上角的 × 不在 UIA 树里（既不是 Button 也不是 Text），
        只能按弹窗位置换算后点击，所以这里先算出弹窗的右上角。
        """
        left = btn_rect.left - 520
        top = btn_rect.top - 360
        rights = [btn_rect.right + 12]
        tops = []
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            name = (info.name or "").strip()
            if not name or name in before:
                continue
            if rect.right < left or rect.left > btn_rect.right:
                continue
            if rect.bottom < top or rect.top > btn_rect.bottom:
                continue
            tops.append(rect.top)
        if not tops:
            return None
        return max(rights), min(tops) - 18

    def _lct_find_dialog_button(self, win):
        """找提示框的关闭按钮：优先原生 Button，其次弹窗区里的 CEF 文本按钮。"""
        for name in self._LCT_DIALOG_BUTTONS:
            el, rect = self._lct_find_in_viewport(win, name, ("Button",))
            if el is not None:
                return name, el, rect
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            name = (info.name or "").strip()
            if name not in self._LCT_DIALOG_BUTTONS:
                continue
            if not self._lct_in_viewport(win, rect):
                continue
            # 提示框按钮在页面中部；顶部 250px 内是标题栏/筛选区，不在这里点
            if rect.top < 250:
                continue
            return name, el, rect
        return None, None, None

    def _lct_texts_visible(self, win, texts):
        wanted = set(texts)
        if not wanted:
            return False
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            if (info.name or "").strip() in wanted and self._lct_visible(rect):
                return True
        return False

    def _lct_close_dialog(self, win, texts=(), frame=None, attempts=4):
        """关闭残留提示框；返回点过的按钮名列表。

        关闭顺序：先点右上角 ×（CEF 里它不在 UIA 树中，只能按弹窗位置点），
        不行再按按钮名找（确定/关闭/前往查看）。texts 是已采集到的提示文本，
        它们都消失就说明弹窗已关闭，不必再点，避免误点跳转后列表页里的按钮。
        """
        clicked = []
        if frame is not None and texts:
            right, top = frame
            # 依次试几个可能的 × 位置，点完看提示文本是否消失
            for dx, dy in ((-14, 14), (-22, 22), (-34, 14), (-14, 30)):
                x, y = right + dx, top + dy
                logger.info("点击提示框关闭按钮 (%d,%d)", x, y)
                try:
                    pywinauto.mouse.click(coords=(x, y))
                except Exception:
                    break
                time.sleep(0.8)
                self._lct_invalidate()
                if not self._lct_texts_visible(win, texts):
                    return ["关闭按钮"]
            logger.warning("提示框右上角关闭按钮未生效，改用按钮名")

        for _ in range(attempts):
            if texts and not self._lct_texts_visible(win, texts):
                break
            if not self._lct_tree_alive(win):
                try:
                    win.set_focus()
                except Exception:
                    pass
                self._lct_invalidate()
                continue
            name, el, rect = self._lct_find_dialog_button(win)
            if el is None:
                break
            logger.info("关闭提示框: %s (%d,%d)", name, rect.left, rect.top)
            self._lct_click_rect(el, rect)
            clicked.append(name)
        return clicked

    def _lct_handle_submit_result(self, win, timeout=25.0):
        """处理提交后的审核页与提示框，返回 (提示文本, 是否点过“确认提交”)。

        条件单提交可能是两段式（审核页“确认提交” → 结果弹窗），也可能直接
        弹提示框。弹窗里出现失败字样就抛错，既没有提示也没有确认页也抛错，
        避免像以前那样无条件返回“已提交”；无论结论如何都会把提示框关掉，
        否则残留的遮罩会挡住后续操作。
        """
        before = self._lct_text_snapshot(win)
        dialogs = []
        frame = None
        confirm_clicked = None
        deadline = time.time() + timeout
        idle = 0.0
        while time.time() < deadline:
            self._lct_invalidate()
            if not self._lct_tree_alive(win):
                # 窗口被遮挡或页面整体重绘时整树矩形为 0，先激活再重试
                logger.warning("控件树暂不可用（窗口可能被遮挡），重新激活后重试")
                try:
                    win.set_focus()
                except Exception:
                    pass
                time.sleep(0.5)
                continue
            name, el, rect = self._lct_find_dialog_button(win)
            if el is not None:
                # 先只采集提示内容和弹窗位置，关闭统一交给 _lct_close_dialog
                dialogs.extend(self._lct_dialog_texts(win, rect, before))
                frame = self._lct_dialog_frame(win, rect, before)
                before = self._lct_text_snapshot(win)
                logger.info("检测到结果提示: %s (%d,%d)", name, rect.left, rect.top)
                break
            if confirm_clicked is None:
                el, rect = self._lct_find_in_viewport(win, "确认提交")
                if el is not None:
                    self._lct_click_rect(el, rect)
                    confirm_clicked = "确认提交"
                    idle = 0.0
                    continue
            time.sleep(0.5)
            idle += 0.5
            if idle >= 15.0:
                break

        # 收尾：结果已拿到，别把提示框留在屏幕上
        closed = self._lct_close_dialog(win, dialogs, frame)
        if closed:
            logger.info("已关闭结果提示: %s", " / ".join(closed))

        unique = []
        for t in dialogs:
            if t not in unique:
                unique.append(t)
        text = " ".join(unique)
        if any(w in text for w in self._LCT_FAIL_WORDS):
            raise RuntimeError("提交失败：{}".format(text))
        if confirm_clicked is None and not any(w in text for w in self._LCT_OK_WORDS):
            raise RuntimeError("提交结果不明确：{}".format(text or "（未检测到确认页或提示框，条件单可能未提交）"))
        return unique, confirm_clicked

