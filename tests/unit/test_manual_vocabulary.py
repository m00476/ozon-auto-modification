from ozon_repair.candidates import manual_vocabulary

EXPECTED_ENTRIES = {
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


def test_manual_vocabulary_version_and_entries_are_exact() -> None:
    assert manual_vocabulary.VERSION == "manual-2026-07-15-v1"
    assert manual_vocabulary.entries() == EXPECTED_ENTRIES


def test_entries_returns_a_fresh_copy() -> None:
    returned_entries = manual_vocabulary.entries()
    returned_entries["圣诞装饰品"] = "changed"

    assert manual_vocabulary.entries() == EXPECTED_ENTRIES
