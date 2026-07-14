from ozon_repair.ozon.classifier import TitleErrorClassifier


def test_accepts_name_attribute_error(title_error: dict) -> None:
    decision = TitleErrorClassifier().classify(title_error)
    assert decision.supported is True
    assert decision.rule_version == "title-v1"


def test_rejects_image_error_even_when_description_mentions_name(image_error: dict) -> None:
    decision = TitleErrorClassifier().classify(image_error)
    assert decision.supported is False
    assert decision.reason == "excluded_non_title_attribute"
