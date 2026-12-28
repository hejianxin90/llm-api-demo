import time
import json
import logging
import uuid
import asyncio
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from app.core.logging_config import setup_logging
from fastapi import FastAPI, HTTPException, Request, Response
from app.core.request_context import request_id_var
from app.core.config import settings
from app.services.llm_service import llm_service
from app.models.chat import ChatRequest, ChatResponse
from app.sessions.manager import session_manager
from fastapi.responses import JSONResponse, StreamingResponse
from contextlib import asynccontextmanager
from app.core.redis_client import redis_client
from app.sessions.manager import LockRenewalError
from starlette.types import ASGIApp, Scope, Receive, Send, Message
from app.core.metrics import (
    HTTP_REQUESTS_TOTAL,
    HTTP_REQUEST_DURATION,
    HTTP_REQUESTS_IN_PROGRESS,
    get_metrics,
)
from app.services.concurrency import ConcurrencyLimitTimeout
from app.services.global_concurrency import (
    GlobalConcurrencyWaitTimeout,
    GlobalConcurrencyBackendUnavailable,
    GlobalConcurrencyLeaseLost,
)
from app.middleware.rate_limit import (
    enforce_rate_limit,
    RateLimitExceeded,
    RateLimitBackendUnavailable,
    RateLimitConfigurationError,
)
from app.core.tracing import (
    setup_tracing,
    instrument_fastapi,
    shutdown_tracing,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        # 应用启动时检查 Redis
        await redis_client.ping()

        yield

    finally:
        # 关闭 Tracing，尽可能导出剩余 Span
        shutdown_tracing()

        # 释放 Redis 连接
        await redis_client.aclose()


setup_logging()

# 初始化 OpenTelemetry Tracing
setup_tracing()
tracer = trace.get_tracer(__name__)

app = FastAPI(
    title="LLM API Learning",
    description="支持多轮对话的 DeepSeek AI 服务",
    version="2.1.0",
    lifespan=lifespan,
)


async def apply_chat_rate_limit(
    http_request: Request,
    endpoint: str,
) -> None:
    """检查聊天接口的 IP 限流额度。"""

    client_ip = http_request.client.host if http_request.client is not None else None

    try:
        await enforce_rate_limit(client_ip, endpoint)

    except RateLimitExceeded as exc:
        logger.warning(
            "请求触发 IP 限流，endpoint=%s，client_ip=%s，retry_after=%s",
            endpoint,
            client_ip,
            exc.retry_after,
        )

        raise HTTPException(
            status_code=429,
            detail="请求过于频繁，请稍后重试",
            headers={"Retry-After": str(exc.retry_after)},
        )

    except (
        RateLimitBackendUnavailable,
        RateLimitConfigurationError,
    ):
        logger.exception(
            "聊天接口限流服务不可用，endpoint=%s",
            endpoint,
        )

        raise HTTPException(
            status_code=503,
            detail="限流服务暂时不可用，请稍后重试",
        )


class RequestIDMiddleware:
    """纯 ASGI Request ID 中间件，支持流式响应。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": headers}

            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_var.reset(token)


app.add_middleware(RequestIDMiddleware)


class PrometheusMiddleware:
    """纯 ASGI Prometheus 监控中间件，支持 SSE 流式响应。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 不统计监控端点自身
        if scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "UNKNOWN")
        route = "unmatched"
        status_code = "500"
        in_progress_endpoint = None

        start_time = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal route, status_code, in_progress_endpoint

            if message["type"] == "http.response.start":
                status_code = str(message["status"])

                # 获取 FastAPI 匹配后的路由模板
                matched_route = scope.get("route")

                if matched_route is not None:
                    route = getattr(
                        matched_route,
                        "path",
                        "unmatched",
                    )

                # 只增加一次，使用最终路由标签
                if in_progress_endpoint is None:
                    in_progress_endpoint = route

                    HTTP_REQUESTS_IN_PROGRESS.labels(
                        method=method,
                        endpoint=in_progress_endpoint,
                    ).inc()

            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)

        finally:
            duration = time.perf_counter() - start_time

            # 如果请求在响应开始前就异常退出，
            # 仍然记录请求，但不对 Gauge 做减法。
            if in_progress_endpoint is not None:
                HTTP_REQUESTS_IN_PROGRESS.labels(
                    method=method,
                    endpoint=in_progress_endpoint,
                ).dec()

            HTTP_REQUESTS_TOTAL.labels(
                method=method,
                endpoint=route,
                status_code=status_code,
            ).inc()

            HTTP_REQUEST_DURATION.labels(
                method=method,
                endpoint=route,
            ).observe(duration)

app.add_middleware(PrometheusMiddleware)

