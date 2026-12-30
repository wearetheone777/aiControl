"""F104 补 S3 兼容对象存储同步：SigV4 签名向量、配置校验、上传 / 列桶 / 取回 / 还原 / 清理、失败分类、虚拟主机风格。

S3 一律用内存里的假服务（httpx.MockTransport）：按路径风格或虚拟主机风格认桶，支持 ListObjectsV2 / PUT / GET / DELETE。
不联网、不碰真实数据目录。SigV4 用 AWS 文档的 GET Object 示例向量核对签名值。
"""
import json
import os
from urllib.parse import unquote

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import sync_service  # noqa: E402

ENDPOINT = "https://s3.example.test"
BUCKET = "aicon-sync"
REGION = "ap-east-1"
AK, SK = "AKtestkey123", "SKtestsecret456"
PASSPHRASE = "sync-passphrase-s3"
PREFIX = "backups/"


def _xml_error(code, message="boom"):
    return (f'<?xml version="1.0" encoding="UTF-8"?><Error><Code>{code}</Code>'
            f'<Message>{message}</Message></Error>').encode()


class FakeS3:
    """内存里的假 S3（路径风格 / 虚拟主机风格都认）。"""

    def __init__(self, bucket=BUCKET, exists=True):
        self.bucket = bucket
        self.exists = exists
        self.objects: dict = {}          # key -> bytes
        self.calls: list = []            # (方法, host, 路径, 查询串, 头, 请求体)
        self.fail: dict = {}             # 方法 -> (状态码, code, message)

    def _bucket_of(self, request) -> tuple[str, str]:
        host = request.headers.get("host", "")
        path = unquote(request.url.path)
        if host.startswith(self.bucket + "."):
            return self.bucket, path.lstrip("/")
        head = "/" + self.bucket
        if path == head:
            return self.bucket, ""
        if path.startswith(head + "/"):
            return self.bucket, path[len(head) + 1:]
        return "", path.lstrip("/")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.method.upper()
        bucket, key = self._bucket_of(request)
        query = dict(request.url.params)
        headers = {k.lower(): v for k, v in request.headers.items()}
        self.calls.append((method, headers.get("host", ""), request.url.path, query, headers, request.content))
        if method in self.fail:
            status, code, message = self.fail[method]
            return httpx.Response(status, content=_xml_error(code, message), headers={"content-type": "application/xml"})
        if not self.exists or bucket != self.bucket:
            return httpx.Response(404, content=_xml_error("NoSuchBucket", "The specified bucket does not exist"))
        if method == "GET" and query.get("list-type") == "2":
            prefix = query.get("prefix", "")
            rows = []
            for name in sorted(self.objects):
                if not name.startswith(prefix):
                    continue
                content = self.objects[name]
                rows.append(f"<Contents><Key>{name}</Key><LastModified>2026-12-22T01:00:00.000Z</LastModified>"
                            f"<ETag>\"etag\"</ETag><Size>{len(content)}</Size><StorageClass>STANDARD</StorageClass></Contents>")
            body = ('<?xml version="1.0" encoding="UTF-8"?>'
                    '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                    f"<Name>{self.bucket}</Name><Prefix>{prefix}</Prefix><KeyCount>{len(rows)}</KeyCount>"
                    "<MaxKeys>1000</MaxKeys><IsTruncated>false</IsTruncated>" + "".join(rows) + "</ListBucketResult>")
            return httpx.Response(200, content=body.encode(), headers={"content-type": "application/xml"})
        if method == "PUT":
            self.objects[key] = request.content
            return httpx.Response(200)
        if method == "GET":
            if key not in self.objects:
                return httpx.Response(404, content=_xml_error("NoSuchKey", "The specified key does not exist."))
            return httpx.Response(200, content=self.objects[key])
        if method == "DELETE":
            if self.objects.pop(key, None) is None:
                return httpx.Response(404, content=_xml_error("NoSuchKey", "no such key"))
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def configured(**over):
    body = {"sync_enabled": True, "sync_backend": "s3", "s3_endpoint": ENDPOINT, "s3_bucket": BUCKET,
            "s3_region": REGION, "s3_prefix": PREFIX.rstrip("/"), "s3_access_key": AK, "s3_secret_key": SK,
            "sync_passphrase": PASSPHRASE, "sync_keep": 2, **over}
    return sync_service.save_config(body)


