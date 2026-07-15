"""Human-approved Chinese-to-Russian title vocabulary."""

from types import MappingProxyType

VERSION = "manual-2026-07-15-v1"

_ENTRIES = MappingProxyType(
    {
        "圣诞装饰品": "Рождественские украшения",
        "汽车贴纸": "Автомобильные наклейки",
        "袖珍钥匙扣": "Миниатюрные брелоки",
        "汽车专用工具": "Специальные автомобильные инструменты",
        "钱包": "Кошельки",
        "铅笔盒": "Пеналы",
        "宠物玩具": "Игрушки для домашних животных",
        "工具箱": "Ящики для инструментов",
        "按摩配件": "Аксессуары для массажа",
    }
)


def entries() -> dict[str, str]:
    """Return a mutable copy of the approved vocabulary."""
    return dict(_ENTRIES)
