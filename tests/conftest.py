"""pytest 公共夹具：真实 MySQL + 真实迁移 + 真实 HTTP 路由。

为什么用真实 MySQL 而不是 SQLite：
    迁移文件是 MySQL 方言（JSON 列、ON UPDATE CURRENT_TIMESTAMP、ALTER ... MODIFY），
    SQLite 上跑不了，测出来等于没测。

数据库怎么来：
    读 `.env` 里的 DB_*（本地指向宿主机 MySQL；CI 用 service container），
    新建一个 `<库名>_test` 库，**按文件名顺序跑一遍 migrations/*.sql**。
    这样迁移文件本身也被测试覆盖了 —— CI 里能发现"迁移写错"。

LLM 一律不真调：测试里用 monkeypatch 把 analyze_jd 等换成假函数。
"""

from __future__ import annotations

import pathlib
from datetime import datetime, timedelta

import pymysql
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.security import generate_token, hash_password, token_hash
from app.db.session import get_database
from app.main import app
from app.services import auto_analyze

ROOT = pathlib.Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "migrations"
TEST_DB = f"{settings.db_name}_test"

# 清表顺序：子表在前（目前只有 interview_questions 有外键）
TABLES = [
    "interview_questions",
    "interview_records",
    "interview_answers",
    "assistant_messages",
    "jobs",
    "users",
]


def _connect(database: str | None = None) -> pymysql.connections.Connection:
    return pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        database=database,
        charset="utf8mb4",
        autocommit=True,
    )


def _split_sql(sql: str) -> list[str]:
    """把迁移文件切成单条语句。

    先去掉 `--` 注释行，再按分号切。本项目迁移里没有存储过程/带分号的字符串，
    所以这样切是安全的（真需要时可以换 mysql 客户端执行）。
    """
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    return [stmt.strip() for stmt in "\n".join(lines).split(";") if stmt.strip()]


@pytest.fixture(scope="session", autouse=True)
def prepare_database():
    """建一个干净的测试库，并把所有迁移按顺序执行一遍。"""
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS `{TEST_DB}`")
        cur.execute(f"CREATE DATABASE `{TEST_DB}` CHARACTER SET utf8mb4")
    conn.close()

    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        for path in sorted(MIGRATIONS.glob("*.sql")):
            for stmt in _split_sql(path.read_text(encoding="utf-8-sig")):
                cur.execute(stmt)
    conn.close()

    yield

    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS `{TEST_DB}`")
    conn.close()


@pytest.fixture(autouse=True)
def no_background_analysis(monkeypatch):
    """后台自动分析会另开会话连库、还真调 LLM —— 测试里一律禁用。

    注意替换的是模块属性：routers/job.py 里是
        from app.services import auto_analyze
        auto_analyze.schedule(...)
    所以 patch app.services.auto_analyze.schedule 能生效。
    """
    monkeypatch.setattr(auto_analyze, "schedule", lambda *args, **kwargs: None)


@pytest_asyncio.fixture
async def client():
    """测试客户端：每个用例前清空所有表，依赖注入指向测试库。"""
    conn = _connect(TEST_DB)
    with conn.cursor() as cur:
        cur.execute("SET FOREIGN_KEY_CHECKS=0")
        for table in TABLES:
            cur.execute(f"TRUNCATE TABLE `{table}`")
        cur.execute("SET FOREIGN_KEY_CHECKS=1")
    conn.close()

    engine = create_async_engine(settings.database_url.set(database=TEST_DB))
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    async def override_get_database():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_database] = override_get_database
    # raise_app_exceptions=False：未处理异常按真实 HTTP 客户端看到的样子
    # 返回 500 响应，而不是在测试里直接抛异常（否则没法断言状态码）
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as ac:
        yield ac
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
def user_factory(client):
    """造用户并返回可用凭证。依赖 client 以确保清表先完成。"""

    def _create(
        name: str = "alice",
        *,
        profile: str | None = None,
        expires_in: timedelta | None = timedelta(days=30),
        password: str = "pw123456",
    ) -> dict:
        token = generate_token()
        expires_at = (
            datetime.now() + expires_in if expires_in is not None else None
        )
        conn = _connect(TEST_DB)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (name, password_hash, token, token_expires_at, "
                "profile_text, profile_updated_at) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    name,
                    hash_password(password),
                    token_hash(token),
                    expires_at,
                    profile,
                    datetime.now() if profile else None,
                ),
            )
            user_id = cur.lastrowid
        conn.close()
        return {
            "id": user_id,
            "name": name,
            "token": token,
            "headers": {"Authorization": f"Bearer {token}"},
        }

    return _create


@pytest.fixture
def job_factory():
    """通过真实 API 建岗位的小助手（避免测试里手写 SQL 绕过校验）。"""

    def _payload(company: str = "星辰科技", **overrides) -> dict:
        data = {"company": company, "position": "Python 后端开发实习生"}
        data.update(overrides)
        return data

    return _payload
