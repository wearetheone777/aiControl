"""P0-2 客户端配置一键接入：Claude Code settings.json / Codex config.toml 的检出、预览、备份、改写与恢复。"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import json
import tomllib

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.gateway import pool
from app.main import app
from app.services import client_config

BASE = "http://127.0.0.1:8123/gateway"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    init_db()
    reset_data()
    pool._reset()
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AICTRL_CLIENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(config, "DATA_DIR", data)
    yield
    reset_data()
    pool._reset()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def write_claude(data):
    path = client_config.home() / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return path


def write_codex(text):
    path = client_config.home() / ".codex" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")
    return path


def test_missing_clients_show_planned_fields():
    data = client_config.inspect(base_url=BASE, model="workbuddy/glm-5")
    by = {c["key"]: c for c in data["clients"]}
    assert set(by) == {"claude_code", "codex"}
    c = by["claude_code"]
    assert c["status"] == "missing" and c["exists"] is False and c["backup"]["available"] is False
    fields = {f["field"]: f for f in c["fields"]}
    assert fields["env.ANTHROPIC_BASE_URL"]["next"] == BASE and fields["env.ANTHROPIC_BASE_URL"]["changed"] is True
    assert fields["env.ANTHROPIC_MODEL"]["next"] == "workbuddy/glm-5" and fields["env.ANTHROPIC_MODEL"]["changed"] is True
    x = by["codex"]
    xf = {f["field"]: f for f in x["fields"]}
    assert xf["model_providers.aicontrol.base_url"]["next"] == BASE + "/v1"
    assert xf["model_provider"]["next"] == "aicontrol"
    assert xf["model_providers.aicontrol.wire_api"]["next"] == "responses"
    assert any("AICONTROL_API_KEY" in note for note in x["notes"])
    assert c["path"].startswith(str(client_config.home()))


def test_inspect_without_base_url_keeps_current_only():
    write_claude({"env": {"ANTHROPIC_BASE_URL": "https://api.anthropic.com", "ANTHROPIC_MODEL": "claude"}})
    c = {x["key"]: x for x in client_config.inspect()["clients"]}["claude_code"]
    assert c["current"]["base_url"] == "https://api.anthropic.com" and c["current"]["model"] == "claude"
    assert c["changed"] is False and all(f["changed"] is False for f in c["fields"])


def test_claude_apply_backup_and_restore():
    original = {"env": {"FOO": "bar", "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
                        "ANTHROPIC_AUTH_TOKEN": "sk-ant-1234567890"},
                "hooks": {"PreToolUse": ["x"]}, "permissions": {"allow": ["Bash"]}}
    path = write_claude(original)
    before = path.read_bytes()
    r = client_config.apply({"clients": ["claude_code"], "base_url": BASE,
                             "api_key": "sk-aic-new-key-12345", "model": "workbuddy/glm-5"})
    assert r["ok"] is True and r["results"][0]["changed"] is True
    assert r["results"][0]["backup"]
    data = json.loads(path.read_text("utf-8"))
    assert data["env"]["ANTHROPIC_BASE_URL"] == BASE
    assert data["env"]["ANTHROPIC_AUTH_TOKEN"] == "sk-aic-new-key-12345"
    assert data["env"]["ANTHROPIC_MODEL"] == "workbuddy/glm-5"
    assert data["env"]["FOO"] == "bar"
    assert data["hooks"] == {"PreToolUse": ["x"]} and data["permissions"] == {"allow": ["Bash"]}
    view = {c["key"]: c for c in client_config.inspect(base_url=BASE)["clients"]}["claude_code"]
    assert view["backup"]["available"] is True and view["current"]["base_url"] == BASE
    assert view["current"]["api_key"] and "sk-aic-new-key-12345" not in view["current"]["api_key"]
    # 再写一次：已是目标值，不改动、基准备份不被覆盖
    again = client_config.apply({"clients": ["claude_code"], "base_url": BASE,
                                 "api_key": "sk-aic-new-key-12345", "model": "workbuddy/glm-5"})
    assert again["ok"] is True and again["results"][0]["changed"] is False
    # 一键恢复：逐字节回到原文件
    restored = client_config.restore({"clients": ["claude_code"]})
    assert restored["ok"] is True and path.read_bytes() == before
    assert client_config.restore({"clients": ["claude_code"]})["ok"] is False


def test_codex_apply_preserves_other_tables_and_comments():
    text = ('# 我的 codex 配置\nmodel = "gpt-5"\nmodel_provider = "openai"\napproval_policy = "on-request"\n\n'
            '[features]\nfoo = true\n\n[model_providers.other]\nname = "Other"\nbase_url = "https://other.example/v1"\n')
    path = write_codex(text)
    before = path.read_bytes()
    r = client_config.apply({"clients": ["codex"], "base_url": BASE, "model": "workbuddy/glm-5"})
    assert r["ok"] is True and r["results"][0]["changed"] is True
    new_text = path.read_text("utf-8")
    assert "# 我的 codex 配置" in new_text and "[features]" in new_text and 'name = "Other"' in new_text
    assert 'approval_policy = "on-request"' in new_text
    parsed = tomllib.loads(new_text)
    assert parsed["model_provider"] == "aicontrol" and parsed["model"] == "workbuddy/glm-5"
    assert parsed["model_providers"]["aicontrol"] == {
        "name": "aiControl", "base_url": BASE + "/v1", "env_key": "AICONTROL_API_KEY", "wire_api": "responses"}
    assert parsed["features"]["foo"] is True and "other" in parsed["model_providers"]
    assert client_config.restore({"clients": ["codex"]})["ok"] is True and path.read_bytes() == before


def test_codex_updates_existing_aicontrol_table_and_keeps_following_tables():
    text = ('model = "old"\nmodel_provider = "openai"\n\n[model_providers.aicontrol]\nname = "old"\n'
            'base_url = "http://old/v1"\nenv_key = "OLD_KEY"\nwire_api = "responses"\nextra = 1\n\n'
            '[profiles.work]\nmodel = "keep-me"\n')
    path = write_codex(text)
    r = client_config.apply({"clients": ["codex"], "base_url": BASE})
    assert r["ok"] is True
    parsed = tomllib.loads(path.read_text("utf-8"))
    assert parsed["model_providers"]["aicontrol"] == {
        "name": "aiControl", "base_url": BASE + "/v1", "env_key": "AICONTROL_API_KEY", "wire_api": "responses"}
    assert parsed["model_providers"]["aicontrol"].get("extra") is None
    assert parsed["profiles"]["work"]["model"] == "keep-me"
    assert parsed["model"] == "old"                            # 没填模型名：保留原来的 model


def test_new_file_is_created_and_restore_deletes_it():
    codex = client_config.home() / ".codex" / "config.toml"
    assert not codex.exists()
    r = client_config.apply({"clients": ["codex", "claude_code"], "base_url": BASE, "model": "m"})
    assert r["ok"] is True and r["results"][0]["changed"] is True and r["results"][1]["changed"] is True
    assert codex.exists() and (client_config.home() / ".claude" / "settings.json").exists()
    assert tomllib.loads(codex.read_text("utf-8"))["model_provider"] == "aicontrol"
    restored = client_config.restore({})
    assert restored["ok"] is True and len(restored["results"]) == 2
    assert not codex.exists() and not (client_config.home() / ".claude" / "settings.json").exists()


def test_unknown_format_is_left_untouched():
    bad_json = write_claude({})
    bad_json.write_text("{not json", "utf-8")
    bad_toml = write_codex("not = [valid toml")
    before_json, before_toml = bad_json.read_bytes(), bad_toml.read_bytes()
    views = {c["key"]: c for c in client_config.inspect(base_url=BASE)["clients"]}
    assert views["claude_code"]["status"] == "unknown" and "JSON" in views["claude_code"]["reason"]
    assert views["codex"]["status"] == "unknown" and "TOML" in views["codex"]["reason"]
    r = client_config.apply({"clients": ["claude_code", "codex"], "base_url": BASE, "model": "m"})
    assert r["ok"] is False and all(not x["ok"] and not x["changed"] for x in r["results"])
    assert "未改动" in r["results"][0]["message"] and "未改动" in r["results"][1]["message"]
    assert bad_json.read_bytes() == before_json and bad_toml.read_bytes() == before_toml
    # env 不是对象同样不动
    write_claude({"env": ["not", "object"]})
    r = client_config.apply({"clients": ["claude_code"], "base_url": BASE})
    assert r["ok"] is False and "env" in r["results"][0]["message"]


def test_validation_errors():
    for body in ({"base_url": ""}, {"base_url": "ftp://x"}, {"base_url": "http://a b"},
                 {"base_url": BASE, "clients": ["nope"]}, {"base_url": BASE, "clients": []},
                 {"base_url": BASE, "api_key": "a\nb"}):
        with pytest.raises(ValueError):
            client_config.apply(body)
    with pytest.raises(ValueError):
        client_config.preview({"base_url": ""})


def test_api_key_not_echoed_by_preview_or_apply(client):
    write_claude({"env": {"ANTHROPIC_AUTH_TOKEN": "sk-old-secret-9999"}})
    key = "sk-new-secret-abcdef"
    preview = client.post("/api/gateway/clients/preview",
                          json={"base_url": BASE, "api_key": key, "model": "m"}).json()
    dumped = json.dumps({k: v for k, v in preview.items() if k != "clients"}, ensure_ascii=False)
    assert key not in dumped and "sk-old-secret-9999" not in dumped
    fields = {f["field"]: f for f in {c["key"]: c for c in preview["clients"]}["claude_code"]["fields"]}
    assert fields["env.ANTHROPIC_AUTH_TOKEN"]["next"] != key and fields["env.ANTHROPIC_AUTH_TOKEN"]["changed"] is True
    out = client.post("/api/gateway/clients/apply",
                      json={"clients": ["claude_code"], "base_url": BASE, "api_key": key, "model": "m"})
    assert out.status_code == 200 and key not in out.text
    saved = json.loads((client_config.home() / ".claude" / "settings.json").read_text("utf-8"))
    assert saved["env"]["ANTHROPIC_AUTH_TOKEN"] == key


def test_api_endpoints_detect_preview_apply_restore(client):
    r = client.get("/api/gateway/clients")
    assert r.status_code == 200
    data = r.json()
    assert data["base_url"].startswith("http://") and data["home"] == str(client_config.home())
    assert [c["key"] for c in data["clients"]] == ["claude_code", "codex"]
    preview = client.post("/api/gateway/clients/preview", json={"base_url": BASE, "model": "m"})
    assert preview.status_code == 200 and preview.json()["base_url"] == BASE
    applied = client.post("/api/gateway/clients/apply",
                          json={"clients": ["claude_code"], "base_url": BASE, "api_key": "sk-1", "model": "m"})
    assert applied.status_code == 200 and applied.json()["ok"] is True
    target = client_config.home() / ".claude" / "settings.json"
    assert target.exists()
    clients = {c["key"]: c for c in applied.json()["clients"]}
    assert clients["claude_code"]["backup"]["available"] is True
    restored = client.post("/api/gateway/clients/restore", json={"clients": ["claude_code"]})
    assert restored.status_code == 200 and restored.json()["ok"] is True and not target.exists()
    assert client.post("/api/gateway/clients/restore", json={"clients": ["claude_code"]}).json()["ok"] is False
    assert client.post("/api/gateway/clients/apply", json={"base_url": "ftp://x"}).status_code == 422
    assert client.post("/api/gateway/clients/apply",
                       json={"clients": ["unknown"], "base_url": BASE}).status_code == 422
    assert client.post("/api/gateway/clients/preview", json={"base_url": ""}).status_code == 422
    assert client.get("/api/gateway/clients?base_url=ftp://x").status_code == 422
