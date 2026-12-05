"""去掉 @ 与唤醒前缀限制，任意消息都能直接唤醒机器人，加载即生效。"""

from collections.abc import Iterator

from astrbot.api import logger
from astrbot.api.star import Context, Star

_WILDCARD_PREFIX = ""


class WakeAllPlugin(Star):
    """往唤醒前缀列表末尾追加一个空字符串。

    AstrBot 判断是否唤醒用的是 message_str.startswith(prefix)，
    而任意字符串都以空串开头，所以任何消息都会被判定为已唤醒。
    空前缀不剥离任何字符，消息原文完整传给后续插件。
    """

    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self._apply(True)

    async def initialize(self) -> None:
        """插件热重载时补一次，幂等写入不会重复追加。"""
        self._apply(True)

    def _iter_configs(self) -> Iterator[dict]:
        """默认配置与多配置文件都要覆盖，否则换了档案就不生效。"""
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

    def _apply(self, enable: bool) -> None:
        """追加或移除空前缀；幂等，重复调用不会叠加。"""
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

        if changed:
            logger.info(
                "[wake_all] 已开启全量唤醒，任意消息都能直接触发"
                if enable
                else "[wake_all] 已恢复原有唤醒规则"
            )

    async def terminate(self) -> None:
        """插件被停用或卸载时摘掉空前缀，不留残余。"""
        self._apply(False)
