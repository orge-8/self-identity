# -*- coding: utf-8 -*-
"""图片读写纯模块：格式嗅探 / Base64 编码 / MIME 推断 / 本地文件读取。

纯模块纪律：不 import maibot_sdk、不出现 ctx——全部能力经参数注入，
可脱机单测。允许使用标准库与 Pillow（可选依赖，缺失时功能降级）。

v1.4.0：随 VLM 比对移除「消息取图 / Base64 解码 / 严格魔数」一族函数
（compare_with_self_image 不再读任何入站图片）；保留图库与头像所需的读写能力。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Optional, Tuple

#: 支持的人设图扩展名（小写、含点）
SUPPORTED_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})

#: 下载图片的体积上限（15 MB，与参考实现一致）
MAX_IMAGE_BYTES = 15 * 1024 * 1024

#: 各格式的文件头魔数
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_GIF_MAGIC = b"GIF8"
_BMP_MAGIC = b"BM"


def sniff_format(image_bytes: bytes, default: str = "png") -> str:
    """按文件头嗅探图片格式，返回 jpeg/png/gif/webp/bmp 之一。"""
    if image_bytes.startswith(_JPEG_MAGIC):
        return "jpeg"
    if image_bytes.startswith(_PNG_MAGIC):
        return "png"
    if image_bytes.startswith(_GIF_MAGIC):
        return "gif"
    if len(image_bytes) >= 12 and image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "webp"
    if image_bytes.startswith(_BMP_MAGIC):
        return "bmp"
    return default


def format_from_name(file_name: str, default: str = "png") -> str:
    """按扩展名猜图片格式（jpg 归一为 jpeg）。"""
    suffix = Path(file_name).suffix.lower().lstrip(".")
    if suffix in {"jpg", "jpeg", "png", "webp", "gif", "bmp"}:
        return "jpeg" if suffix == "jpg" else suffix
    return default


def is_supported_suffix(file_name: str) -> bool:
    """判断文件名是否是支持的人设图扩展名。"""
    return Path(file_name).suffix.lower() in SUPPORTED_SUFFIXES


def mime_type(image_format: str) -> str:
    """把内部格式名转成 MIME 类型（jpg 归一为 jpeg）。"""
    normalized = (image_format or "png").strip().lower()
    if normalized == "jpg":
        normalized = "jpeg"
    return f"image/{normalized}"


def suffix_for_format(image_format: str) -> str:
    """把内部格式名转回常规扩展名（jpeg → jpg）。"""
    normalized = (image_format or "png").strip().lower()
    return "jpg" if normalized == "jpeg" else normalized


def to_base64(image_bytes: bytes) -> str:
    """图片二进制 → Base64 文本。"""
    return base64.b64encode(image_bytes).decode("utf-8")


def read_image_file(image_path: Path) -> Optional[Tuple[str, str]]:
    """读本地图片文件，返回 (格式, Base64)；不存在/读不了返回 None。"""
    try:
        if not image_path.is_file():
            return None
        image_bytes = image_path.read_bytes()
    except OSError:
        return None
    if not image_bytes:
        return None
    image_format = sniff_format(image_bytes, format_from_name(image_path.name))
    return image_format, to_base64(image_bytes)
