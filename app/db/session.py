from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,  # 只有 DEBUG=true 才打 SQL，否则每条查询都刷屏
    pool_size=10,  # 设置连接池活跃的连接数
    max_overflow=20,  # 允许额外的连接数
)

# 需求:查询接口的功能，查询图书 -> 依赖注入: 创建依赖项获取数据库会话 + Depends 注入路由处理函数
AsyncSessionLocal = async_sessionmaker(
    bind=engine,  # 绑定数据库引擎
    class_=AsyncSession,  # 指定会话类
    expire_on_commit=False,  # 提交后会话不过期，不会重新查询数据库
)


async def get_database() -> AsyncGenerator[AsyncSession]:
    """一次请求 = 一个事务。

    事务边界就在这里：路由和 crud 只做 flush（把 SQL 发出去、拿到自增 id），
    真正的 commit / rollback 统一由这个依赖在请求结束时做。
    这样一次请求里的多步写操作（例如"更新岗位 + 清空旧分析"）要么全成要么全败。

    只有两种例外需要显式 commit：
      1. 后台任务（auto_analyze）用的是另一个会话 —— 它看不到未提交的数据
      2. 认证层清理过期 token —— 要在抛 401 之前落库
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
