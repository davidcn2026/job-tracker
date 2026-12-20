"""认证：无 token / 无效 token / 过期 token，以及滑动续期。"""

from datetime import datetime, timedelta

from tests.conftest import TEST_DB, _connect


async def test_no_token_returns_401(client):
    r = await client.get("/api/v1/jobs")
    assert r.status_code == 401
    assert r.json()["code"] == 401


async def test_invalid_token_returns_401(client, user_factory):
    user_factory("alice")
    r = await client.get(
        "/api/v1/jobs", headers={"Authorization": "Bearer definitely-not-a-real-token"}
    )
    assert r.status_code == 401


async def test_expired_token_returns_401(client, user_factory):
    """过期 token 必须被拒，而且顺手把库里的 token 清掉（立刻彻底作废）。"""
    user = user_factory("bob", expires_in=timedelta(days=-1))

    r = await client.get("/api/v1/jobs", headers=user["headers"])
    assert r.status_code == 401
    assert "过期" in r.json()["message"]

    # 库里的 token 应该已经被清空：同一个 token 再来一次仍然是 401
    r2 = await client.get("/api/v1/jobs", headers=user["headers"])
    assert r2.status_code == 401


async def test_token_sliding_renewal(client, user_factory):
    """剩余不足 7 天 → 下一次请求自动续满 30 天。"""
    user = user_factory("carol", expires_in=timedelta(days=1))
    before = datetime.now()

    r = await client.get("/api/v1/users/me", headers=user["headers"])
    assert r.status_code == 200

    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT token_expires_at FROM users WHERE id = %s", (user["id"],)
        )
        expires_at = cur.fetchone()[0]
    conn.close()

    assert expires_at > before + timedelta(days=29), (
        "剩余不足 7 天时应续满，而不是保持 1 天"
    )


async def test_token_outside_renew_window_is_not_renewed(client, user_factory):
    """剩余还很充足（> 7 天）时不应写库 —— 否则每个请求都 UPDATE。"""
    user = user_factory("dave", expires_in=timedelta(days=20))

    r = await client.get("/api/v1/users/me", headers=user["headers"])
    assert r.status_code == 200

    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT token_expires_at FROM users WHERE id = %s", (user["id"],)
        )
        expires_at = cur.fetchone()[0]
    conn.close()

    assert expires_at < datetime.now() + timedelta(days=21), "不该被续期"
