"""岗位 CRUD：创建、重复、分页、筛选、越权隔离。"""


async def _create(client, headers, company="星辰科技", **overrides):
    payload = {"company": company, "position": "Python 后端开发实习生"}
    payload.update(overrides)
    return await client.post("/api/v1/jobs", json=payload, headers=headers)


async def test_create_job_returns_201(client, user_factory):
    user = user_factory("alice")
    r = await _create(client, user["headers"])
    assert r.status_code == 201
    data = r.json()["data"]
    assert data["company"] == "星辰科技"
    assert data["status"] == "待投"


async def test_create_job_validation_422(client, user_factory):
    user = user_factory("alice")
    r = await client.post("/api/v1/jobs", json={}, headers=user["headers"])
    assert r.status_code == 422
    assert r.json()["code"] == 422


async def test_duplicate_same_channel_409(client, user_factory):
    user = user_factory("alice")
    first = await _create(client, user["headers"], source="Boss直聘")
    assert first.status_code == 201

    again = await _create(client, user["headers"], source="Boss直聘")
    assert again.status_code == 409
    assert "同一渠道" in again.json()["message"]


async def test_same_position_different_channel_is_allowed(client, user_factory):
    """同公司同岗位、不同渠道 = 两条真实记录（唯一键含 source）。"""
    user = user_factory("alice")
    a = await _create(client, user["headers"], source="Boss直聘")
    b = await _create(client, user["headers"], source="本校")
    assert a.status_code == 201
    assert b.status_code == 201


async def test_pagination_and_has_more(client, user_factory):
    user = user_factory("alice")
    for i in range(5):
        r = await _create(client, user["headers"], company=f"公司{i}")
        assert r.status_code == 201

    first = await client.get(
        "/api/v1/jobs?page=1&page_size=2", headers=user["headers"]
    )
    body = first.json()["data"]
    assert body["total"] == 5
    assert len(body["list"]) == 2
    assert body["has_more"] is True

    last = await client.get(
        "/api/v1/jobs?page=3&page_size=2", headers=user["headers"]
    )
    body = last.json()["data"]
    assert len(body["list"]) == 1
    assert body["has_more"] is False


async def test_page_size_upper_bound_422(client, user_factory):
    user = user_factory("alice")
    r = await client.get("/api/v1/jobs?page_size=500", headers=user["headers"])
    assert r.status_code == 422


async def test_filters_combine(client, user_factory):
    user = user_factory("alice")
    await _create(
        client, user["headers"], company="极光软件", position="后端开发",
        status="已投", source="Boss直聘",
    )
    await _create(
        client, user["headers"], company="星辰科技", position="Python 后端",
        status="待投", source="本校",
    )
    await _create(
        client, user["headers"], company="明河信息", position="服务端工程师",
        status="待投", source="Boss直聘",
    )

    # status + source 组合
    r = await client.get(
        "/api/v1/jobs?status=待投&source=Boss直聘", headers=user["headers"]
    )
    data = r.json()["data"]
    assert data["total"] == 1
    assert data["list"][0]["company"] == "明河信息"

    # q 模糊匹配公司名
    r = await client.get("/api/v1/jobs?q=极光", headers=user["headers"])
    assert r.json()["data"]["total"] == 1

    # q + source 组合
    r = await client.get(
        "/api/v1/jobs?q=Python&source=本校", headers=user["headers"]
    )
    assert r.json()["data"]["total"] == 1
    assert r.json()["data"]["list"][0]["company"] == "星辰科技"


async def test_cross_user_get_404(client, user_factory):
    alice = user_factory("alice")
    bob = user_factory("bob")
    created = await _create(client, alice["headers"])
    job_id = created.json()["data"]["id"]

    r = await client.get(f"/api/v1/jobs/{job_id}", headers=bob["headers"])
    assert r.status_code == 404


async def test_cross_user_patch_404(client, user_factory):
    alice = user_factory("alice")
    bob = user_factory("bob")
    created = await _create(client, alice["headers"])
    job_id = created.json()["data"]["id"]

    r = await client.patch(
        f"/api/v1/jobs/{job_id}", json={"status": "已投"}, headers=bob["headers"]
    )
    assert r.status_code == 404

    # 确认 alice 的数据没被改
    check = await client.get(f"/api/v1/jobs/{job_id}", headers=alice["headers"])
    assert check.json()["data"]["status"] == "待投"


async def test_cross_user_delete_404(client, user_factory):
    alice = user_factory("alice")
    bob = user_factory("bob")
    created = await _create(client, alice["headers"])
    job_id = created.json()["data"]["id"]

    r = await client.delete(f"/api/v1/jobs/{job_id}", headers=bob["headers"])
    assert r.status_code == 404

    check = await client.get(f"/api/v1/jobs/{job_id}", headers=alice["headers"])
    assert check.status_code == 200

async def test_transaction_is_atomic_on_failure(client, user_factory, monkeypatch):
    """一个请求 = 一个事务：中途抛异常，前面的写操作要一起回滚。

    构造方法：PATCH 改 JD 时，更新岗位已经 flush 过（SQL 发出去了），
    紧接着 clear_analysis 抛异常 → 依赖层应该 rollback，
    数据库里的 description 必须还是旧值，不能出现"半截更新"。

    这也是「事务边界在依赖层」这个设计要证明的事。
    """
    user = user_factory("alice")
    created = await _create(client, user["headers"], description="旧的 JD 原文")
    job_id = created.json()["data"]["id"]

    async def boom(db, job):
        raise RuntimeError("模拟中间步骤失败")

    monkeypatch.setattr("app.routers.job.crud_job.clear_analysis", boom)

    r = await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"description": "新的 JD 原文"},
        headers=user["headers"],
    )
    assert r.status_code == 500

    check = await client.get(f"/api/v1/jobs/{job_id}", headers=user["headers"])
    assert check.json()["data"]["description"] == "旧的 JD 原文", (
        "更新已经 flush 过，但事务没提交 —— 应该是回滚了"
    )
