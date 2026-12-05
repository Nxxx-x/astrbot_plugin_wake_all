"""只对 WebUI 里勾选的插件放行免 @、免前缀触发；一个都不勾时插件完全不生效。"""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

_PLUGIN_NAME = "astrbot_plugin_wake_all"
_WILDCARD_PREFIX = ""
_GUARD_PRIORITY = 99999
_WATCH_INTERVAL = 5


class WakeAllPlugin(Star):
    """按勾选结果决定是否放开唤醒限制。

    勾了插件才生效：往 wake_prefix 末尾追加空字符串，让任意消息都能通过
    唤醒判定，再用最高优先级的监听器把不属于目标插件指令的消息拦下来。

    一个都不勾就不生效：不追加空前缀、不拦截任何消息，机器人维持原生的
    「@ 或带前缀」行为，装了这个插件也跟没装一样。
    """

    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self._commands: set[str] = set()
        self._command_keys: set[str] = set()
        self._foreign_keys: set[str] = set()
        self._native_prefixes: list[str] = []
        self._selection: list[str] = list(self._load_selection() or [])
        self._active = False
        self._fingerprint: tuple = ()
        self._watch_task: asyncio.Task | None = None
        self._register_web_api()
        self._refresh()
        if not self._selection:
            logger.info(
                "[wake_all] 未勾选任何插件，插件不生效；去「唤醒设置」勾选后才开启"
            )

    async def initialize(self) -> None:
        """补一次同步，并起一个轻量巡检，处理插件动态加载的情况。"""
        self._refresh()
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        """插件可能比本插件晚加载，定时重算，直到能收集到指令为止。"""
        while True:
            await asyncio.sleep(_WATCH_INTERVAL)
            self._refresh()

    # ---------- 唤醒前缀 ----------

    def _iter_configs(self) -> Iterator[dict]:
        candidates: list = []
        try:
            candidates.append(self.context.get_config())
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[wake_all] 读取默认配置失败: {exc}")

        manager = getattr(self.context, "astrbot_config_mgr", None)
        confs = getattr(manager, "confs", None)
        if isinstance(confs, dict):
            candidates.extend(confs.values())

        seen: set[int] = set()
        for conf in candidates:
            if conf is None or id(conf) in seen:
                continue
            seen.add(id(conf))
            yield conf

    def _collect_native_prefixes(self) -> list[str]:
        """记录用户原本配置的唤醒前缀，用于放行 /help 这类原生写法的消息。"""
        for conf in self._iter_configs():
            prefixes = conf.get("wake_prefix")
            if isinstance(prefixes, list):
                return [item for item in prefixes if item]
        return []

    def _apply_patch(self, enable: bool) -> bool:
        """追加或移除空前缀；幂等，返回是否发生了实际改动。"""
        changed = False
        for conf in self._iter_configs():
            prefixes = conf.get("wake_prefix")
            if not isinstance(prefixes, list):
                continue
            if enable:
                if _WILDCARD_PREFIX in prefixes:
                    continue
                prefixes.append(_WILDCARD_PREFIX)
                changed = True
            else:
                while _WILDCARD_PREFIX in prefixes:
                    prefixes.remove(_WILDCARD_PREFIX)
                    changed = True
        return changed

    # ---------- 选择结果持久化 ----------

    def _data_file(self) -> Path:
        try:
            from astrbot.api.star import StarTools

            return Path(StarTools.get_data_dir()) / "selection.json"
        except Exception:  # noqa: BLE001
            try:
                from astrbot.core.star.star_tools import StarTools

                return Path(StarTools.get_data_dir()) / "selection.json"
            except Exception:  # noqa: BLE001
                return Path("data") / "plugin_data" / _PLUGIN_NAME / "selection.json"

    def _load_selection(self) -> list[str] | None:
        try:
            path = self._data_file()
            if not path.exists():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            value = data.get("plugins") if isinstance(data, dict) else None
            if isinstance(value, list):
                return [str(item).strip() for item in value if str(item).strip()]
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[wake_all] 读取勾选结果失败: {exc}")
        return None

    def _save_selection(self, plugins: list[str]) -> bool:
        try:
            path = self._data_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"plugins": plugins}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[wake_all] 保存勾选结果失败: {exc}")
            return False
        self._selection = plugins
        self._fingerprint = ()
        self._refresh()
        return True

    # ---------- 指令表 ----------

    def _handlers(self) -> list:
        """当前已注册的消息处理器，用于遍历指令表。"""
        try:
            from astrbot.core.star.star_handler import (
                EventType,
                star_handlers_registry,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[wake_all] 无法读取插件列表: {exc}")
            return []
        return star_handlers_registry.get_handlers_by_event_type(
            EventType.AdapterMessageEvent
        )

    def _collect_commands(self, plugins: set[str]) -> set[str]:
        """把指定插件注册的指令名（含别名与命令组）全部收集出来。"""
        names: set[str] = set()
        try:
            from astrbot.core.star.filter.command import CommandFilter
            from astrbot.core.star.star import star_map
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[wake_all] 无法读取指令表: {exc}")
            return names

        for handler in self._handlers():
            meta = star_map.get(handler.handler_module_path)
            own = {handler.handler_module_path}
            if meta is not None:
                own.update(item for item in (meta.name, meta.display_name) if item)
            if not (own & plugins):
                continue
            for event_filter in handler.event_filters:
                if isinstance(event_filter, CommandFilter):
                    names.update(event_filter.get_complete_command_names())
        return names

    def _all_command_keys(self) -> set[str]:
        """所有插件注册的指令名（小写），用来判断一条消息是不是别人的指令。"""
        names: set[str] = set()
        try:
            from astrbot.core.star.filter.command import CommandFilter
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[wake_all] 无法读取指令表: {exc}")
            return names

        for handler in self._handlers():
            for event_filter in handler.event_filters:
                if isinstance(event_filter, CommandFilter):
                    names.update(
                        item.lower()
                        for item in event_filter.get_complete_command_names()
                    )
        return names

    def _plugin_items(self) -> list[dict]:
        """列出所有插件及其指令数量，供页面勾选。"""
        try:
            from astrbot.core.star.filter.command import CommandFilter
            from astrbot.core.star.star import star_map
        except Exception:  # noqa: BLE001
            return []

        counts: dict[str, int] = {}
        for handler in self._handlers():
            total = 0
            for event_filter in handler.event_filters:
                if isinstance(event_filter, CommandFilter):
                    total += len(event_filter.get_complete_command_names())
            if total:
                path = handler.handler_module_path
                counts[path] = counts.get(path, 0) + total

        items: list[dict] = []
        for path, meta in star_map.items():
            name = getattr(meta, "name", "") or path
            if name == _PLUGIN_NAME:
                continue
            items.append(
                {
                    "name": name,
                    "display_name": getattr(meta, "display_name", "") or name,
                    "commands": counts.get(path, 0),
                }
            )
        items.sort(key=lambda item: (item["commands"] == 0, item["display_name"]))
        return items

    # ---------- 生效判定 ----------

    def _refresh(self) -> None:
        """按勾选结果决定要不要放开唤醒限制。"""
        self._native_prefixes = self._collect_native_prefixes()
        fingerprint = (tuple(self._selection), len(self._handlers()))
        if fingerprint == self._fingerprint:
            return

        collected = (
            self._collect_commands(set(self._selection)) if self._selection else set()
        )
        was_active = self._active

        if not collected:
            self._active = False
            self._commands = set()
            self._command_keys = set()
            self._foreign_keys = set()
            self._fingerprint = fingerprint
            self._apply_patch(False)
            if self._selection:
                logger.warning(
                    "[wake_all] 勾选的插件还没加载出任何指令，暂不生效："
                    f"{'、'.join(self._selection)}"
                )
            elif was_active:
                logger.info("[wake_all] 已取消勾选，插件不生效")
            return

        self._active = True
        self._commands = collected
        self._command_keys = {item.lower() for item in collected}
        # 其他插件的指令：命中这些消息时才需要阻断，闲聊一律放行给监听型插件
        self._foreign_keys = self._all_command_keys() - self._command_keys
        self._fingerprint = fingerprint
        if self._apply_patch(True) or not was_active:
            logger.info(
                f"[wake_all] 已生效，放行 {len(collected)} 条指令："
                f"{'、'.join(sorted(collected))}"
            )

    # ---------- 消息判定 ----------

    def _is_native_wake(self, event: AstrMessageEvent) -> bool:
        """这条消息本来就该唤醒机器人（@、引用、原有前缀、私聊）。"""
        try:
            if event.is_private_chat():
                return True
            self_id = str(event.get_self_id())
            for comp in event.get_messages():
                if isinstance(comp, Comp.At) and str(comp.qq) == self_id:
                    return True
                if isinstance(comp, Comp.AtAll):
                    return True
                if isinstance(comp, Comp.Reply) and str(comp.sender_id) == self_id:
                    return True
        except Exception:  # noqa: BLE001
            return False

        text = (event.message_str or "").lstrip()
        return any(
            prefix and text.startswith(prefix) for prefix in self._native_prefixes
        )

    def _is_allowed(self, text: str) -> bool:
        """匹配规则与 AstrBot 的 CommandFilter 保持一致：等值或「指令 + 空格」。"""
        text = (text or "").strip().lower()
        if not text:
            return False
        return any(
            text == key or text.startswith(f"{key} ") for key in self._command_keys
        )

    def _is_foreign(self, text: str) -> bool:
        """这条消息是别的插件的指令（未勾选）。"""
        text = (text or "").strip().lower()
        if not text:
            return False
        return any(
            text == key or text.startswith(f"{key} ") for key in self._foreign_keys
        )

    @filter.event_message_type(filter.EventMessageType.ALL, priority=_GUARD_PRIORITY)
    async def guard(self, event: AstrMessageEvent):
        """放行目标指令；别人的指令阻断；其余消息只摘掉唤醒标记，不终止事件。

        为什么不能一律 stop：撤回、聊天记录这类插件靠「看到每条消息」工作，
        它们没有指令、只有监听器。全部终止会让它们彻底收不到消息。
        所以只对「确实是其他插件的指令」的消息终止，闲聊和违规内容（链接、
        号码、图片）继续往下走，监听型插件照常处理。
        """
        if not self._active:
            return
        if self._is_native_wake(event):
            return

        text = event.message_str or ""
        if self._is_allowed(text):
            return

        # 不是勾选插件的指令，就撤掉唤醒标记，避免进入 LLM
        event.is_at_or_wake_command = False
        if self._is_foreign(text):
            event.stop_event()

    # ---------- WebUI 页面接口 ----------

    def _register_web_api(self) -> None:
        register = getattr(self.context, "register_web_api", None)
        if not callable(register):
            logger.info(
                "[wake_all] 当前 AstrBot 版本不支持插件页面（需 4.24.2 及以上），"
                "本插件将不会生效"
            )
            return
        try:
            register(
                f"/{_PLUGIN_NAME}/plugins",
                self.page_plugins,
                ["GET"],
                "列出可勾选的插件",
            )
            register(
                f"/{_PLUGIN_NAME}/selection",
                self.page_selection,
                ["GET", "POST"],
                "读取或保存勾选结果",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[wake_all] 注册页面接口失败: {exc}")

    def _payload(self) -> dict:
        return {
            "plugins": self._plugin_items(),
            "selected": list(self._selection),
            "active": self._active,
            "scope": sorted(self._commands),
        }

    async def page_plugins(self):
        from astrbot.api.web import json_response

        return json_response(self._payload())

    async def page_selection(self):
        from astrbot.api.web import error_response, json_response, request

        if request.method == "POST":
            payload = await request.json(default={})
            if not isinstance(payload, dict):
                return error_response("请求体格式错误", status_code=400)

            plugins = payload.get("plugins")
            if payload.get("clear"):
                plugins = []
            if not isinstance(plugins, list):
                return error_response("plugins 必须是列表", status_code=400)

            cleaned = [str(item).strip() for item in plugins if str(item).strip()]
            if not self._save_selection(cleaned):
                return error_response("保存失败，请查看日志", status_code=500)
            return json_response(
                {
                    "ok": True,
                    "selected": cleaned,
                    "active": self._active,
                    "scope": sorted(self._commands),
                }
            )

        return json_response(
            {"selected": list(self._selection), "active": self._active}
        )

    async def terminate(self) -> None:
        """插件被卸载或停用时还原原始唤醒规则。"""
        if self._watch_task is not None:
            self._watch_task.cancel()
            self._watch_task = None
        self._active = False
        self._fingerprint = ()
        self._apply_patch(False)
        logger.info("[wake_all] 已恢复原有唤醒规则")
