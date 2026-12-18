import time
import json
import logging
import uuid
from app.core.logging_config import setup_logging
from fastapi import FastAPI, HTTPException, Request
from app.core.request_context import request_id_var
from app.core.config import DEEPSEEK_MODEL
from app.services.llm_service import llm_service
from app.models.chat import ChatRequest, ChatResponse
from app.sessions.manager import session_manager
from fastapi.responses import JSONResponse, StreamingResponse

setup_logging()
app = FastAPI(
    title="LLM API Learning",
    description="支持多轮对话的 DeepSeek AI 服务",
    version="2.0.0",
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    token = request_id_var.set(request_id)

    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        request_id_var.reset(token)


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


@app.get("/")
def home():
    return {"message": "Welcome to my LLM API Service!", "status": "running"}


@app.get("/health")
def health_check():
    logger.debug("收到健康检查请求")

    return {"status": "healthy", "service": "llm-api-learning"}


@app.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest):
    start_time = time.perf_counter()
    session_id = request.session_id
    if not session_id:
        session_id = session_manager.create_session()
    logger.info(
        "收到聊天请求，session_id=%s，message_length=%s",
        session_id,
        len(request.message),
    )
    messages = session_manager.get_messages(session_id)

    # 保存用户消息
    session_manager.add_message(session_id, "user", request.message)

    try:
        llm_start_time = time.perf_counter()
        preprocess_duration = llm_start_time - start_time
        logger.info(
            "API 前处理完成，session_id=%s，preprocess_duration=%.3fs",
            session_id,
            preprocess_duration,
        )
        answer = llm_service.chat(messages)
        llm_duration = time.perf_counter() - llm_start_time
        logger.info(
            "模型调用成功，session_id=%s，llm_duration=%.3fs",
            session_id,
            llm_duration,
        )
        # 保存模型回答
        session_manager.add_message(session_id, "assistant", answer)

        # 保留 system prompt 和最近 20 条消息
        session_manager.trim_messages(session_id)
        duration = time.perf_counter() - start_time
        logger.info(
            "聊天请求处理完成，session_id=%s，duration=%.3fs",
            session_id,
            duration,
        )
        return ChatResponse(session_id=session_id, answer=answer, model=DEEPSEEK_MODEL)

    except Exception:
        # 请求失败时撤销刚才添加的用户消息
        session_manager.remove_last_message(session_id)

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


@app.delete("/sessions/{session_id}")
def clear_session(session_id: str):

    deleted = session_manager.delete_session(session_id)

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


@app.post("/chat/stream")
def chat_stream(request: ChatRequest):

    # 获取或创建会话 ID
    session_id = request.session_id

    if not session_id:
        session_id = session_manager.create_session()
    logger.info("收到流式聊天请求，session_id=%s", session_id)
    messages = session_manager.get_messages(session_id)

    # 保存用户消息
    session_manager.add_message(session_id, "user", request.message)

    def generate():
        full_answer = ""

        try:
            # 开启 DeepSeek 流式输出
            for content in llm_service.chat_stream(messages):
                full_answer += content

                data = json.dumps({"content": content}, ensure_ascii=False)

                yield f"data: {data}\n\n"
            # 完整回答保存到会话历史
            session_manager.add_message(session_id, "assistant", full_answer)
            session_manager.trim_messages(session_id)
            logger.info("流式模型调用成功，session_id=%s", session_id)
            # 发送结束事件
            yield "event: done\ndata: [DONE]\n\n"

        except Exception:
            logger.exception(
                "DeepSeek 流式调用异常，session_id=%s",
                session_id,
            )
            # 请求失败时撤销用户消息
            session_manager.remove_last_message(session_id)
            error_data = json.dumps(
                {"error": "DeepSeek API 调用失败"}, ensure_ascii=False
            )

            yield f"event: error\ndata: {error_data}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
