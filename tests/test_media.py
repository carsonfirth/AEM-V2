"""Upload checks: by content, with clear errors, at the exact limits."""

import io

import pytest
from PIL import Image

from aem import media
from aem.errors import AdminError

MB = 1024 * 1024


def mp4(size=1000, brand=b"isom", box=24):
    head = box.to_bytes(4, "big") + b"ftyp" + brand + b"\x00\x00\x02\x00isomiso2"
    return head + b"\x00" * (size - len(head))


def image(fmt="JPEG", size=(500, 300), mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, (255, 0, 0, 0) if mode == "RGBA" else "red").save(out, fmt)
    return out.getvalue()


def code_of(fn, *args):
    with pytest.raises(AdminError) as e:
        fn(*args)
    return e.value.code


# ---- declared uploads ----

@pytest.mark.parametrize("kind,name,size,code", [
    ("video", "a.mov", 100, "wrong_file_type"),
    ("video", "a.MP4.txt", 100, "wrong_file_type"),
    ("video", "a.mp4", 0, "empty_file"),
    ("video", "a.mp4", 2 * MB + 1, "file_too_large"),
    ("image", "a.gif", 100, "wrong_file_type"),
    ("image", "a.png", 5 * MB + 1, "file_too_large"),
    ("audio", "a.mp3", 100, "invalid_upload_kind"),
])
def test_declared_upload_rejections(kind, name, size, code):
    assert code_of(media.check_declared_upload, kind, name, size) == code


def test_declared_upload_accepts_limits_and_upper_case():
    media.check_declared_upload("video", "Clip.MP4", 2 * MB)
    media.check_declared_upload("image", "me.JPEG", 5 * MB)


# ---- videos ----

def test_video_exactly_2mb_ok_and_one_more_byte_rejected():
    media.validate_video(mp4(2 * MB))
    assert code_of(media.validate_video, mp4(2 * MB + 1)) == "file_too_large"


@pytest.mark.parametrize("data,code", [
    (None, "upload_missing"),
    (b"", "empty_file"),
    (b"hello", "not_mp4"),
    (b"\x1aE\xdf\xa3" + b"\x00" * 100, "not_mp4"),  # WebM/MKV
    (mp4(brand=b"qt  "), "not_mp4"),  # QuickTime .mov
    (mp4(box=4), "corrupt_video"),
    (mp4(size=100, box=5000), "corrupt_video"),
])
def test_bad_videos(data, code):
    assert code_of(media.validate_video, data) == code


def test_mov_error_mentions_quicktime():
    with pytest.raises(AdminError) as e:
        media.validate_video(mp4(brand=b"qt  "), "clip.mp4")
    assert "QuickTime" in e.value.message and "clip.mp4" in e.value.message


def test_upload_missing_is_410():
    with pytest.raises(AdminError) as e:
        media.validate_video(None)
    assert e.value.status == 410


@pytest.mark.parametrize("brand", [b"mp42", b"M4V ", b"iso5", b"avc1"])
def test_common_mp4_brands_pass(brand):
    media.validate_video(mp4(brand=brand))


# ---- pictures ----

@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_profile_picture_is_380_square_jpeg(fmt):
    out = media.make_profile_picture(image(fmt, (800, 450)))
    img = Image.open(io.BytesIO(out))
    assert img.format == "JPEG" and img.size == (380, 380)


def test_transparent_png_is_flattened_onto_black():
    out = media.make_profile_picture(image("PNG", (200, 200), "RGBA"))
    img = Image.open(io.BytesIO(out)).convert("RGB")
    r, g, b = img.getpixel((190, 190))
    assert r < 20 and g < 20 and b < 20


@pytest.mark.parametrize("data,code", [
    (None, "upload_missing"),
    (b"", "empty_file"),
    (b"not an image at all", "not_an_image"),
    (image("JPEG")[:200], "not_an_image"),  # truncated
    (image("GIF"), "wrong_file_type"),
    (image("JPEG", (80, 300)), "image_too_small"),
    (b"\xff\xd8" + b"\x00" * (5 * MB), "file_too_large"),
])
def test_bad_pictures(data, code):
    assert code_of(media.make_profile_picture, data) == code


def test_media_key_is_content_hash():
    assert media.media_key(b"a", ".mp4") == media.media_key(b"a", ".mp4")
    assert media.media_key(b"a", ".mp4") != media.media_key(b"b", ".mp4")
    assert media.media_key(b"a", ".jpg").startswith("media/") and len(media.media_key(b"a", ".jpg")) == 74


def test_human_size():
    assert media.human_size(2 * MB) == "2.00 MB" and media.human_size(2048) == "2 KB"


def test_gigantic_image_is_refused_before_decoding():
    out = io.BytesIO()
    Image.new("1", (8000, 8000)).save(out, "PNG")  # 64 megapixels, tiny file
    with pytest.raises(AdminError) as e:
        media.make_profile_picture(out.getvalue())
    assert e.value.code == "image_too_big" and "8000×8000" in e.value.message


def test_large_jpeg_still_becomes_380_square():
    out = media.make_profile_picture(image("JPEG", (4000, 3000)))
    assert Image.open(io.BytesIO(out)).size == (380, 380)
