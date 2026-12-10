"""Checking uploads and preparing pictures.

Uploads go straight from the browser to S3 (``staging/``) through a presigned
form, and S3 itself refuses files over the size cap. Once the admin confirms
an action, the API reads the staged file and checks it here *by content*, not
by its name: a ``.mov`` renamed to ``.mp4`` is still rejected.

Every rejection says what was wrong and what is allowed.
"""

from __future__ import annotations

import hashlib
import io
import struct

from .errors import AdminError

MAX_VIDEO_BYTES = 2 * 1024 * 1024  # 2 MB, the agreed limit for new move videos
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PICTURE_SIZE = 380  # px; shown at 190 px, so 2x for sharp high-DPI screens
MIN_PICTURE_SIZE = 100
# A 5 MB file can still decode to a gigantic image (and run the server out of
# memory). 60 megapixels covers every phone camera; above that we refuse.
MAX_PICTURE_PIXELS = 60_000_000

# MP4 "major brands" (bytes 8-12). QuickTime ("qt  ") is deliberately absent:
# .mov files don't play in every browser.
MP4_BRANDS = {b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42",
              b"avc1", b"M4V ", b"MSNV", b"dash", b"mmp4"}

UPLOAD_KINDS = {
    # kind: (content type the browser must send, max bytes, allowed extensions)
    "video": ("video/mp4", MAX_VIDEO_BYTES, (".mp4",)),
    "image": ("image/*", MAX_IMAGE_BYTES, (".jpg", ".jpeg", ".png", ".webp")),
}


def human_size(n: int) -> str:
    return f"{n / (1024 * 1024):.2f} MB" if n >= 1024 * 1024 else f"{n / 1024:.0f} KB"


def check_declared_upload(kind: str, filename: str, size: int) -> None:
    """Early check before uploading, from what the browser says about the file.

    The real checks happen again on the actual bytes (:func:`validate_video`,
    :func:`load_image`); this one just gives a fast, clear answer.
    """
    if kind not in UPLOAD_KINDS:
        raise AdminError("invalid_upload_kind", f"Unknown upload type '{kind}'.")
    _, max_bytes, extensions = UPLOAD_KINDS[kind]
    name = (filename or "").lower()
    if not name.endswith(extensions):
        raise AdminError("wrong_file_type",
                         f"'{filename}' is not an allowed file type. Allowed: "
                         f"{', '.join(extensions)}.", details={"allowed": list(extensions)})
    if not isinstance(size, int) or size <= 0:
        raise AdminError("empty_file", f"'{filename}' is empty.")
    if size > max_bytes:
        raise AdminError("file_too_large",
                         f"'{filename}' is {human_size(size)}; the limit is "
                         f"{human_size(max_bytes)}. Compress or trim the video and try again.",
                         details={"size": size, "limit": max_bytes})


def validate_video(data: bytes | None, filename: str = "the video") -> None:
    """Accept only real MP4 files up to 2 MB.

    Checks the size and the MP4 ``ftyp`` header. It cannot confirm the codec
    is H.264 (that needs ffmpeg); browsers play nearly all MP4s from editors.
    """
    if data is None:
        raise AdminError("upload_missing",
                         f"The upload for {filename} was not found. Uploads expire after "
                         "15 minutes (and are cleaned up after a day); upload it again.",
                         status=410)
    if len(data) == 0:
        raise AdminError("empty_file", f"{filename} is empty.")
    if len(data) > MAX_VIDEO_BYTES:
        raise AdminError("file_too_large",
                         f"{filename} is {human_size(len(data))}; the limit is "
                         f"{human_size(MAX_VIDEO_BYTES)}.",
                         details={"size": len(data), "limit": MAX_VIDEO_BYTES})
    if len(data) < 12 or data[4:8] != b"ftyp":
        raise AdminError("not_mp4",
                         f"{filename} is not an MP4 video (its contents don't start with "
                         "an MP4 header), even if its name ends in .mp4. Export it as MP4 "
                         "(H.264) and try again.")
    brand = data[8:12]
    if brand not in MP4_BRANDS:
        shown = brand.decode("latin-1").strip() or "?"
        hint = " That's a QuickTime (.mov) file." if brand == b"qt  " else ""
        raise AdminError("not_mp4",
                         f"{filename} is a '{shown}' file, not a standard MP4.{hint} "
                         "Export it as MP4 (H.264) and try again.", details={"brand": shown})
    # The ftyp box size must be sane, or the file is truncated/corrupt.
    (box_size,) = struct.unpack(">I", data[0:4])
    if box_size < 8 or box_size > len(data):
        raise AdminError("corrupt_video", f"{filename} looks damaged (bad MP4 header).")