# 放在自定义 Middleware 注册之后
instrument_fastapi(app)

logger = logging.getLogger(__name__)
logger.info("LLM API 服务初始化完成")


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    request_id = request.state.request_id
    logger.exception(
        "未处理的服务器异常，request_id=%s，path=%s，method=%s",
        request_id,
        request.url.path,
        request.method,
    )
    return JSONResponse(
        status_code=500,
        content={
            "code": 500,
            "message": "服务器内部错误",
            "request_id": request_id,
        },
    )


import os

# 仅在显式启用测试接口时注册。
if os.getenv("ENABLE_TEST_ENDPOINTS", "false").lower() == "true":

    @app.get(
        "/__test__/http-500",
        include_in_schema=False,
        tags=["internal-test"],
    )
    async def test_http_500():
        """
        临时监控测试接口：
        返回 HTTP 500，用于验证 Prometheus HTTP 错误率采集和 Grafana 告警。
        """
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "message": "Intentional HTTP 500 for monitoring test",
            },
        )

@app.get("/")
def home():
    return {"message": "Welcome to my LLM API Service!", "status": "running"}


@app.get("/metrics", include_in_schema=False)
def metrics():
    data, content_type = get_metrics()

    return Response(
        content=data,
        media_type=content_type,
    )


@app.get("/health")
def health_check():
    logger.debug("收到健康检查请求")

    return {"status": "healthy", "service": "llm-api-learning"}


@app.get("/version")
def get_version():
    return {
        "service": "llm-api-learning",
        "version": app.version,
    }


@app.delete("/sessions/{session_id}")
async def clear_session(session_id: str):

    deleted = await session_manager.delete_session(session_id)

    if not deleted:
        logger.warning(
            "尝试删除不存在的会话，session_id=%s",
            session_id,
        )
        raise HTTPException(
            status_code=404,
            detail="会话不存在",
        )
    logger.info(
        "会话删除成功，session_id=%s",
        session_id,
    )
    return {
        "message": "会话已删除",
        "session_id": session_id,
    }


@app.get("/sessions/{session_id}/cost")
async def get_session_cost(session_id: str):
    """查询指定 Session 的累计 LLM 成本"""

    # 先检查 Session 是否存在
    try:
        await session_manager.get_messages(session_id)
    except ValueError:
        logger.warning(
            "尝试查询不存在的会话成本，session_id=%s",
            session_id,
        )
        raise HTTPException(
            status_code=404,
            detail="会话不存在",
        )

    # 查询累计成本
    cost = await session_manager.get_session_cost(session_id)

    logger.info(
        "查询会话成本成功，session_id=%s，cost=%s CNY",
        session_id,
        cost,
    )

    return {
        "session_id": session_id,
        "cost": cost,
        "currency": "CNY",
    }


