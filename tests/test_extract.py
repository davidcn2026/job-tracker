"""截图识别：格式校验、大小校验、以及 LLM 失败时的 503。

注意这些校验都发生在调模型之前 —— 便宜的检查必须排在花钱的调用前面。
"""

from app.schemas.llm import JobDraft
from app.services.llm import LLMError


def _png_bytes(size: int = 32) -> bytes:
    # 只需要前 8 字节像 PNG 就够（接口不解析图片内容，只校验 mime 和大小）
    return b"\x89PNG\r\n\x1a\n" + b"0" * max(0, size - 8)


async def test_extract_rejects_non_image_422(client, user_factory):
    user = user_factory("alice")
    r = await client.post(
        "/api/v1/jobs/extract",
        files={"image": ("note.txt", b"hello world", "text/plain")},
        headers=user["headers"],
    )
    assert r.status_code == 422
    assert "格式" in r.json()["message"]


async def test_extract_rejects_empty_file_422(client, user_factory):
    user = user_factory("alice")
    r = await client.post(
        "/api/v1/jobs/extract",
        files={"image": ("empty.png", b"", "image/png")},
        headers=user["headers"],
    )
    assert r.status_code == 422
    assert "为空" in r.json()["message"]


async def test_extract_rejects_oversized_422(client, user_factory):
    user = user_factory("alice")
    too_big = _png_bytes(10 * 1024 * 1024 + 1)
    r = await client.post(
        "/api/v1/jobs/extract",
        files={"image": ("big.png", too_big, "image/png")},
        headers=user["headers"],
    )
    assert r.status_code == 422
    assert "太大" in r.json()["message"]


async def test_extract_success_returns_draft(client, user_factory, monkeypatch):
    """正常路径：返回草稿（不写库），且字段可以被前端预填。"""
    user = user_factory("alice")

    async def fake_extract(content: bytes, mime: str) -> JobDraft:
        assert content
        return JobDraft(
            company="沐瞳科技",
            position="Agent 开发工程师（平台）",
            source="Boss直聘",
            confidence=0.9,
        )

    monkeypatch.setattr("app.routers.job.extract_job_from_image", fake_extract)

    r = await client.post(
        "/api/v1/jobs/extract",
        files={"image": ("shot.png", _png_bytes(), "image/png")},
        headers=user["headers"],
    )
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["company"] == "沐瞳科技"
    assert data["confidence"] == 0.9

    # 只返回草稿，不写库
    listing = await client.get("/api/v1/jobs", headers=user["headers"])
    assert listing.json()["data"]["total"] == 0


async def test_extract_llm_failure_503(client, user_factory, monkeypatch):
    user = user_factory("alice")

    async def boom(content: bytes, mime: str) -> JobDraft:
        raise LLMError("模型挂了")

    monkeypatch.setattr("app.routers.job.extract_job_from_image", boom)

    r = await client.post(
        "/api/v1/jobs/extract",
        files={"image": ("shot.png", _png_bytes(), "image/png")},
        headers=user["headers"],
    )
    assert r.status_code == 503