def load_image(data: bytes | None, filename: str = "the picture"):
    """Open an uploaded or downloaded picture with Pillow, with clear errors."""
    from PIL import Image, UnidentifiedImageError

    if data is None:
        raise AdminError("upload_missing",
                         f"The upload for {filename} was not found. Uploads expire after "
                         "15 minutes; upload it again.", status=410)
    if not data:
        raise AdminError("empty_file", f"{filename} is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise AdminError("file_too_large", f"{filename} is {human_size(len(data))}; the "
                         f"limit is {human_size(MAX_IMAGE_BYTES)}.")
    try:
        img = Image.open(io.BytesIO(data))  # reads only the header
        if img.width * img.height > MAX_PICTURE_PIXELS:
            raise AdminError("image_too_big",
                             f"{filename} is {img.width}×{img.height} pixels; the limit is "
                             f"{MAX_PICTURE_PIXELS // 1_000_000} megapixels. Resize it and "
                             "try again.", details={"width": img.width, "height": img.height})
        img.verify()  # detects truncated/corrupt files
        img = Image.open(io.BytesIO(data))  # verify() leaves the image unusable
        if img.format == "JPEG":
            # Decode big JPEGs at reduced scale: much less memory, same result
            # (the picture ends up 380×380 anyway).
            img.draft("RGB", (PICTURE_SIZE * 2, PICTURE_SIZE * 2))
        img.load()
    except Image.DecompressionBombError as exc:
        raise AdminError("image_too_big", f"{filename} has too many pixels to process. "
                         "Resize it and try again.") from exc
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise AdminError("not_an_image",
                         f"{filename} is not a readable JPEG, PNG or WebP picture.") from exc
    if img.format not in ("JPEG", "PNG", "WEBP"):
        raise AdminError("wrong_file_type",
                         f"{filename} is a {img.format} file; use JPEG, PNG or WebP.")
    if min(img.size) < MIN_PICTURE_SIZE:
        raise AdminError("image_too_small",
                         f"{filename} is only {img.size[0]}×{img.size[1]} pixels; it needs "
                         f"to be at least {MIN_PICTURE_SIZE}×{MIN_PICTURE_SIZE}.")
    return img


def make_profile_picture(data: bytes | None, filename: str = "the picture") -> bytes:
    """Centre-crop to a square and save as a 380×380 JPEG (shown at 190×190)."""
    from PIL import Image, ImageOps

    img = load_image(data, filename)
    img = ImageOps.exif_transpose(img)  # respect phone camera rotation
    if img.mode not in ("RGB", "L"):
        # Flatten transparency onto black, the site's background colour.
        background = Image.new("RGB", img.size, "black")
        background.paste(img, mask=img.convert("RGBA").split()[-1])
        img = background
    img = ImageOps.fit(img.convert("RGB"), (PICTURE_SIZE, PICTURE_SIZE),
                      method=Image.LANCZOS, centering=(0.5, 0.35))  # keep faces in frame
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88, optimize=True, progressive=True)
    return out.getvalue()


def media_key(data: bytes, ext: str) -> str:
    """Content-addressed key: the same file always gets the same key."""
    return f"media/{hashlib.sha256(data).hexdigest()}{ext}"