@app.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    http_request: Request,
):
    await apply_chat_rate_limit(http_request, "chat")
    start_time = time.perf_counter()
    session_id = request.session_id

    if not session_id:
        session_id = await session_manager.create_session()

    logger.info(
        "收到聊天请求，session_id=%s，message_length=%s",
        session_id,
        len(request.message),
    )

    try:
        async with session_manager.session_lock(session_id):

            # 1. 检查会话是否存在
            try:
                await session_manager.get_messages(session_id)
            except ValueError:
                raise HTTPException(
                    status_code=404,
                    detail="会话不存在或已过期，请创建新会话",
                )

            # 2. 保存用户消息
            await session_manager.add_message(
                session_id,
                "user",
                request.message,
            )

            # 3. 读取完整历史
            messages = await session_manager.get_messages(session_id)

            # 4. 调用模型
            llm_start_time = time.perf_counter()

            preprocess_duration = llm_start_time - start_time

            logger.info(
                "API 前处理完成，session_id=%s，preprocess_duration=%.3fs",
                session_id,
                preprocess_duration,
            )

            try:
                answer, request_cost = await llm_service.chat_async_with_cost(messages)

            except (
                ConcurrencyLimitTimeout,
                GlobalConcurrencyWaitTimeout,
                GlobalConcurrencyBackendUnavailable,
                GlobalConcurrencyLeaseLost,
            ):
                # 全局并发控制失败：回滚本次用户消息
                try:
                    await session_manager.remove_message(
                        session_id,
                        "user",
                        request.message,
                    )
                except Exception:
                    logger.exception(
                        "全局并发控制失败后回滚用户消息失败，session_id=%s",
                        session_id,
                    )

                logger.warning(
                    "LLM 全局并发控制失败，session_id=%s",
                    session_id,
                    exc_info=True,
                )

                raise HTTPException(
                    status_code=503,
                    detail="模型服务当前繁忙，请稍后重试",
                )

            except Exception:
                # 仅模型调用失败时，回滚本次 user 消息
                try:
                    await session_manager.remove_message(
                        session_id,
                        "user",
                        request.message,
                    )
                except Exception:
                    logger.exception(
                        "回滚用户消息失败，session_id=%s",
                        session_id,
                    )

                logger.exception(
                    "DeepSeek API 调用异常，session_id=%s",
                    session_id,
                )

                llm_duration = time.perf_counter() - llm_start_time

                logger.error(
                    "模型调用失败，session_id=%s，llm_duration=%.3fs",
                    session_id,
                    llm_duration,
                )

                duration = time.perf_counter() - start_time

                logger.error(
                    "聊天请求失败，session_id=%s，duration=%.3fs",
                    session_id,
                    duration,
                )

                raise HTTPException(
                    status_code=502,
                    detail="DeepSeek API 调用失败，请检查 API 服务、密钥和网络连接。",
                )

            # 5. 模型调用成功
            llm_duration = time.perf_counter() - llm_start_time

            logger.info(
                "模型调用成功，session_id=%s，llm_duration=%.3fs",
                session_id,
                llm_duration,
            )

            # 6. 保存 assistant 消息
            await session_manager.add_message(
                session_id,
                "assistant",
                answer,
            )

            try:
                await session_manager.add_session_cost(
                    session_id,
                    request_cost,
                )
            except Exception:
                logger.exception(
                    "记录 Session 成本失败，session_id=%s，request_cost=%s",
                    session_id,
                    request_cost,
                )

            # 7. 裁剪历史消息
            await session_manager.trim_messages(session_id)

            # 8. 返回响应
            duration = time.perf_counter() - start_time

            logger.info(
                "聊天请求处理完成，session_id=%s，duration=%.3fs",
                session_id,
                duration,
            )

            return ChatResponse(
                session_id=session_id,
                answer=answer,
                model=settings.deepseek_model,
            )

    except TimeoutError:
        logger.warning(
            "获取会话锁超时，session_id=%s",
            session_id,
        )

        raise HTTPException(
            status_code=409,
            detail="会话正在处理中，请稍后重试",
        )

    except LockRenewalError:
        logger.exception(
            "Redis 会话锁续期失败，session_id=%s",
            session_id,
        )

        raise HTTPException(
            status_code=503,
            detail="会话锁续期失败，请重试",
        )


