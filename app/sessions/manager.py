import json
import uuid
import asyncio
import anyio
import logging
from app.core.config import settings
from app.core.redis_client import redis_client
from contextlib import asynccontextmanager
from functools import wraps
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

tracer = trace.get_tracer(__name__)


def trace_session_operation(span_name: str):
    """为 SessionManager 异步业务方法增加 Span"""

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            with tracer.start_as_current_span(span_name) as span:
                try:
                    return await func(*args, **kwargs)

                except Exception as exc:
                    span.set_attribute(
                        "error.type",
                        type(exc).__name__,
                    )
                    span.set_status(
                        Status(
                            StatusCode.ERROR,
                            type(exc).__name__,
                        )
                    )
                    raise

        return wrapper

    return decorator


class LockRenewalError(Exception):
    """Redis 会话锁续期失败，业务任务必须停止"""

    pass


class SessionManager:
    def __init__(self):
        pass

    async def _renew_lock(self, lock):
        """定期续期 Redis 会话锁"""

        logger = logging.getLogger(__name__)

        while True:
            await asyncio.sleep(20)

            try:
                await lock.extend(60, replace_ttl=True)

                logger.debug("Redis 会话锁续期成功")

            except asyncio.CancelledError:
                raise

            except Exception:
                logger.exception("Redis 会话锁续期失败")
                raise

    @asynccontextmanager
    async def session_lock(self, session_id: str):
        """获取 Redis 会话锁，并在持有期间自动续期"""

        logger = logging.getLogger(__name__)

        lock = redis_client.lock(
            f"session_lock:{session_id}",
            timeout=60,
            blocking_timeout=10,
        )

        # 1. 获取 Redis 锁
        with tracer.start_as_current_span("session.lock.acquire") as span:
            try:
                acquired = await lock.acquire()

                span.set_attribute(
                    "session.lock.acquired",
                    acquired,
                )

            except Exception as exc:
                span.set_attribute(
                    "error.type",
                    type(exc).__name__,
                )
                span.set_status(
                    Status(
                        StatusCode.ERROR,
                        type(exc).__name__,
                    )
                )
                raise

        if not acquired:
            raise TimeoutError("会话正在处理中，请稍后重试")

        logger.info(
            "Redis 会话锁获取成功，session_id=%s",
            session_id,
        )

        business_task = asyncio.current_task()

        # 用唯一标记区分内部取消和外部取消
        cancel_token = object()

        # 记录续期失败原因
        renewal_error = None

        # 标记是否已经进入清理阶段
        cleanup_started = False

        # 防止重复执行清理
        cleanup_completed = False

        # 2. 创建后台续期任务
        renew_task = asyncio.create_task(
            self._renew_lock(lock),
            name=f"redis-lock-renew-{session_id}",
        )

        # 3. 监听续期任务
        def on_renew_done(task):
            """续期任务异常退出时，停止业务任务"""

            nonlocal renewal_error

            if task.cancelled():
                return

            exc = task.exception()

            if exc is None:
                return

            # 清理已经开始，不再取消业务任务
            if cleanup_started:
                return

            renewal_error = exc

            logger.error(
                "Redis 锁续期失败，准备停止业务任务，session_id=%s",
                session_id,
                exc_info=(type(exc), exc, exc.__traceback__),
            )

            if business_task is not None and not business_task.done():
                business_task.cancel(cancel_token)

        renew_task.add_done_callback(on_renew_done)

        # 4. 定义统一清理函数
        async def cleanup():
            """取消续期任务并释放 Redis 锁"""

            logger.info(
                "Redis 锁清理任务开始，session_id=%s",
                session_id,
            )

            # 停止后台续期任务
            renew_task.cancel()

            try:
                await renew_task

            except asyncio.CancelledError:
                logger.info(
                    "Redis 锁续期任务已取消，session_id=%s",
                    session_id,
                )

            except Exception as exc:
                # 已经记录过的续期异常，不重复打印 traceback
                if exc is renewal_error:
                    logger.warning(
                        "Redis 锁续期异常已处理，继续执行锁清理，session_id=%s",
                        session_id,
                    )
                else:
                    # 其他未知异常保留完整 traceback
                    logger.exception(
                        "Redis 锁续期任务发生未预期异常，继续执行锁清理，session_id=%s",
                        session_id,
                    )

            # 检查锁所有权
            is_owned = await lock.owned()

            logger.info(
                "Redis 锁所有权检查结果：%s，session_id=%s",
                is_owned,
                session_id,
            )

            if is_owned:
                with tracer.start_as_current_span("session.lock.release") as span:
                    try:
                        await lock.release()
                        span.set_attribute(
                            "session.lock.released",
                            True,
                        )
                    except Exception as exc:
                        span.set_attribute(
                            "error.type",
                            type(exc).__name__,
                        )
                        span.set_status(
                            Status(
                                StatusCode.ERROR,
                                type(exc).__name__,
                            )
                        )
                        raise

                logger.info(
                    "Redis 会话锁已释放，session_id=%s",
                    session_id,
                )
            else:
                logger.warning(
                    "Redis 锁不属于当前任务，跳过释放，session_id=%s",
                    session_id,
                )

        # 5. 执行业务逻辑
        try:
            yield

        except asyncio.CancelledError as exc:

            # 只有续期失败触发的内部取消，才转换为业务异常
            if exc.args and exc.args[0] is cancel_token and renewal_error is not None:
                logger.error(
                    "Redis 锁续期失败，业务任务已停止，session_id=%s",
                    session_id,
                )

                raise LockRenewalError(
                    "Redis 会话锁续期失败，业务任务已停止"
                ) from renewal_error

            # 客户端断开等外部取消，继续向上传播
            raise

        finally:
            # 6. 进入清理阶段
            cleanup_started = True

            # 使用取消屏蔽，保证清理过程尽可能完成
            with anyio.CancelScope(shield=True):

                if not cleanup_completed:
                    try:
                        await cleanup()

                    except asyncio.CancelledError:
                        logger.exception(
                            "Redis 锁清理被取消，session_id=%s",
                            session_id,
                        )

                    except Exception:
                        logger.exception(
                            "Redis 锁清理失败，session_id=%s",
                            session_id,
                        )

                    finally:
                        cleanup_completed = True

    @trace_session_operation("session.create_session")
    async def create_session(self) -> str:
        """创建一个新的会话"""
        session_id = str(uuid.uuid4())

        message = {
            "role": "system",
            "content": settings.system_prompt,
        }

        await redis_client.rpush(
            f"session:{session_id}",
            json.dumps(message, ensure_ascii=False),
        )
        await redis_client.expire(
            f"session:{session_id}",
            settings.session_ttl,
        )
        return session_id

    @trace_session_operation("session.get_messages")
    async def get_messages(self, session_id: str) -> list[dict]:
        """获取会话历史，不存在时自动创建"""

        data = await redis_client.lrange(
            f"session:{session_id}",
            0,
            -1,
        )

        if not data:
            raise ValueError(f"会话不存在或已过期：{session_id}")

        return [json.loads(message) for message in data]

    @trace_session_operation("session.add_message")
    async def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
    ):
        """添加一条消息"""

        message = {
            "role": role,
            "content": content,
        }

        await redis_client.rpush(
            f"session:{session_id}",
            json.dumps(message, ensure_ascii=False),
        )
        await redis_client.expire(
            f"session:{session_id}",
            settings.session_ttl,
        )

    @trace_session_operation("session.add_session_cost")
    async def add_session_cost(
        self,
        session_id: str,
        cost: float,
    ) -> None:
        """累计 Session 的 LLM 成本，并刷新 TTL。"""

        if cost <= 0:
            return

        key = f"session_cost:{session_id}"

        async with redis_client.pipeline(transaction=True) as pipe:
            pipe.incrbyfloat(key, cost)
            pipe.expire(key, settings.session_ttl)
            await pipe.execute()

    @trace_session_operation("session.remove_last_message")
    async def remove_last_message(self, session_id: str):
        """删除会话中的最后一条消息"""

        key = f"session:{session_id}"

        messages = await redis_client.lrange(key, 0, -1)

        if len(messages) > 1:
            await redis_client.rpop(key)

    @trace_session_operation("session.get_session_cost")
    async def get_session_cost(
        self,
        session_id: str,
    ) -> float:
        """获取 Session 的累计 LLM 成本。"""

        key = f"session_cost:{session_id}"

        cost = await redis_client.get(key)

        if cost is None:
            return 0.0

        return float(cost)

    @trace_session_operation("session.remove_message")
    async def remove_message(
        self,
        session_id: str,
        role: str,
        content: str,
    ):
        """删除最后一条匹配指定角色和内容的消息"""

        key = f"session:{session_id}"

        message = {
            "role": role,
            "content": content,
        }

        await redis_client.lrem(
            key,
            -1,
            json.dumps(message, ensure_ascii=False),
        )

    @trace_session_operation("session.trim_messages")
    async def trim_messages(
        self,
        session_id: str,
        max_messages: int = 20,
    ):
        """保留 system prompt 和最近的消息"""

        messages = await self.get_messages(session_id)
        system_message = messages[0]
        start = max(1, len(messages) - max_messages)
        if len(messages) > max_messages + 1:
            async with redis_client.pipeline(transaction=True) as pipe:
                pipe.ltrim(
                    f"session:{session_id}",
                    start,
                    -1,
                )
                pipe.lpush(
                    f"session:{session_id}",
                    json.dumps(system_message, ensure_ascii=False),
                )
                await pipe.execute()

    @trace_session_operation("session.delete_session")
    async def delete_session(self, session_id: str) -> bool:
        """删除一个会话及其成本记录"""

        result = await redis_client.delete(
            f"session:{session_id}",
            f"session_cost:{session_id}",
        )

        return result > 0


# 创建全局会话管理器
session_manager = SessionManager()
