# -*- coding: utf-8 -*-
"""图片读写纯模块：格式嗅探 / Base64 编码 / MIME 推断 / 本地文件读取。

纯模块纪律：不 import maibot_sdk、不出现 ctx——全部能力经参数注入，
可脱机单测。允许使用标准库与 Pillow（可选依赖，缺失时功能降级）。

v1.4.0：随 VLM 比对移除「消息取图 / Base64 解码 / 严格魔数」一族函数
（compare_with_self_image 不再读任何入站图片）；保留图库与头像所需的读写能力。

v1.5.0：新增 ``downscale_for_context`` —— **原图进模型上下文前按长边等比压缩**。
读取上限 ``MAX_IMAGE_BYTES`` 不变（仍是 15 MB 的「能不能读」闸门），
压缩解决的是另一件事：一张 4000×6000 的立绘 base64 进上下文会吃掉大量 token，
而模型看清人设根本不需要那个分辨率。Pillow 缺失时原样返回（功能降级，不报错）。
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Optional, Tuple

try:  # 可选依赖：与 gallery_si 同口径，缺失时压缩降级为原样返回
    from PIL import Image

    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - 真机未装 Pillow 时走降级
    Image = None  # type: ignore[assignment]
    PIL_AVAILABLE = False

#: 支持的人设图扩展名（小写、含点）
SUPPORTED_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})

#: 下载图片的体积上限（15 MB，与参考实现一致）
MAX_IMAGE_BYTES = 15 * 1024 * 1024

#: 进上下文前的默认长边像素（可在配置里改；0 = 不压缩）
DEFAULT_CONTEXT_MAX_EDGE = 2048

#: 压缩后重编码的 JPEG 质量
CONTEXT_JPEG_QUALITY = 88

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


def downscale_for_context(
    image_bytes: bytes,
    max_edge: int = DEFAULT_CONTEXT_MAX_EDGE,
    *,
    image_format: str = "",
) -> Tuple[bytes, str, bool]:
    """原图进上下文前按长边等比压缩。

    Args:
        image_bytes: 原图字节。
        max_edge: 长边上限像素；``<= 0`` 表示不压缩。
        image_format: 已知格式（嗅探结果），空则自行嗅探。

    Returns:
        ``(字节, 格式, 是否真的压缩过)``。以下情形原样返回 ``(原字节, 原格式, False)``：
        不压缩开关、Pillow 缺失、长边已达标、GIF（动图不重编码）、解码失败。
        **任何异常都不向上抛**——压缩是优化项，不该让取图工具失败。

    透明通道保留为 PNG；不透明图重编码为 JPEG（体积远小于 PNG）。
    """
    original_format = (image_format or sniff_format(image_bytes)).lower()
    if max_edge is None or int(max_edge) <= 0 or not PIL_AVAILABLE or not image_bytes:
        return image_bytes, original_format, False
    if original_format == "gif":  # 动图重编码会丢帧，直接放行
        return image_bytes, original_format, False
    try:
        limit = int(max_edge)
        with Image.open(io.BytesIO(image_bytes)) as image:
            width, height = image.size
            if max(width, height) <= limit:
                return image_bytes, original_format, False
            scale = limit / float(max(width, height))
            new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
            resized = image.resize(new_size, Image.Resampling.LANCZOS)
            has_alpha = resized.mode in {"RGBA", "LA", "PA"} or (
                resized.mode == "P" and "transparency" in resized.info
            )
            buffer = io.BytesIO()
            if has_alpha:
                resized.convert("RGBA").save(buffer, format="PNG", optimize=True)
                out_format = "png"
            else:
                resized.convert("RGB").save(
                    buffer, format="JPEG", quality=CONTEXT_JPEG_QUALITY, optimize=True
                )
                out_format = "jpeg"
            data = buffer.getvalue()
        if not data or len(data) >= len(image_bytes):
            # 压完反而更大（小图重编码）→ 用原图，别做负优化
            return image_bytes, original_format, False
        return data, out_format, True
    except Exception:  # noqa: BLE001 - 压缩失败一律降级为原图
        return image_bytes, original_format, False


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