@app.post("/chat/stream")
async def chat_stream(
    request: ChatRequest,
    http_request: Request,
):

    await apply_chat_rate_limit(http_request, "chat_stream")

    # 获取或创建会话 ID
    session_id = request.session_id

    if not session_id:
        session_id = await session_manager.create_session()

    logger.info("收到流式聊天请求，session_id=%s", session_id)

    # 先检查会话是否存在，确保过期会话在 SSE 开始前返回 404
    try:
        await session_manager.get_messages(session_id)
    except ValueError:
        raise HTTPException(
            status_code=404,
            detail="会话不存在或已过期，请创建新会话",
        )


    async def generate():
        # Span 覆盖异步生成器的完整执行生命周期
        with tracer.start_as_current_span(
            "chat.stream.generate"
        ) as span:

            span.set_attribute("chat.stream.enabled", True)

            try:
                logger.info(
                    "流式生成器启动，session_id=%s",
                    session_id,
                )

                full_answer = ""
                request_cost = 0.0

                def capture_cost(cost: float):
                    nonlocal request_cost
                    request_cost += cost

                try:
                    # 锁的生命周期覆盖整个 SSE 流式处理过程
                    async with session_manager.session_lock(session_id):

                        logger.info(
                            "流式生成器已获取会话锁，session_id=%s",
                            session_id,
                        )

                        # 获取锁后重新读取，确保拿到最新会话历史
                        messages = await session_manager.get_messages(
                            session_id
                        )

                        # 保存用户消息
                        await session_manager.add_message(
                            session_id,
                            "user",
                            request.message,
                        )

                        # 重新读取包含当前用户消息的完整历史
                        messages = await session_manager.get_messages(
                            session_id
                        )

                        try:
                            # 开启 DeepSeek 流式输出
                            async for content in llm_service.chat_stream(
                                messages,
                                on_cost=capture_cost,
                            ):
                                full_answer += content

                                data = json.dumps(
                                    {"content": content},
                                    ensure_ascii=False,
                                )

                                yield f"data: {data}\n\n"

                            # 保存完整回答
                            await session_manager.add_message(
                                session_id,
                                "assistant",
                                full_answer,
                            )

                            # 裁剪历史消息
                            await session_manager.trim_messages(
                                session_id
                            )

                            # 累计当前 Session 的模型成本
                            try:
                                await session_manager.add_session_cost(
                                    session_id,
                                    request_cost,
                                )

                            except Exception:
                                logger.exception(
                                    "记录流式 Session 成本失败，"
                                    "session_id=%s，request_cost=%s",
                                    session_id,
                                    request_cost,
                                )

                            logger.info(
                                "流式模型调用成功，session_id=%s",
                                session_id,
                            )

                            # 标记业务处理成功
                            span.set_attribute(
                                "chat.stream.outcome",
                                "success",
                            )

                            # 发送 SSE 完成事件
                            yield "event: done\ndata: [DONE]\n\n"

                        except (
                            ConcurrencyLimitTimeout,
                            GlobalConcurrencyWaitTimeout,
                            GlobalConcurrencyBackendUnavailable,
                            GlobalConcurrencyLeaseLost,
                        ):
                            logger.warning(
                                "流式请求全局并发控制失败，session_id=%s",
                                session_id,
                                exc_info=True,
                            )

                            # 标记流式请求失败
                            span.set_attribute(
                                "chat.stream.outcome",
                                "error",
                            )
                            span.set_attribute(
                                "chat.stream.error.type",
                                "ConcurrencyControlError",
                            )
                            span.set_status(
                                Status(
                                    StatusCode.ERROR,
                                    "ConcurrencyControlError",
                                )
                            )

                            # 回滚用户消息
                            try:
                                await session_manager.remove_message(
                                    session_id,
                                    "user",
                                    request.message,
                                )

                            except Exception:
                                logger.exception(
                                    "流式全局并发控制失败后"
                                    "回滚用户消息失败，session_id=%s",
                                    session_id,
                                )

                            error_data = json.dumps(
                                {
                                    "error": "模型服务当前繁忙，请稍后重试"
                                },
                                ensure_ascii=False,
                            )

                            yield (
                                f"event: error\n"
                                f"data: {error_data}\n\n"
                            )

                        except Exception as exc:
                            logger.exception(
                                "DeepSeek 流式调用异常，session_id=%s",
                                session_id,
                            )

                            # 标记流式请求失败
                            span.set_attribute(
                                "chat.stream.outcome",
                                "error",
                            )
                            span.set_attribute(
                                "chat.stream.error.type",
                                type(exc).__name__,
                            )
                            span.set_status(
                                Status(
                                    StatusCode.ERROR,
                                    type(exc).__name__,
                                )
                            )

                            # 回滚用户消息
                            await session_manager.remove_message(
                                session_id,
                                "user",
                                request.message,
                            )

                            error_data = json.dumps(
                                {"error": "DeepSeek API 调用失败"},
                                ensure_ascii=False,
                            )

                            yield (
                                f"event: error\n"
                                f"data: {error_data}\n\n"
                            )

                except TimeoutError as exc:
                    logger.warning(
                        "获取流式会话锁超时，session_id=%s",
                        session_id,
                    )

                    span.set_attribute(
                        "chat.stream.outcome",
                        "error",
                    )
                    span.set_attribute(
                        "chat.stream.error.type",
                        type(exc).__name__,
                    )
                    span.set_status(
                        Status(
                            StatusCode.ERROR,
                            type(exc).__name__,
                        )
                    )

                    error_data = json.dumps(
                        {"error": "会话正在处理中，请稍后重试"},
                        ensure_ascii=False,
                    )

                    yield (
                        f"event: error\n"
                        f"data: {error_data}\n\n"
                    )

                except LockRenewalError as exc:
                    logger.exception(
                        "Redis 会话锁续期失败，"
                        "流式业务已停止，session_id=%s",
                        session_id,
                    )

                    span.set_attribute(
                        "chat.stream.outcome",
                        "error",
                    )
                    span.set_attribute(
                        "chat.stream.error.type",
                        type(exc).__name__,
                    )
                    span.set_status(
                        Status(
                            StatusCode.ERROR,
                            type(exc).__name__,
                        )
                    )

                    error_data = json.dumps(
                        {"error": "会话锁续期失败，请重试"},
                        ensure_ascii=False,
                    )

                    yield (
                        f"event: error\n"
                        f"data: {error_data}\n\n"
                    )

            except asyncio.CancelledError:
                # 客户端断开连接或请求被取消
                span.set_attribute(
                    "chat.stream.cancelled",
                    True,
                )
                raise

            except Exception as exc:
                # 捕获没有被内部业务分支处理的异常
                span.set_attribute(
                    "chat.stream.outcome",
                    "error",
                )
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

            finally:
                logger.info(
                    "流式生成器退出，session_id=%s",
                    session_id,
                )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
