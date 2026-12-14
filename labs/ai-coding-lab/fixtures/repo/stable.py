"""与任务无关的稳定工具函数：基线里本来就应该全绿，用来检测回归。"""
import re


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "untitled"


def is_blank(text: str) -> bool:
    return not text or not text.strip()


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