def fake(monkeypatch, exists=True):
    srv = FakeS3(exists=exists)
    monkeypatch.setattr(sync_service, "TRANSPORT", httpx.MockTransport(srv))
    return srv


# ---------------------------------------------------------------- SigV4
def test_sigv4_matches_the_aws_get_object_reference_vector():
    """AWS 文档「Signature Version 4: GET Object」示例：签名值应逐字节一致。"""
    headers = sync_service.sigv4_headers(
        "GET", "examplebucket.s3.amazonaws.com", "/test.txt", [], {"Range": "bytes=0-9"},
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        access_key="AKIAIOSFODNN7EXAMPLE", secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1", amzdate="20130524T000000Z")
    assert headers["X-Amz-Date"] == "20130524T000000Z"
    assert headers["X-Amz-Content-SHA256"] == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert headers["Range"] == "bytes=0-9"
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


def test_payload_hash_changes_the_signature():
    common = dict(access_key=AK, secret_key=SK, region=REGION, amzdate="20261222T010000Z")
    empty = sync_service.sigv4_headers("PUT", "h", "/b/k", [], None, sync_service._sha256_hex(b""), **common)
    filled = sync_service.sigv4_headers("PUT", "h", "/b/k", [], None, sync_service._sha256_hex(b"{}"), **common)
    assert empty["Authorization"] != filled["Authorization"]
    assert "x-amz-content-sha256" in empty["Authorization"].split("SignedHeaders=")[1].split(",")[0]


# ---------------------------------------------------------------- 地址与配置
@pytest.mark.parametrize("value, expected", [
    ("https://s3.us-east-1.amazonaws.com", "https://s3.us-east-1.amazonaws.com"),
    ("  HTTP://127.0.0.1:9000/  ", "http://127.0.0.1:9000"),
    ("https://gw.example.com/s3/", "https://gw.example.com/s3"),
])
def test_clean_endpoint_normalizes(value, expected):
    assert sync_service.clean_endpoint(value) == expected


@pytest.mark.parametrize("value, word", [
    ("ftp://s3.example.com", "http"), ("https://ak:sk@s3.example.com", "不要写进地址"),
    ("https://s3.example.com/?x=1", "查询串"), ("https://s3.example.com/#a", "查询串"), ("https://", "主机名"),
])
def test_clean_endpoint_rejects(value, word):
    with pytest.raises(sync_service.SyncError, match=word):
        sync_service.clean_endpoint(value)


def test_clean_bucket_region_prefix():
    assert sync_service.clean_prefix(" backups ") == "backups/"
    assert sync_service.clean_prefix("/a/b") == "a/b/"
    assert sync_service.clean_prefix("") == "" and sync_service.clean_prefix("/") == ""
    for bad in ("../x", "a b", "a?b"):
        with pytest.raises(sync_service.SyncError):
            sync_service.clean_prefix(bad)
    with pytest.raises(sync_service.SyncError, match="存储桶"):
        sync_service.clean_bucket("Bad_Bucket")
    with pytest.raises(sync_service.SyncError, match="存储桶"):
        sync_service.clean_bucket("a..b")
    with pytest.raises(sync_service.SyncError, match="区域"):
        sync_service.clean_region("us east 1")


def test_s3_config_is_saved_without_leaking_secrets(client):
    out = client.put("/api/sync/config", json={"sync_enabled": True, "sync_backend": "s3"})
    assert out.status_code == 422 and "S3 端点" in out.json()["detail"]
    out = client.put("/api/sync/config", json={"sync_backend": "ftp"})
    assert out.status_code == 422 and "同步后端" in out.json()["detail"]
    out = client.put("/api/sync/config", json={"s3_bucket": "Bad_Bucket"})
    assert out.status_code == 422 and "存储桶" in out.json()["detail"]
    out = client.put("/api/sync/config", json={"s3_prefix": "../escape"})
    assert out.status_code == 422 and "前缀" in out.json()["detail"]

    data = client.put("/api/sync/config", json={
        "sync_enabled": True, "sync_backend": "s3", "s3_endpoint": ENDPOINT + "/", "s3_bucket": BUCKET,
        "s3_region": REGION, "s3_prefix": PREFIX.rstrip("/"), "s3_access_key": AK, "s3_secret_key": SK,
        "sync_passphrase": PASSPHRASE, "sync_keep": 3}).json()["data"]
    assert data["backend"] == "s3" and data["configured"] is True and data["problem"] == ""
    assert data["bucket"] == BUCKET and data["region"] == REGION and data["prefix"] == "backups"
    assert sync_service._config()["prefix"] == PREFIX
    assert data["access_key"] == AK and data["secret_key_set"] is True and data["path_style"] is True
    assert data["endpoint"] == ENDPOINT + "/" and data["passphrase_set"] is True
    assert sync_service._config()["endpoint"] == ENDPOINT
    assert SK not in json.dumps(data) and PASSPHRASE not in json.dumps(data) and "s3_secret_key" not in data
    # 密钥不传 = 沿用；传空串 = 清除
    data = client.put("/api/sync/config", json={"sync_passphrase": ""}).json()["data"]
    assert data["passphrase_set"] is False and data["secret_key_set"] is True
    # 通用设置接口改不到 S3 同步键
    client.put("/api/notify/config", json={"s3_endpoint": "https://evil.example", "s3_bucket": "evil"})
    assert sync_service._config()["endpoint"] == ENDPOINT and sync_service._config()["bucket"] == BUCKET


def test_s3_settings_are_not_carried_in_backups():
    configured()
    from app.services import backup_service
    payload = backup_service._decrypt(backup_service.export("another-pass"), "another-pass")
    assert not [key for key in payload["settings"] if key.startswith(("sync", "s3_"))]


# ---------------------------------------------------------------- 上传 / 列表 / 下载 / 还原 / 清理
def test_upload_list_download_restore_and_prune_via_s3(monkeypatch):
    srv = fake(monkeypatch)
    configured()
    db.insert("accounts", {"platform": "trae", "alias": "一号", "status": "active",
                           "credential_ref": security.encrypt(json.dumps({"token": "t1", "device_id": "1234567890123456"})),
                           "created_at": db.now()})

    first = sync_service.upload(now="2026-12-22 10:00:00")
    assert first["ok"] is True and first["filename"] == "aicontrol-sync-20261222-100000.json"
    key = PREFIX + "aicontrol-sync-20261222-100000.json"
    assert key in srv.objects
    envelopes = json.loads(srv.objects[key])
    assert envelopes["format"] == sync_service.backup_service.FORMAT and envelopes["summary"]["accounts"] == 1
    method, host, path, query, headers, body = [c for c in srv.calls if c[0] == "PUT"][-1]
    assert host == "s3.example.test" and path == f"/{BUCKET}/{key}"
    assert headers["authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={AK}/")
    signed = headers["authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")
    assert signed == ["content-type", "host", "x-amz-content-sha256", "x-amz-date"]
    assert headers["content-type"] == "application/json" and headers["x-amz-date"].endswith("Z")
    assert headers["x-amz-content-sha256"] == sync_service._sha256_hex(body)

    # 再传两份：keep=2，最旧的那份被清理
    assert sync_service.upload(now="2026-12-22 11:00:00")["ok"] is True
    third = sync_service.upload(now="2026-12-22 12:00:00")
    assert third["ok"] is True and third["removed"] == ["aicontrol-sync-20261222-100000.json"]
    assert sorted(srv.objects) == [PREFIX + "aicontrol-sync-20261222-110000.json",
                                   PREFIX + "aicontrol-sync-20261222-120000.json"]
    deletes = [c for c in srv.calls if c[0] == "DELETE"]
    assert deletes and deletes[-1][2] == f"/{BUCKET}/{key}"
    assert "清理云端旧备份 1 份" in third["message"]

    # 桶里别的对象不认：列表只返回 aicontrol-sync-*.json
    srv.objects[PREFIX + "notes.txt"] = b"hello"
    srv.objects["other/aicontrol-sync-20261201-000000.json"] = b"{}"
    files = sync_service.list_remote()
    assert [f["filename"] for f in files] == ["aicontrol-sync-20261222-120000.json", "aicontrol-sync-20261222-110000.json"]
    assert files[0]["size"] > 0 and files[0]["last_modified"].startswith("2026-12-22T")
    list_call = [c for c in srv.calls if c[0] == "GET" and c[3].get("list-type") == "2"][-1]
    assert list_call[3]["prefix"] == PREFIX + "aicontrol-sync-" and list_call[2] == f"/{BUCKET}"
    assert list_call[4]["authorization"].split("SignedHeaders=")[1].split(",")[0] == "host;x-amz-content-sha256;x-amz-date"

    # 取回信封 → 还原（merge）：先加一个本机没有的账号
    envelope = sync_service.download("aicontrol-sync-20261222-120000.json")
    assert envelope["format"] == sync_service.backup_service.FORMAT
    db.insert("accounts", {"platform": "trae", "alias": "二号", "status": "active",
                           "credential_ref": security.encrypt(json.dumps({"token": "t2", "device_id": "2234567890123456"})),
                           "created_at": db.now()})
    summary = sync_service.restore("aicontrol-sync-20261222-120000.json", "merge")
    aliases = sorted(r["alias"] for r in db.all("SELECT alias FROM accounts"))
    assert aliases == ["一号", "二号"]
    assert "还原" in summary.get("message", "") or "还原" in str(summary)


def test_virtual_host_style_puts_bucket_in_host(monkeypatch):
    srv = fake(monkeypatch)
    configured(s3_path_style=False)
    assert sync_service.upload(now="2026-12-22 10:00:00")["ok"] is True
    method, host, path, *_ = [c for c in srv.calls if c[0] == "PUT"][-1]
    assert host == f"{BUCKET}.s3.example.test"
    assert path == "/backups/aicontrol-sync-20261222-100000.json"
    assert sync_service.public_config()["path_style"] is False
    assert [f["filename"] for f in sync_service.list_remote()] == ["aicontrol-sync-20261222-100000.json"]


def test_oss_virtual_host_style_full_round_trip(monkeypatch):
    """阿里云 OSS 形态专项核对（离线假 S3）：endpoint 不带桶、桶名作 Host 前缀、区域 oss-cn-hangzhou，
    上传 / 列表 / 取回 / 清理全程都走虚拟主机风格，签名 scope 与 SignedHeaders 都对得上。真 OSS 仍未连过。"""
    srv = fake(monkeypatch)
    oss = "https://oss-cn-hangzhou.aliyuncs.com"
    configured(s3_endpoint=oss, s3_region="oss-cn-hangzhou", s3_path_style=False)
    assert sync_service.public_config()["endpoint"] == oss
    assert sync_service.public_config()["path_style"] is False

    assert sync_service.upload(now="2026-12-22 10:00:00")["ok"] is True
    method, host, path, query, headers, body = [c for c in srv.calls if c[0] == "PUT"][-1]
    assert host == f"{BUCKET}.oss-cn-hangzhou.aliyuncs.com"          # 桶名在 Host 前缀，不在路径里
    assert path == f"/{PREFIX}aicontrol-sync-20261222-100000.json"
    auth = headers["authorization"]
    assert auth.startswith(f"AWS4-HMAC-SHA256 Credential={AK}/")
    assert f"/oss-cn-hangzhou/s3/aws4_request, SignedHeaders=" in auth
    assert "host;" in auth.split("SignedHeaders=")[1].split(",")[0] + ";"
    assert headers["x-amz-content-sha256"] == sync_service._sha256_hex(body)

    files = sync_service.list_remote()
    assert [f["filename"] for f in files] == ["aicontrol-sync-20261222-100000.json"]
    method, host, path, query, headers, _body = [c for c in srv.calls if c[0] == "GET" and c[3].get("list-type") == "2"][-1]
    assert host == f"{BUCKET}.oss-cn-hangzhou.aliyuncs.com" and path == "/"
    assert query["prefix"] == PREFIX + "aicontrol-sync-"
    assert "host;x-amz-content-sha256;x-amz-date" == headers["authorization"].split("SignedHeaders=")[1].split(",")[0]

    envelope = sync_service.download("aicontrol-sync-20261222-100000.json")
    assert envelope["format"] == sync_service.backup_service.FORMAT
    method, host, path, *_ = [c for c in srv.calls if c[0] == "GET" and c[3].get("list-type") != "2"][-1]
    assert host == f"{BUCKET}.oss-cn-hangzhou.aliyuncs.com"
    assert path == f"/{PREFIX}aicontrol-sync-20261222-100000.json"

    assert sync_service.upload(now="2026-12-22 11:00:00")["ok"] is True
    third = sync_service.upload(now="2026-12-22 12:00:00")
    assert third["ok"] is True and third["removed"] == ["aicontrol-sync-20261222-100000.json"]
    method, host, path, *_ = [c for c in srv.calls if c[0] == "DELETE"][-1]
    assert host == f"{BUCKET}.oss-cn-hangzhou.aliyuncs.com"
    assert path == f"/{PREFIX}aicontrol-sync-20261222-100000.json"


def test_check_reports_ok_and_missing_bucket(monkeypatch):
    srv = fake(monkeypatch)
    configured(sync_enabled=False, sync_passphrase="")
    out = sync_service.check(conf=sync_service.config_with({"sync_endpoint": ENDPOINT}))
    assert out["ok"] is True and "连接正常" in out["message"] and "0 份同步备份" in out["message"]
    srv.objects[PREFIX + "aicontrol-sync-20261222-100000.json"] = b"{}"
    assert "1 份同步备份" in sync_service.check()["message"]

    srv.exists = False
    out = sync_service.check()
    assert out["ok"] is False and "存储桶" in out["message"]


# ---------------------------------------------------------------- 失败分类
def test_s3_failure_classification(monkeypatch):
    srv = fake(monkeypatch)
    configured()
    srv.fail["GET"] = (403, "SignatureDoesNotMatch", "The request signature we calculated does not match")
    out = sync_service.check()
    assert out["ok"] is False and "S3 认证没通过" in out["message"] and "SignatureDoesNotMatch" in out["message"]
    with pytest.raises(sync_service.SyncError, match="认证没通过"):
        sync_service.list_remote()

    srv.fail["GET"] = (403, "AccessDenied", "Access Denied")
    with pytest.raises(sync_service.SyncError, match="拒绝访问"):
        sync_service.list_remote()

    srv.fail["GET"] = (301, "PermanentRedirect", "wrong region")
    with pytest.raises(sync_service.SyncError, match="区域"):
        sync_service.list_remote()

    srv.fail["GET"] = (404, "NoSuchBucket", "bucket missing")
    with pytest.raises(sync_service.SyncError, match="没有这个存储桶"):
        sync_service.list_remote()

    srv.fail = {"PUT": (403, "AccessDenied", "no write")}
    out = sync_service.upload(now="2026-12-22 10:00:00")
    assert out["ok"] is False and "上传失败" in out["message"] and "拒绝访问" in out["message"]
    assert out["skipped"] is False


def test_s3_listing_rejects_dtd_and_bad_xml():
    with pytest.raises(sync_service.SyncError, match="DTD"):
        sync_service._parse_s3_listing(b'<!DOCTYPE x [<!ENTITY a "b">]><ListBucketResult/>')
    with pytest.raises(sync_service.SyncError, match="XML"):
        sync_service._parse_s3_listing(b"<ListBucketResult><Contents>")


def test_s3_missing_target_reports_problem_not_raises():
    configured()
    with db.owner_scope(None, write_owner=0), db.tx() as c:
        c.execute("UPDATE settings SET value = ? WHERE owner_id = 0 AND key = 's3_endpoint'",
                  (json.dumps("https://ak:sk@bad.example"),))
    data = sync_service.public_config()
    assert data["configured"] is False and "不要写进地址" in data["problem"]
    out = sync_service.upload()
    assert out["ok"] is False and out["skipped"] is True and "不要写进地址" in out["message"]
