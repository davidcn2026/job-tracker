"""面试复盘：记录真实问题、级联删除、跨用户隔离。"""


def _query(sql: str, params=None):
    from tests.conftest import TEST_DB, _connect

    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        rows = cur.fetchall()
    conn.close()
    return rows


async def _create_job(client, headers):
    r = await client.post(
        "/api/v1/jobs",
        json={"company": "星辰科技", "position": "Python 后端"},
        headers=headers,
    )
    assert r.status_code == 201
    return r.json()["data"]["id"]


async def test_create_and_list_interview(client, user_factory):
    user = user_factory("alice")
    job_id = await _create_job(client, user["headers"])

    payload = {
        "interview_at": "2026-11-27T14:00:00",
        "outcome": "failed",
        "summary": "整体偏紧",
        "questions": [
            {"question": "Redis 缓存不一致怎么处理？", "performance": "bad", "gap": "延迟双删"},
            {"question": "MySQL 深分页怎么优化？", "performance": "good"},
        ],
    }
    r = await client.post(
        f"/api/v1/jobs/{job_id}/interviews", json=payload, headers=user["headers"]
    )
    assert r.status_code == 200
    data = r.json()["data"]
    assert len(data["questions"]) == 2
    assert data["questions"][0]["question"] == "Redis 缓存不一致怎么处理？"

    listing = await client.get(
        f"/api/v1/jobs/{job_id}/interviews", headers=user["headers"]
    )
    assert len(listing.json()["data"]) == 1


async def test_create_interview_advances_job_status(client, user_factory):
    """记了真实面试，岗位状态从「待投」推进到「已面试」。"""
    user = user_factory("alice")
    job_id = await _create_job(client, user["headers"])

    await client.post(
        f"/api/v1/jobs/{job_id}/interviews",
        json={"questions": [{"question": "问了一道题"}]},
        headers=user["headers"],
    )

    job = await client.get(f"/api/v1/jobs/{job_id}", headers=user["headers"])
    assert job.json()["data"]["status"] == "已面试"


async def test_delete_interview_cascades_questions(client, user_factory):
    """删面试记录，问题子表必须一起删干净（外键 ON DELETE CASCADE）。"""
    user = user_factory("alice")
    job_id = await _create_job(client, user["headers"])

    created = await client.post(
        f"/api/v1/jobs/{job_id}/interviews",
        json={"questions": [{"question": "Q1"}, {"question": "Q2"}]},
        headers=user["headers"],
    )
    record_id = created.json()["data"]["id"]
    assert _query("SELECT COUNT(*) FROM interview_questions")[0][0] == 2

    r = await client.delete(
        f"/api/v1/jobs/{job_id}/interviews/{record_id}", headers=user["headers"]
    )
    assert r.status_code == 200
    assert _query("SELECT COUNT(*) FROM interview_questions")[0][0] == 0


async def test_cross_user_interview_404(client, user_factory):
    alice = user_factory("alice")
    bob = user_factory("bob")
    job_id = await _create_job(client, alice["headers"])
    created = await client.post(
        f"/api/v1/jobs/{job_id}/interviews",
        json={"questions": [{"question": "Q1"}]},
        headers=alice["headers"],
    )
    record_id = created.json()["data"]["id"]

    # bob 看不到 alice 的面试记录（job 本身对他也是 404）
    r = await client.get(f"/api/v1/jobs/{job_id}/interviews", headers=bob["headers"])
    assert r.status_code == 404
    r = await client.delete(
        f"/api/v1/jobs/{job_id}/interviews/{record_id}", headers=bob["headers"]
    )
    assert r.status_code == 404
