MIME_EXTENSION_MAP = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/x-matroska": "mkv",
    "video/webm": "webm",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/heic": "heic",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/flac": "flac",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "application/zip": "zip",
    "application/pdf": "pdf",
}

DEFAULT_EXTENSION = "bin"


def infer_extension(file_name=None, mime_type=None, attribute_kinds=(), is_photo=False):
    """按优先级推断扩展名（不含点）。顺序：文件名 → mime → 文档属性 → 图片 → 兜底。"""
    if file_name and "." in file_name:
        ext = file_name.rsplit(".", 1)[-1].strip().lower()
        if ext:
            return ext

    if mime_type:
        ext = MIME_EXTENSION_MAP.get(mime_type.strip().lower())
        if ext:
            return ext

    kinds = set(attribute_kinds or ())
    if "video" in kinds or "animated" in kinds:
        return "mp4"
    if "voice" in kinds or "round" in kinds:
        return "ogg"
    if "audio" in kinds:
        return "mp3"
    if "sticker" in kinds:
        return "webp"

    if is_photo:
        return "jpg"

    return DEFAULT_EXTENSION
