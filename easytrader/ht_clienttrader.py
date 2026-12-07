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
        time.sleep(0.5)

    def _lct_walk(self, el, depth=0, max_depth=18):
        yield depth, el
        if depth >= max_depth:
            return
        try:
            children = el.children()
        except Exception:
            return
        for c in children:
            for x in self._lct_walk(c, depth + 1, max_depth):
                yield x

    def _lct_find(self, win, name=None, control_type=None, predicate=None):
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
            except Exception:
                continue
            if name is not None and info.name != name:
                continue
            if control_type and info.control_type != control_type:
                continue
            try:
                rect = el.rectangle()
            except Exception:
                rect = None
            if predicate and not predicate(el, info, rect):
                continue
            return el, info, rect
        return None, None, None

    def _lct_find_all(self, win, name=None, control_type=None, predicate=None):
        res = []
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
            except Exception:
                continue
            if name is not None and info.name != name:
                continue
            if control_type and info.control_type != control_type:
                continue
            try:
                rect = el.rectangle()
            except Exception:
                rect = None
            if predicate and not predicate(el, info, rect):
                continue
            res.append((el, info, rect))
        return res

    def _lct_visible(self, rect):
        return rect is not None and not (rect.left == 0 and rect.top == 0 and rect.right == 0)

    def _lct_click_nav(self, win, name):
        candidates = []
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
            except Exception:
                continue
            if info.control_type not in ("ListItem", "MenuItem", "TabItem"):
                continue
            if info.name == name:
                candidates.append((0, depth, el))
                continue
            try:
                for c in el.children():
                    if c.element_info.name == name:
                        candidates.append((1, depth, el))
                        break
            except Exception:
                pass
        if candidates:
            candidates.sort()
            candidates[0][2].click_input()
            time.sleep(1.5)
            return True
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
            except Exception:
                continue
            if info.name == name:
                try:
                    el.click_input()
                except Exception:
                    try:
                        el.invoke()
                    except Exception:
                        continue
                time.sleep(1.5)
                return True
        return False

    def _lct_find_edit_by_label(self, win, label, exact=True, occurrence=0):
        labels = []
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type != "Text":
                    continue
                name = info.name or ""
                ok = (name == label) if exact else name.startswith(label)
                if not ok:
                    continue
                r = el.rectangle()
                if not self._lct_visible(r):
                    continue
                labels.append((r.top, r.left, r, el))
            except Exception:
                continue
        labels.sort()
        if len(labels) <= occurrence:
            return None, None, None
        lr = labels[occurrence][2]
        best = None
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type != "Edit":
                    continue
                r = el.rectangle()
                if not self._lct_visible(r):
                    continue
                if r.bottom <= lr.top - 2 or r.top >= lr.bottom + 10:
                    continue
                if r.left < lr.left - 5:
                    continue
                score = (abs((r.top + r.bottom) / 2 - (lr.top + lr.bottom) / 2), r.left)
                if best is None or score < best[0]:
                    best = (score, el, info, r)
            except Exception:
                continue
        if best is None:
            return None, None, None
        return best[1], best[2], best[3]

    def _lct_scroll(self, win, notches=-4, coords=(250, 700)):
        pywinauto.mouse.scroll(coords=coords, wheel_dist=notches)
        time.sleep(1.2)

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

    def _lct_click_text(self, win, name, exact=True, visible_only=True):
        items = []
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type != "Text":
                    continue
                n = info.name or ""
                ok = (n == name) if exact else (name in n)
                if not ok:
                    continue
                r = el.rectangle()
                if visible_only and not self._lct_visible(r):
                    continue
                items.append((r.top, r.left, el, info, r))
            except Exception:
                continue
        if not items:
            return False
        items.sort()
        items[0][2].click_input()
        time.sleep(0.8)
        return True

    def _lct_select_price(self, win, row_label, target_name):
        """选择买入/卖出价格类型（左侧下拉），如“即时现价”。"""
        label_el = None
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type != "Text" or info.name != row_label:
                    continue
                r = el.rectangle()
                if not self._lct_visible(r):
                    continue
                label_el = (r, el)
                break
            except Exception:
                continue
        if label_el is None:
            logger.warning("未找到价格行标签: %s", row_label)
            return False
        lr = label_el[0]
        # 当前值文本：同一行、在标签右侧、包含“即时/现价/买/卖”且不是“限价委托/市价委托”
        current = None
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type != "Text":
                    continue
                name = info.name or ""
                if not name or name in ("限价委托", "市价委托"):
                    continue
                if ("即时" not in name and "现价" not in name):
                    continue
                r = el.rectangle()
                if not self._lct_visible(r):
                    continue
                if r.bottom <= lr.top - 2 or r.top >= lr.bottom + 10:
                    continue
                if r.left <= lr.right:
                    continue
                # 取最靠左的那个（排除右侧委托方式）
                score = r.left
                if current is None or score < current[0]:
                    current = (score, el, name, r)
            except Exception:
                continue
        if current is None:
            logger.warning("未找到价格下拉当前值: %s", row_label)
            return False
        if current[2] == target_name:
            return True
        current[1].click_input()
        time.sleep(0.8)
        # 选项在弹出的 ListItem/Text 中；避免点到已显示的当前值
        candidates = []
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type not in ("Text", "ListItem"):
                    continue
                if (info.name or "") != target_name:
                    continue
                r = el.rectangle()
                if not self._lct_visible(r):
                    continue
                # 跳过当前行已显示的值本身
                if abs(r.top - current[3].top) <= 5 and abs(r.left - current[3].left) <= 5:
                    continue
                is_listitem = info.control_type == "ListItem"
                candidates.append((0 if is_listitem else 1, r.top, el))
            except Exception:
                continue
        if candidates:
            candidates.sort()
            try:
                candidates[0][2].click_input()
            except Exception:
                candidates[0][2].parent().click_input()
            time.sleep(0.8)
            return True
        logger.warning("未找到价格选项: %s -> %s", row_label, target_name)
        # 关闭下拉
        try:
            pywinauto.mouse.click(coords=(400, 400))
        except Exception:
            pass
        return False

    def _lct_ensure_top(self, win):
        for _ in range(6):
            self._lct_scroll(win, notches=10)
        return self._lct_reconnect()[1]

    def _lct_wait_code_ready(self, win, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for depth, el in self._lct_walk(win):
                try:
                    info = el.element_info
                    if info.control_type != "Edit":
                        continue
                    r = el.rectangle()
                    if not self._lct_visible(r):
                        continue
                    if info.name == "请输入":
                        v = self._lct_read_edit(el)
                        if v and v not in ("", "0", "--"):
                            return True
                except Exception:
                    continue
            time.sleep(0.5)
            try:
                _, win = self._lct_reconnect()
            except Exception:
                pass
        return False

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
        """设置并提交华泰“网格交易”买入条件单。

        约束（当前版本）：
        - step_mode 固定为百分比
        - 委托方式固定为数量
        - 买卖价格固定为即时现价
        - 截止时间固定为 1 年
        - 高级设置保持默认关闭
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
        deadline_map = {1: "1日", 7: "7日", 30: "30日", 365: "1年", 1095: "3年"}
        if int(deadline_days) not in deadline_map:
            raise ValueError("deadline_days 仅支持 1/7/30/365/1095")

        logger.info(
            "设置网格条件单: security=%s up=%s%% down=%s%% buy=%s sell=%s deadline=%s dry_run=%s",
            security, up_percent, down_percent, buy_amount, sell_amount, deadline_days, dry_run,
        )

        _, win = self._lct_window(timeout=10)
        self._lct_focus(win)
        _, win = self._lct_reconnect()

        for name in ("智能条件单", "买入条件单", "网格交易"):
            ok = self._lct_click_nav(win, name)
            if not ok:
                raise RuntimeError("未找到导航项：{}".format(name))
            _, win = self._lct_reconnect()

        win = self._lct_ensure_top(win)
        _, win = self._lct_reconnect()

        code_el, _, _ = self._lct_find(win, name="请输入证券代码或拼音简称", control_type="Edit")
        if code_el is None:
            raise RuntimeError("未找到证券代码输入框")
        code_el.click_input()
        time.sleep(0.2)
        self._lct_set_edit_value(code_el, security)
        from pywinauto.keyboard import send_keys
        send_keys("{ENTER}")
        time.sleep(2.0)
        _, win = self._lct_reconnect()
        self._lct_wait_code_ready(win, timeout=8)
        _, win = self._lct_reconnect()

        if not self._lct_click_text(win, "委托数量"):
            logger.warning("未找到“委托数量”切换项，继续按当前模式")
        _, win = self._lct_reconnect()
        clicked = self._lct_click_text(win, "按百分比")
        if not clicked:
            for depth, el in self._lct_walk(win):
                try:
                    info = el.element_info
                    if info.control_type == "Text" and "按百分比" in (info.name or ""):
                        r = el.rectangle()
                        if self._lct_visible(r):
                            el.click_input()
                            clicked = True
                            time.sleep(0.8)
                            break
                except Exception:
                    continue
        if not clicked:
            logger.warning("未找到“按百分比”选项，继续按当前模式")
        _, win = self._lct_reconnect()

        # 固定：买入/卖出价格 = 即时现价
        self._lct_select_price(win, "买入价格", "即时现价")
        _, win = self._lct_reconnect()
        self._lct_select_price(win, "卖出价格", "即时现价")
        _, win = self._lct_reconnect()

        if base_price is not None and str(base_price).strip() != "":
            base_el, _, _ = self._lct_find_edit_by_label(win, "初始基准价", exact=True)
            if base_el is None:
                raise RuntimeError("未找到初始基准价输入框")
            base_el.click_input(); time.sleep(0.1)
            self._lct_set_edit_value(base_el, str(base_price))
            time.sleep(0.3)
            _, win = self._lct_reconnect()

        up_el, _, _ = self._lct_find_edit_by_label(win, "每上涨至", exact=False)
        down_el, _, _ = self._lct_find_edit_by_label(win, "每下跌至", exact=False)
        if up_el is None or down_el is None:
            raise RuntimeError("未找到上涨/下跌步长输入框")
        up_el.click_input(); time.sleep(0.1)
        self._lct_set_edit_value(up_el, str(up_percent))
        time.sleep(0.2)
        _, win = self._lct_reconnect()
        down_el, _, _ = self._lct_find_edit_by_label(win, "每下跌至", exact=False)
        if down_el is None:
            raise RuntimeError("未找到下跌步长输入框（重连后）")
        down_el.click_input(); time.sleep(0.1)
        self._lct_set_edit_value(down_el, str(down_percent))
        time.sleep(0.2)
        _, win = self._lct_reconnect()

        buy_el, _, _ = self._lct_find_edit_by_label(win, "每笔买入数量", exact=True)
        sell_el, _, _ = self._lct_find_edit_by_label(win, "每笔卖出数量", exact=True)
        if buy_el is None or sell_el is None:
            self._lct_click_text(win, "委托数量")
            _, win = self._lct_reconnect()
            buy_el, _, _ = self._lct_find_edit_by_label(win, "每笔买入数量", exact=True)
            sell_el, _, _ = self._lct_find_edit_by_label(win, "每笔卖出数量", exact=True)
        if buy_el is None or sell_el is None:
            raise RuntimeError("未找到买入/卖出数量输入框，请确认页面处于“委托数量”模式")
        buy_el.click_input(); time.sleep(0.1)
        self._lct_set_edit_value(buy_el, str(int(buy_amount)))
        time.sleep(0.2)
        _, win = self._lct_reconnect()
        sell_el, _, _ = self._lct_find_edit_by_label(win, "每笔卖出数量", exact=True)
        if sell_el is None:
            raise RuntimeError("未找到卖出数量输入框（重连后）")
        sell_el.click_input(); time.sleep(0.1)
        self._lct_set_edit_value(sell_el, str(int(sell_amount)))
        time.sleep(0.2)
        _, win = self._lct_reconnect()

        if max_position is not None and str(max_position).strip() != "":
            max_el, _, _ = self._lct_find_edit_by_label(win, "最大持仓", exact=True)
            if max_el is None:
                raise RuntimeError("未找到最大持仓输入框")
            max_el.click_input(); time.sleep(0.1)
            self._lct_set_edit_value(max_el, str(int(max_position)))
            time.sleep(0.2)
            _, win = self._lct_reconnect()
        if min_position is not None and str(min_position).strip() != "":
            min_el, _, _ = self._lct_find_edit_by_label(win, "最小底仓", exact=True)
            if min_el is None:
                raise RuntimeError("未找到最小底仓输入框")
            min_el.click_input(); time.sleep(0.1)
            self._lct_set_edit_value(min_el, str(int(min_position)))
            time.sleep(0.2)
            _, win = self._lct_reconnect()

        label = deadline_map[int(deadline_days)]
        if not self._lct_click_text(win, label):
            logger.warning("未找到截止时间快捷项 %s，尝试保留默认", label)
        time.sleep(0.5)
        _, win = self._lct_reconnect()

        summary = {"security": security, "step_mode": "percent", "qty_mode": "quantity",
                   "up_percent": str(up_percent), "down_percent": str(down_percent),
                   "buy_amount": str(int(buy_amount)), "sell_amount": str(int(sell_amount)),
                   "max_position": None if max_position is None else str(int(max_position)),
                   "min_position": None if min_position is None else str(int(min_position)),
                   "deadline_days": int(deadline_days)}
        logger.info("网格单参数已填写: %s", summary)

        if dry_run:
            return {"message": "dry_run", **summary}

        for _ in range(4):
            self._lct_scroll(win, notches=-5)
            _, win = self._lct_reconnect()
            if self._lct_find(win, name="提交条件单", control_type="Text")[0] is not None:
                break
        self._lct_scroll(win, notches=-2)
        _, win = self._lct_reconnect()
        submit_el, _, submit_rect = self._lct_find(win, name="提交条件单", control_type="Text")
        if submit_el is None:
            submit_el, _, submit_rect = self._lct_find(win, name="提交条件单", control_type="Button")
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
        time.sleep(2.0)
        _, win = self._lct_reconnect()

        # 审核/确认页：可能出现“确认提交”
        confirm_el, _, _ = self._lct_find(win, name="确认提交", control_type="Button")
        if confirm_el is None:
            confirm_el, _, _ = self._lct_find(win, name="确认提交", control_type="Text")
        confirm_clicked = None
        if confirm_el is not None:
            try:
                confirm_el.click_input()
                confirm_clicked = "确认提交"
                time.sleep(2.0)
                _, win = self._lct_reconnect()
            except Exception as exc:
                logger.warning("点击确认提交失败: %s", exc)

        dialog_result = self._lct_try_confirm_dialog(win)
        result_text = self._lct_read_result_text(win)
        return {"message": "submitted", "confirm_clicked": confirm_clicked,
                "dialog": dialog_result, "result_text": result_text, **summary}

    def _lct_try_confirm_dialog(self, win, timeout=5):
        deadline = time.time() + timeout
        labels = ["确定", "确认提交", "确认", "是", "提交", "我知道了"]
        while time.time() < deadline:
            for name in labels:
                for ctype in ("Button", "Text"):
                    el, _, _ = self._lct_find(win, name=name, control_type=ctype)
                    if el is not None:
                        try:
                            r = el.rectangle()
                            if r.top < 200:
                                continue
                        except Exception:
                            pass
                        try:
                            el.click_input()
                            logger.info("点击确认弹窗按钮: %s", name)
                            time.sleep(1.0)
                            return {"clicked": name}
                        except Exception:
                            pass
            try:
                for w in Desktop(backend="uia").windows():
                    try:
                        title = w.window_text() or ""
                    except Exception:
                        continue
                    if title and title not in (self._LCT_TITLE,):
                        for name in labels:
                            try:
                                btn = w.child_window(title=name, control_type="Button")
                                if btn.exists(timeout=0.2):
                                    btn.click_input()
                                    logger.info("点击原生弹窗按钮: %s title=%s", name, title)
                                    time.sleep(1.0)
                                    return {"clicked": name, "window": title}
                            except Exception:
                                continue
            except Exception:
                pass
            time.sleep(0.5)
            try:
                _, win = self._lct_reconnect()
            except Exception:
                pass
        return {"clicked": None}

    def _lct_read_result_text(self, win):
        texts = []
        for depth, el in self._lct_walk(win):
            try:
                info = el.element_info
                if info.control_type not in ("Text", "Static"):
                    continue
                name = (info.name or "").strip()
                if not name:
                    continue
                r = el.rectangle()
                if not self._lct_visible(r):
                    continue
                if any(k in name for k in ("成功", "失败", "错误", "非法", "已提交", "委托编号")):
                    texts.append(name)
            except Exception:
                continue
        # 去重保序
        seen = set()
        uniq = []
        for t in texts:
            if t in seen:
                continue
            seen.add(t)
            uniq.append(t)
        return uniq[:10]


