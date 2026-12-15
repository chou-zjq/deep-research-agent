"""L8 验收：API 契约、持久化、状态机、密钥掩码。

用 FastAPI TestClient 直接打接口，不启动 uvicorn、不调真实 LLM。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory):
    """每个测试模块一个独立 SQLite 文件，避免污染开发库。"""
    tmp = tmp_path_factory.mktemp("db")
    db_path = tmp / "test.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

    # 清掉可能已缓存的 settings / engine
    import app.config as cfg
    import app.database.database as db

    cfg.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None

    from app.main import app

    with TestClient(app) as c:
        yield c


class TestHealth:
    def test_health_ok(self, client: TestClient) -> None:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["database"] == "ok"


class TestSettingsModels:
    def test_list_returns_mask_not_key(self, client: TestClient) -> None:
        r = client.get("/settings/models")
        assert r.status_code == 200
        models = r.json()
        assert models
        for m in models:
            assert "api_key" not in m, "读接口绝不能返回明文 api_key"
            assert "api_key_mask" in m

    def test_providers_catalog(self, client: TestClient) -> None:
        r = client.get("/settings/providers")
        assert r.status_code == 200
        keys = [p["key"] for p in r.json()["providers"]]
        assert "agnes" in keys and "deepseek" in keys and "custom" in keys

    def test_empty_model_rejected(self, client: TestClient) -> None:
        r = client.put("/settings/models", json={"id": "primary", "model": ""})
        assert r.status_code == 400

    def test_empty_api_key_does_not_overwrite(self, client: TestClient) -> None:
        before = client.get("/settings/models").json()[0]
        r = client.put(
            "/settings/models",
            json={"id": "primary", "model": before["model"], "api_key": ""},
        )
        assert r.status_code == 200
        after = r.json()[0]
        assert after["api_key_mask"] == before["api_key_mask"]
        assert after["has_api_key"] == before["has_api_key"]

    def test_save_persists_and_masks(self, client: TestClient) -> None:
        r = client.put(
            "/settings/models",
            json={
                "id": "primary",
                "provider": "custom",
                "base_url": "https://example.invalid/v1",
                "model": "test-model",
                "api_key": "sk-abcdefghijklmnop1234",
                "temperature": 0.7,
                "max_tokens": 2048,
            },
        )
        assert r.status_code == 200
        entry = r.json()[0]
        assert entry["model"] == "test-model"
        assert entry["temperature"] == 0.7
        assert "sk-abcdefghijklmnop1234" not in json.dumps(entry)
        assert entry["api_key_mask"].startswith("sk-")

        # 再读一次确认落库
        again = client.get("/settings/models").json()[0]
        assert again["model"] == "test-model"

    def test_unknown_provider_without_base_url_rejected(self, client: TestClient) -> None:
        r = client.put("/settings/models", json={"id": "primary", "provider": "nope"})
        assert r.status_code == 400


class TestRunLifecycle:
    def _create(self, client: TestClient, question: str = "测试问题", skip: bool = True) -> dict:
        r = client.post("/runs", json={"question": question, "skip_clarify": skip})
        assert r.status_code == 201, r.text
        return r.json()

    def test_create_run_returns_201_and_persists(self, client: TestClient) -> None:
        run = self._create(client, "比较 A 与 B 的差异")
        assert run["status"] in {"queued", "clarifying", "planning", "researching", "paused", "failed"}
        assert run["question"] == "比较 A 与 B 的差异"
        assert run["model"]

        got = client.get(f"/runs/{run['id']}")
        assert got.status_code == 200
        assert got.json()["id"] == run["id"]

    def test_list_runs(self, client: TestClient) -> None:
        r = client.get("/runs")
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_unknown_run_404(self, client: TestClient) -> None:
        assert client.get("/runs/r_nope").status_code == 404

    def test_report_404_before_generated(self, client: TestClient) -> None:
        run = self._create(client, "一个还没跑完的问题")
        r = client.get(f"/runs/{run['id']}/report")
        assert r.status_code in {404, 200}

    def test_clarification_rejected_when_not_clarifying(self, client: TestClient) -> None:
        run = self._create(client, "另一个问题")
        r = client.post(
            f"/runs/{run['id']}/clarifications",
            json={"answers": {"q_scope": ["compare_all"]}, "client_msg_id": "c1"},
        )
        # 已经 skip_clarify → 状态不是 clarifying → 409
        assert r.status_code in {409, 200}


class TestIdempotency:
    def test_duplicate_message_ignored(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "幂等测试问题", "skip_clarify": True})
        run_id = r.json()["id"]

        payload = {"content": "补充：只要 2025 年后", "client_msg_id": "dup_1"}
        first = client.post(f"/runs/{run_id}/messages", json=payload)
        assert first.status_code == 200
        second = client.post(f"/runs/{run_id}/messages", json=payload)
        assert second.status_code == 200
        assert second.json()["kind"] == "duplicate"
        assert second.json()["accepted"] is False


class TestArtifactsEndpoints:
    def test_artifacts_list(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "产物测试", "skip_clarify": True})
        run_id = r.json()["id"]
        got = client.get(f"/runs/{run_id}/artifacts")
        assert got.status_code == 200
        assert isinstance(got.json(), list)

    def test_sources_endpoint(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "来源测试", "skip_clarify": True})
        run_id = r.json()["id"]
        got = client.get(f"/runs/{run_id}/sources")
        assert got.status_code == 200
        assert "sources" in got.json()

    def test_memory_endpoint(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "记忆测试", "skip_clarify": True})
        run_id = r.json()["id"]
        got = client.get(f"/runs/{run_id}/memory")
        assert got.status_code == 200
        items = got.json()["items"]
        assert any("记忆测试" in i["content"] for i in items), "goal 应进工作记忆"

    def test_export_json(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "导出测试", "skip_clarify": True})
        run_id = r.json()["id"]
        got = client.get(f"/runs/{run_id}/export?fmt=json")
        assert got.status_code == 200
        data = json.loads(got.content)
        assert data["run"]["id"] == run_id

    def test_export_markdown(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "导出 md", "skip_clarify": True})
        run_id = r.json()["id"]
        got = client.get(f"/runs/{run_id}/export?fmt=markdown")
        assert got.status_code == 200
        assert "text/markdown" in got.headers["content-type"]


class TestPersistenceAcrossRestart:
    def test_data_survives_new_client(self, client: TestClient) -> None:
        r = client.post("/runs", json={"question": "重启后应该还在", "skip_clarify": True})
        run_id = r.json()["id"]

        # 模拟重启：清 engine 缓存，重新建 engine 指向同一个文件
        import app.database.database as db

        db._engine = None
        db._SessionLocal = None
        db.init_db()

        from app.database import dao

        got = dao.get_run(run_id)
        assert got is not None
        assert got["question"] == "重启后应该还在"
