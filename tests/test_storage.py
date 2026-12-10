"""Storage: both stores behave the same, and conditional writes really protect data.

S3Store runs against moto's fake S3, which supports If-Match / If-None-Match
on put_object, so the concurrency guarantee is tested as a real conditional write.
"""

import json

import boto3
import pytest
from moto import mock_aws

from aem.errors import AdminError
from aem.render import MEDIA_CACHE, Page
from aem.storage import SITE_KEY, LocalStore, S3Store, _site_bytes, put_media
from conftest import NOW


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path):
    if request.param == "local":
        yield LocalStore(tmp_path / "bucket")
        return
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="aem-test")
        yield S3Store("aem-test", client=s3)


def seed(store, site):
    return store.save_site(site, None)


def test_missing_data_is_explicit(store):
    with pytest.raises(AdminError) as e:
        store.load_site()
    assert e.value.code == "data_missing" and e.value.status == 500


def test_round_trip(store, site):
    v1 = seed(store, site)
    loaded, version = store.load_site()
    assert loaded.to_dict() == site.to_dict() and version == v1


def test_first_save_refuses_to_overwrite_existing_data(store, site):
    seed(store, site)
    with pytest.raises(AdminError) as e:
        store.save_site(site, None)
    assert e.value.code == "stale_version" and e.value.status == 409


def test_stale_version_is_rejected_and_data_kept(store, site):
    v1 = seed(store, site)
    site.wrestler("w_aaron").status = "alumni"
    v2 = store.save_site(site, v1)
    assert v2 != v1
    site.wrestler("w_marq").status = "alumni"
    with pytest.raises(AdminError) as e:
        store.save_site(site, v1)  # based on the old version
    assert e.value.status == 409 and e.value.code == "stale_version"
    loaded, version = store.load_site()
    assert version == v2 and loaded.wrestler("w_marq").status == "active"


def test_corrupt_data_is_explicit(store):
    store.put_bytes(SITE_KEY, b"{broken", "application/json", "no-store")
    with pytest.raises(AdminError) as e:
        store.load_site()
    assert e.value.code == "data_corrupt"


def test_objects_pages_listing_and_delete(store):
    assert store.get_bytes("nope.html") is None and store.size("nope.html") is None
    pages = [Page(f"men/W{i}/index.html", b"<p>%d</p>" % i, "text/html", "max-age=60")
             for i in range(5)]
    store.put_pages(pages)
    assert store.list_keys("men/") == sorted(p.key for p in pages)
    assert store.size("men/W1/index.html") == len(b"<p>1</p>")
    store.delete_keys(["men/W1/index.html", "men/missing.html"])
    assert "men/W1/index.html" not in store.list_keys("men/")
    store.delete_keys([])


def test_put_media_skips_existing(store):
    put_media(store, "media/abc.mp4", b"first", "video/mp4")
    put_media(store, "media/abc.mp4", b"second", "video/mp4")
    assert store.get_bytes("media/abc.mp4") == b"first"


def test_audit_entries_are_separate_files(store):
    store.append_audit({"summary": "one"}, NOW)
    store.append_audit({"summary": "two"}, NOW)
    keys = store.list_keys("audit/2026/12/")
    assert len(keys) == 2
    assert {json.loads(store.get_bytes(k))["summary"] for k in keys} == {"one", "two"}


def test_s3_headers_and_presigned_post():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="aem-test")
        store = S3Store("aem-test", client=s3)
        put_media(store, "media/x.mp4", b"v", "video/mp4")
        head = s3.head_object(Bucket="aem-test", Key="media/x.mp4")
        assert head["CacheControl"] == MEDIA_CACHE and head["ContentType"] == "video/mp4"
        post = store.presign_upload("staging/abc.mp4", "video/mp4", 2 * 1024 * 1024)
        assert post["fields"]["key"] == "staging/abc.mp4"
        policy = json.loads(__import__("base64").b64decode(post["fields"]["policy"]))
        assert ["content-length-range", 1, 2 * 1024 * 1024] in policy["conditions"]


def test_s3_delete_batches_over_1000():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="aem-test")
        store = S3Store("aem-test", client=s3)
        keys = [f"p/{i}.html" for i in range(1203)]
        for k in keys:
            s3.put_object(Bucket="aem-test", Key=k, Body=b"x")
        assert len(store.list_keys("p/")) == 1203  # paginates past 1000
        store.delete_keys(keys)
        assert store.list_keys("p/") == []


def test_local_store_refuses_path_escape(tmp_path):
    store = LocalStore(tmp_path / "bucket")
    with pytest.raises(AdminError) as e:
        store.put_bytes("../outside.txt", b"x", "text/plain", "no-store")
    assert e.value.code == "bad_key"


def test_site_bytes_are_compact_utf8(site):
    body = _site_bytes(site)
    assert "Topé".encode("utf-8") in body and b"\n" not in body


def test_upload_form_uses_the_buckets_regional_address(monkeypatch):
    """The global s3.amazonaws.com address redirects for new buckets outside
    us-east-1, without CORS headers, so browser uploads fail."""
    monkeypatch.setenv("AWS_REGION", "us-east-2")
    with mock_aws():
        boto3.client("s3", region_name="us-east-2").create_bucket(
            Bucket="aem-test", CreateBucketConfiguration={"LocationConstraint": "us-east-2"})
        form = S3Store("aem-test").presign_upload("staging/" + "a" * 32 + ".mp4", "video/mp4", 100)
    assert form["url"] == "https://aem-test.s3.us-east-2.amazonaws.com/"
