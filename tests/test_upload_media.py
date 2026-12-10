"""tools/upload_media.py: the one-time upload of the migrated site to S3."""

import json

import boto3
import pytest
from moto import mock_aws

import upload_media
from aem.storage import SITE_KEY, S3Store, _site_bytes

KEY1 = "media/" + "a" * 64 + ".mp4"
KEY2 = "media/" + "b" * 64 + ".jpg"


@pytest.fixture
def bucket(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="aem-test")
        yield s3


@pytest.fixture
def files(tmp_path, site):
    (tmp_path / "a.mp4").write_bytes(b"video")
    (tmp_path / "b.jpg").write_bytes(b"picture")
    manifest = {KEY1: str(tmp_path / "a.mp4"), KEY2: str(tmp_path / "b.jpg")}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "site.json").write_bytes(_site_bytes(site))
    return tmp_path


def run(files, *extra):
    return upload_media.main(["--bucket", "aem-test", "--manifest", str(files / "manifest.json"),
                              "--data", str(files / "site.json"), *extra])


def test_uploads_media_with_type_and_cache_then_data(bucket, files):
    assert run(files) == 0
    head = bucket.head_object(Bucket="aem-test", Key=KEY1)
    assert head["ContentType"] == "video/mp4"
    assert head["CacheControl"] == "public, max-age=31536000, immutable"
    assert bucket.head_object(Bucket="aem-test", Key=KEY2)["ContentType"] == "image/jpeg"
    assert bucket.head_object(Bucket="aem-test", Key=SITE_KEY)


def test_rerun_skips_uploaded_files_and_keeps_edited_data(bucket, files, capsys):
    run(files)
    bucket.put_object(Bucket="aem-test", Key=SITE_KEY, Body=b'{"edited": true}')
    assert run(files) == 0
    out = capsys.readouterr().out
    assert "0 to upload" in out and "kept the bucket's data/site.json" in out
    assert bucket.get_object(Bucket="aem-test", Key=SITE_KEY)["Body"].read() == b'{"edited": true}'


def test_replace_data_overwrites_on_purpose(bucket, files, site):
    run(files)
    store = S3Store("aem-test", client=bucket)
    changed, version = store.load_site()
    changed.wrestlers = changed.wrestlers[:1]
    store.save_site(changed, version)
    assert run(files, "--replace-data") == 0
    assert len(store.load_site()[0].wrestlers) == len(site.wrestlers)


def test_missing_local_file_uploads_nothing(bucket, files, capsys):
    (files / "b.jpg").unlink()
    assert run(files) == 1
    assert "missing local file" in capsys.readouterr().err
    assert "Contents" not in bucket.list_objects_v2(Bucket="aem-test")


def test_dry_run_uploads_nothing(bucket, files, capsys):
    assert run(files, "--dry-run") == 0
    assert "2 to upload" in capsys.readouterr().out
    assert "Contents" not in bucket.list_objects_v2(Bucket="aem-test")
