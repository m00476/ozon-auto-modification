"""Versioned, explicitly conservative title-error rules."""

TITLE_RULE_VERSION = "title-v1"
ALLOWED_ERROR_CODES = frozenset({"DESCRIPTION_DECLINE"})
APPROVED_TITLE_PATTERNS = ("название слишком длин", "грамматика названия")
EXCLUDED_ATTRIBUTE_NAMES = frozenset({"图像", "图片", "主图", "照片"})
EXCLUDED_TERMS = ("изображ", "фото", "главн")
