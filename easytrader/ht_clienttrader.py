# -*- coding: utf-8 -*-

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

    def _lct_elements(self, win, control_types):
        """按控件类型向 UIA 查询可见元素（每种类型一次 FindAll），并缓存。

        逐节点遍历 Chromium webview 的 UIA 树非常慢（页面文本节点极多），
        按类型查询由 UIA 侧过滤，速度快一个数量级。
        """
        key = (id(win), tuple(control_types))
        cache = self._lct_tree_cache
        if cache is not None and cache[0] == key:
            return cache[1]

        result = []
        for ct in control_types:
            try:
                els = win.descendants(control_type=ct)
            except Exception:
                els = []
            for el in els:
                try:
                    info = el.element_info
                except Exception:
                    continue
                try:
                    rect = el.rectangle()
                except Exception:
                    rect = None
                result.append((0, el, info, rect))

        self._lct_tree_cache = (key, result)
        return result

    def _lct_nodes(self, win):
        """诊断用：菜单类元素。"""
        return self._lct_elements(win, ("ListItem", "MenuItem", "TabItem"))

    def _lct_find(self, win, name=None, control_type=None, predicate=None):
        types = (control_type,) if control_type else ("Edit", "Button", "Text", "ListItem", "TabItem")
        for _, el, info, rect in self._lct_elements(win, types):
            if name is not None and info.name != name:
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
            if name is not None and info.name != name:
                continue
            if control_type and info.control_type != control_type:
                continue
            if predicate and not predicate(el, info, rect):
                continue
            res.append((el, info, rect))
        return res

    def _lct_visible(self, rect):
        return rect is not None and not (rect.left == 0 and rect.top == 0 and rect.right == 0)

    def _lct_pick(self, win, name, control_type, timeout=5.0, interval=0.25):
        """轮询等待某个控件出现（代替固定 sleep）。"""
        deadline = time.time() + timeout
        while True:
            el, info, rect = self._lct_find(win, name=name, control_type=control_type)
            if el is not None:
                return el, info, rect
            if time.time() >= deadline:
                return None, None, None
            time.sleep(interval)
            self._lct_invalidate()

    def _lct_nav_candidates(self, win, name, allow_contains=True):
        """按优先级给出菜单候选项：精确名 → 子节点名 → 名称包含。"""
        exact, child, contains = [], [], []
        for depth, el, info, rect in self._lct_elements(win, ("ListItem", "MenuItem", "TabItem", "Text", "Button")):
            if info.control_type not in ("ListItem", "MenuItem", "TabItem", "Text", "Button"):
                continue
            n = info.name or ""
            if info.control_type in ("ListItem", "MenuItem", "TabItem"):
                if n == name:
                    exact.append((0, depth, el))
                    continue
                try:
                    for c in el.children():
                        if c.element_info.name == name:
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

    def _lct_find_edit_by_label(self, win, label, exact=True, occurrence=0):
        """按标签定位同一行右侧的输入框：只遍历节点列表一次。"""
        nodes = self._lct_elements(win, ("Text", "Edit"))
        labels = []
        for depth, el, info, rect in nodes:
            if info.control_type != "Text":
                continue
            name = info.name or ""
            ok = (name == label) if exact else name.startswith(label)
            if not ok:
                continue
            if not self._lct_visible(rect):
                continue
            labels.append((rect.top, rect.left, rect))
        labels.sort()
        if len(labels) <= occurrence:
            return None, None, None
        lr = labels[occurrence][2]

        best = None
        for depth, el, info, rect in nodes:
            if info.control_type != "Edit":
                continue
            if not self._lct_visible(rect):
                continue
            if rect.bottom <= lr.top - 2 or rect.top >= lr.bottom + 10:
                continue
            if rect.left < lr.left - 5:
                continue
            score = (abs((rect.top + rect.bottom) / 2 - (lr.top + lr.bottom) / 2), rect.left)
            if best is None or score < best[0]:
                best = (score, el, info, rect)
        if best is None:
            return None, None, None
        return best[1], best[2], best[3]

    def _lct_scroll(self, win, notches=-4, coords=(250, 700)):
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

    def _lct_click_text(self, win, name, exact=True, visible_only=True):
        items = []
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text":
                continue
            n = info.name or ""
            ok = (n == name) if exact else (name in n)
            if not ok:
                continue
            if visible_only and not self._lct_visible(rect):
                continue
            items.append((rect.top, rect.left, el))
        if not items:
            return False
        items.sort()
        items[0][2].click_input()
        time.sleep(0.4)
        self._lct_invalidate()
        return True

    def _lct_select_price(self, win, row_label, target_name):
        """选择买入/卖出价格类型（左侧下拉），如“即时现价”。"""
        lr = None
        for depth, el, info, rect in self._lct_elements(win, ("Text",)):
            if info.control_type != "Text" or info.name != row_label:
                continue
            if not self._lct_visible(rect):
                continue
            lr = rect
            break
        if lr is None:
            logger.warning("未找到价格行标签: %s", row_label)
            return False

        current = None
        for depth, el, info, rect in self._lct_elements(win, ("Text", "ListItem")):
            if info.control_type != "Text":
                continue
            name = info.name or ""
            if not name or name in ("限价委托", "市价委托"):
                continue
            if ("即时" not in name and "现价" not in name):
                continue
            if not self._lct_visible(rect):
                continue
            if rect.bottom <= lr.top - 2 or rect.top >= lr.bottom + 10:
                continue
            if rect.left <= lr.right:
                continue
            if current is None or rect.left < current[0]:
                current = (rect.left, el, name, rect)
        if current is None:
            logger.warning("未找到价格下拉当前值: %s", row_label)
            return False
        if current[2] == target_name:
            return True

        current[1].click_input()
        time.sleep(0.4)
        self._lct_invalidate()

        candidates = []
        for depth, el, info, rect in self._lct_elements(win, ("Text", "ListItem")):
            if info.control_type not in ("Text", "ListItem"):
                continue
            if (info.name or "") != target_name:
                continue
            if not self._lct_visible(rect):
                continue
            if abs(rect.top - current[3].top) <= 5 and abs(rect.left - current[3].left) <= 5:
                continue
            candidates.append((0 if info.control_type == "ListItem" else 1, rect.top, el))
        if candidates:
            candidates.sort()
            try:
                candidates[0][2].click_input()
            except Exception:
                candidates[0][2].parent().click_input()
            time.sleep(0.4)
            self._lct_invalidate()
            return True

        logger.warning("未找到价格选项: %s -> %s", row_label, target_name)
        try:
            pywinauto.mouse.click(coords=(400, 400))
            self._lct_invalidate()
        except Exception:
            pass
        return False

    def _lct_ensure_top(self, win):
        for _ in range(2):
            self._lct_scroll(win, notches=10)
        return win

    def _lct_wait_code_ready(self, win, timeout=6):
        deadline = time.time() + timeout
        while True:
            for depth, el, info, rect in self._lct_elements(win, ("Edit",)):
                if info.control_type != "Edit":
                    continue
                if not self._lct_visible(rect):
                    continue
                if info.name == "证券名称":
                    v = self._lct_read_edit(el)
                    if v and v not in ("", "0", "--"):
                        return True
            if time.time() >= deadline:
                return False
            time.sleep(0.25)
            self._lct_invalidate()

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
        - 买卖价格固定为即时现价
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

        # 页面已经停在条件单买入时无需再导航
        code_el = self._lct_wait_code_edit(win, timeout=1.5)
        navigated = code_el is not None
        if navigated:
            logger.info("条件单页面已打开 (%.1fs)", time.time() - started)

        if not navigated:
            for name in ("条件单买入", "条件单交易", "条件单"):
                if self._lct_click_nav(win, name, timeout=2.5):
                    navigated = True
                    logger.info("点击条件单入口: %s (%.1fs)", name, time.time() - started)
                    break
            if not navigated:
                items = []
                for depth, el, info, rect in self._lct_nodes(win):
                    if info.control_type in ("ListItem", "MenuItem", "TabItem"):
                        n = (info.name or "").strip()
                        if n:
                            items.append(n)
                raise RuntimeError("未找到条件单入口（当前可见菜单：{}）".format(" / ".join(items[:20])))

        win = self._lct_ensure_top(win)
        logger.info("已滚动到页面顶部 (%.1fs)", time.time() - started)

        if code_el is None:
            code_el = self._lct_wait_code_edit(win, timeout=3)
        if code_el is None:
            # 有的版本是“条件单”首页再点“买入”子入口
            for sub in ("条件单买入", "买入"):
                if self._lct_click_nav(win, sub, timeout=1.5, allow_contains=False):
                    logger.info("点击二级入口: %s (%.1fs)", sub, time.time() - started)
                    code_el = self._lct_wait_code_edit(win, timeout=6)
                    if code_el is not None:
                        break
        if code_el is None:
            edits, texts = self._lct_snapshot_names(win)
            raise RuntimeError("未找到证券代码输入框（输入框：{}；可见元素：{}）".format(
                " / ".join(edits), " / ".join(texts)))
        logger.info("已定位证券代码输入框 (%.1fs)", time.time() - started)
        code_el.click_input()
        time.sleep(0.1)
        self._lct_set_edit_value(code_el, security)
        from pywinauto.keyboard import send_keys
        send_keys("{ENTER}")
        self._lct_invalidate()
        time.sleep(0.8)
        self._lct_wait_code_ready(win, timeout=6)
        self._lct_invalidate()

        if not self._lct_click_text(win, "委托数量"):
            logger.warning("未找到“委托数量”切换项，继续按当前模式")
        if not self._lct_click_text(win, "按百分比"):
            logger.warning("未找到“按百分比”选项，继续按当前模式")

        # 固定：买入/卖出价格 = 即时现价
        self._lct_select_price(win, "买入价格", "即时现价")
        self._lct_select_price(win, "卖出价格", "即时现价")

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
        if not self._lct_click_text(win, label):
            logger.warning("未找到截止时间快捷项 %s，尝试保留默认", label)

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
        submit_el = None
        submit_rect = None
        for _ in range(3):
            submit_el, _, submit_rect = self._lct_find(win, name="提交条件单", control_type="Text")
            if submit_el is None:
                submit_el, _, submit_rect = self._lct_find(win, name="提交条件单", control_type="Button")
            if submit_el is not None:
                break
            self._lct_scroll(win, notches=-6)
        if submit_el is None:
            raise RuntimeError("未找到“提交条件单”按钮，请检查页面是否已滚动到底部")
        try:
            submit_el.click_input()
        except Exception:
            try:
                submit_el.invoke()
            except Exception:
                if submit_rect is not None:
                    pywinauto.mouse.click(coords=(int((submit_rect.left + submit_rect.right) / 2),
                                                   int((submit_rect.top + submit_rect.bottom) / 2)))
                else:
                    raise
        time.sleep(1.0)
        self._lct_invalidate()

        # 审核/确认页：可能出现“确认提交”
        confirm_el, _, _ = self._lct_pick(win, "确认提交", "Button", timeout=3)
        if confirm_el is None:
            confirm_el, _, _ = self._lct_find(win, name="确认提交", control_type="Text")
        confirm_clicked = None
        if confirm_el is not None:
            try:
                confirm_el.click_input()
                confirm_clicked = "确认提交"
                time.sleep(1.0)
                self._lct_invalidate()
            except Exception as exc:
                logger.warning("点击确认提交失败: %s", exc)

        dialog_result = self._lct_try_confirm_dialog(win)
        result_text = self._lct_read_result_text(win)
        logger.info("网格条件单提交完成，耗时 %.1fs", time.time() - started)
        return {"message": "submitted", "confirm_clicked": confirm_clicked,
                "dialog": dialog_result, "result_text": result_text, **summary}

    def _lct_try_confirm_dialog(self, win, timeout=4):
        deadline = time.time() + timeout
        labels = ["确定", "确认提交", "确认", "是", "提交", "我知道了"]
        while time.time() < deadline:
            for name in labels:
                for ctype in ("Button", "Text"):
                    el, _, rect = self._lct_find(win, name=name, control_type=ctype)
                    if el is None:
                        continue
                    try:
                        if rect is not None and rect.top < 200:
                            continue
                    except Exception:
                        pass
                    try:
                        el.click_input()
                        logger.info("点击确认弹窗按钮: %s", name)
                        time.sleep(0.6)
                        self._lct_invalidate()
                        return {"clicked": name}
                    except Exception:
                        pass
            if time.time() >= deadline:
                break
            time.sleep(0.3)
            self._lct_invalidate()
        return {"clicked": None}

    def _lct_read_result_text(self, win):
        texts = []
        for depth, el, info, rect in self._lct_elements(win, ("Text", "Static")):
            if info.control_type not in ("Text", "Static"):
                continue
            name = (info.name or "").strip()
            if not name:
                continue
            if not self._lct_visible(rect):
                continue
            if any(k in name for k in ("成功", "失败", "错误", "非法", "已提交", "委托编号")):
                texts.append(name)
        seen = set()
        uniq = []
        for t in texts:
            if t in seen:
                continue
            seen.add(t)
            uniq.append(t)
        return uniq[:10]
