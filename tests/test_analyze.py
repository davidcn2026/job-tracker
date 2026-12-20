"""AI 分析：前置校验顺序、幂等、LLM 失败、改 JD 清空旧结果。

所有 LLM 调用都用 monkeypatch 换成假函数 —— 测试绝不真调 API
（否则又慢又花钱，CI 还会因网络挂掉）。
"""


from app.schemas.llm import AnalysisResult
from app.services.llm import LLMError

JD = "岗位职责：负责后端接口开发。任职要求：熟练掌握 Python、FastAPI、MySQL。"


def _fake_analyze(score=88, verdict="推荐投递"):
    async def fake(jd: str, profile: str):
        assert jd.strip() and profile.strip(), "不该把空 JD / 空简历传给模型"
        return AnalysisResult(
            match_score=score,
            verdict=verdict,
            blocking_gaps=[],
            gaps=["缺 CI/CD 经验"],
            matched=["Python", "FastAPI", "MySQL"],
            summary="三项硬性要求都满足。",
        )

    return fake


async def _create_job(client, headers, description=JD, company="星辰科技"):
    payload = {
        "company": company,
        "position": "Python 后端开发实习生",
        "description": description,
    }
    if description is None:
        payload.pop("description")
    return await client.post("/api/v1/jobs", json=payload, headers=headers)


async def test_analyze_without_jd_422(client, user_factory):
    user = user_factory("alice", profile="我的简历")
    created = await _create_job(client, user["headers"], description=None)
    job_id = created.json()["data"]["id"]

    r = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert r.status_code == 422
    assert "JD" in r.json()["message"]


async def test_analyze_without_profile_422(client, user_factory):
    user = user_factory("bob")  # 没有简历
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    r = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert r.status_code == 422
    assert "简历" in r.json()["message"]


async def test_analyze_llm_failure_503(client, user_factory, monkeypatch):
    user = user_factory("carol", profile="我的简历")
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    async def boom(jd, profile):
        raise LLMError("模型挂了")

    monkeypatch.setattr("app.routers.job.analyze_jd", boom)

    r = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert r.status_code == 503

    # 失败后不应留下半截结果
    detail = await client.get(f"/api/v1/jobs/{job_id}", headers=user["headers"])
    assert detail.json()["data"]["match_score"] is None


async def test_analyze_success_persists_score(client, user_factory, monkeypatch):
    user = user_factory("dave", profile="我的简历：Python + FastAPI + MySQL")
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    monkeypatch.setattr("app.routers.job.analyze_jd", _fake_analyze(88))

    r = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["match_score"] == 88
    assert data["verdict"] == "推荐投递"
    assert data["analyzed_at"] is not None


async def test_analyze_is_idempotent_409(client, user_factory, monkeypatch):
    """打过分之后接口返回 409 —— 想重算只能改 JD（那会清空 analyzed_at）。"""
    user = user_factory("erin", profile="我的简历")
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    monkeypatch.setattr("app.routers.job.analyze_jd", _fake_analyze(82))

    first = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert first.status_code == 200

    second = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert second.status_code == 409
    assert "打过分" in second.json()["message"]


async def test_patch_jd_clears_old_analysis(client, user_factory, monkeypatch):
    """改了 JD，旧分数必须清空（岗位可能从 82 分掉到 45 分）。"""
    user = user_factory("frank", profile="我的简历")
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    monkeypatch.setattr("app.routers.job.analyze_jd", _fake_analyze(88))
    done = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    assert done.json()["data"]["match_score"] == 88

    patched = await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"description": JD + "\n另外要求：熟悉 Kubernetes。"},
        headers=user["headers"],
    )
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["match_score"] is None
    assert data["verdict"] is None
    assert data["analyzed_at"] is None
    assert data["analysis"] is None


async def test_patch_without_jd_change_keeps_analysis(client, user_factory, monkeypatch):
    """只改状态/备注时不能把分数清掉 —— 那会白白浪费一次分析。"""
    user = user_factory("grace", profile="我的简历")
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    monkeypatch.setattr("app.routers.job.analyze_jd", _fake_analyze(78))
    await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])

    patched = await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"status": "已投", "note": "已和内推人聊过"},
        headers=user["headers"],
    )
    data = patched.json()["data"]
    assert data["match_score"] == 78
    assert data["analyzed_at"] is not None


async def test_create_with_jd_schedules_auto_analysis(client, user_factory, monkeypatch):
    """录入带 JD 的岗位 → 自动排一次后台分析；没 JD 则不排。"""
    from app.services import auto_analyze

    calls = []
    monkeypatch.setattr(
        auto_analyze, "schedule", lambda job_id, user_id: calls.append(job_id)
    )

    user = user_factory("heidi", profile="我的简历")
    with_jd = await _create_job(client, user["headers"])
    assert calls == [with_jd.json()["data"]["id"]]

    calls.clear()
    without_jd = await _create_job(
        client, user["headers"], description=None, company="另一家公司"
    )
    assert calls == []
    assert without_jd.status_code == 201


async def test_llm_without_api_key_returns_503(client, user_factory, monkeypatch):
    """没配 DEEPSEEK_API_KEY 时：应用必须能正常启动，AI 接口返回 503。

    之前 AsyncOpenAI 在模块导入时构造，key 为空会直接抛 OpenAIError，
    整个 app 连首页都起不来 —— CI 里 DEEPSEEK_API_KEY 为空，就是这么炸的。
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "deepseek_api_key", "")

    user = user_factory("ivan", profile="我的简历")
    created = await _create_job(client, user["headers"])
    job_id = created.json()["data"]["id"]

    r = await client.post(f"/api/v1/jobs/{job_id}/analyze", headers=user["headers"])
    # router 只回通用文案，不把内部配置名暴露给用户
    assert r.status_code == 503

    # 其它接口不受影响
    assert (await client.get("/api/v1/jobs", headers=user["headers"])).status_code == 200
