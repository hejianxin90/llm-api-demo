import asyncio
import hmac
import logging
import os
import re
import time
from pathlib import Path

import redis.asyncio as redis
from fastapi import FastAPI, Header, HTTPException, Request
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

app = FastAPI(title="LLM API Recovery Service")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("recovery")

TOKEN = os.environ.get("RECOVERY_WEBHOOK_TOKEN", "")
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
SCRIPT = Path(__file__).resolve().parent / "restart_api.sh"

ALLOWED_SERVICES = {"llm-api-1", "llm-api-2", "llm-api-3"}

COOLDOWN_SECONDS = 600
MAX_RESTARTS = 3
RESTART_WINDOW_SECONDS = 86400

redis_client = redis.from_url(
    REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
)

# 返回值：
# 0 = 冷却中
# 1 = 预算耗尽
# 2 = 已获得重启许可
#
# KEYS[1] = last_restart
# KEYS[2] = restart_history (Sorted Set)
# KEYS[3] = 旧版 restart_count
#
# Sorted Set 中每条记录的 score 和 member 都是重启时间戳。
ACQUIRE_RESTART_LUA = """
local last_key = KEYS[1]
local history_key = KEYS[2]
local legacy_count_key = KEYS[3]

local now = tonumber(ARGV[1])
local cooldown = tonumber(ARGV[2])
local max_restarts = tonumber(ARGV[3])
local window = tonumber(ARGV[4])

-- 迁移旧版计数器：保留旧版最近一次重启记录。
local history_count = redis.call('ZCARD', history_key)
local legacy_count = tonumber(redis.call('GET', legacy_count_key) or '0')
local last = tonumber(redis.call('GET', last_key) or '0')

if history_count == 0 and legacy_count > 0 and last > 0 then
    redis.call('ZADD', history_key, last, tostring(last))
end

-- 旧版计数器不再使用。
redis.call('DEL', legacy_count_key)

-- 清除滚动窗口以外的历史记录。
redis.call('ZREMRANGEBYSCORE', history_key, '-inf', now - window)

-- 检查冷却。
last = tonumber(redis.call('GET', last_key) or '0')
if last > 0 and now - last < cooldown then
    return 0
end

-- 检查滚动 24 小时预算。
local count = redis.call('ZCARD', history_key)
if count >= max_restarts then
    return 1
end

-- 记录本次获准的重启。
redis.call('ZADD', history_key, now, tostring(now))
redis.call('EXPIRE', history_key, window)

-- 冷却键只保留 10 分钟。
redis.call('SET', last_key, now, 'EX', cooldown)

return 2
"""


@app.on_event("startup")
async def startup():
    await redis_client.ping()
    logger.info("Recovery Redis connected")


@app.on_event("shutdown")
async def shutdown():
    await redis_client.aclose()


@app.get("/health")
async def health():
    try:
        await redis_client.ping()
        return {"status": "ok", "redis": "ok"}
    except redis.RedisError:
        raise HTTPException(
            status_code=503,
            detail="Redis unavailable",
        )


async def acquire_restart_permission(service: str) -> int:
    now = int(time.time())

    return int(
        await redis_client.eval(
            ACQUIRE_RESTART_LUA,
            3,
            f"recovery:{service}:last_restart",
            f"recovery:{service}:restart_history",
            f"recovery:{service}:restart_count",
            now,
            COOLDOWN_SECONDS,
            MAX_RESTARTS,
            RESTART_WINDOW_SECONDS,
        )
    )


async def wait_for_api_health(
    service: str,
    timeout: int = 60,
) -> bool:
    """通过 Docker Compose 检查指定 API 容器的内部健康接口。"""
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        process = None

        try:
            process = await asyncio.create_subprocess_exec(
                "docker",
                "compose",
                "exec",
                "-T",
                service,
                "python",
                "-c",
                (
                    "import urllib.request; "
                    "r = urllib.request.urlopen("
                    "'http://127.0.0.1:8000/health', timeout=3); "
                    "print(r.read().decode())"
                ),
                cwd=str(PROJECT_ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=5,
            )

            if process.returncode == 0:
                logger.info(
                    "API health check passed: service=%s response=%s",
                    service,
                    stdout.decode(errors="replace")[:500],
                )
                return True

            logger.warning(
                "API not healthy yet: service=%s stderr=%s",
                service,
                stderr.decode(errors="replace")[:300],
            )

        except asyncio.TimeoutError:
            if process and process.returncode is None:
                process.kill()
                await process.wait()

            logger.warning(
                "API health check timed out: service=%s",
                service,
            )

        except Exception:
            logger.exception(
                "API health check error: service=%s",
                service,
            )

        await asyncio.sleep(2)

    logger.error("API health check failed: service=%s", service)
    return False


@app.post("/webhook")
async def webhook(
    request: Request,
    authorization: str | None = Header(default=None),
):
    if not TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Webhook token not configured",
        )

    expected = f"Bearer {TOKEN}"
    if not authorization or not hmac.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")

    if int(request.headers.get("content-length", "0") or "0") > 65536:
        raise HTTPException(status_code=413, detail="Payload too large")

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    alerts = payload.get("alerts", [])
    if not isinstance(alerts, list) or len(alerts) > 10:
        raise HTTPException(status_code=400, detail="Invalid alerts list")

    results = []

    for alert in alerts:
        if not isinstance(alert, dict):
            continue

        labels = alert.get("labels", {})
        if not isinstance(labels, dict):
            continue

        if labels.get("alertname") != "LLMAPIInstanceDown":
            continue

        if alert.get("status") != "firing":
            continue

        replica = labels.get("replica", "")
        match = re.fullmatch(r"api-([123])", replica)

        if not match:
            logger.warning(
                "Recovery alert ignored: alertname=%s replica=%s reason=not_in_allowlist",
                labels.get("alertname"),
                replica,
            )
            continue

        service = f"llm-api-{match.group(1)}"

        try:
            permission = await acquire_restart_permission(service)
        except redis.RedisError:
            logger.exception("Redis error while acquiring restart permission")
            results.append(
                {
                    "service": service,
                    "result": "redis_error",
                }
            )
            continue

        if permission == 0:
            results.append({"service": service, "result": "cooldown"})
            continue

        if permission == 1:
            results.append(
                {
                    "service": service,
                    "result": "budget_exhausted",
                }
            )
            continue

        logger.warning("Restart requested: service=%s", service)

        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                str(SCRIPT),
                service,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=30,
            )

            if process.returncode != 0:
                logger.error(
                    "Restart failed: service=%s stderr=%s",
                    service,
                    stderr.decode(errors="replace")[:1000],
                )
                results.append(
                    {
                        "service": service,
                        "result": "restart_failed",
                    }
                )
                continue

            healthy = await wait_for_api_health(service, timeout=60)

            if healthy:
                results.append(
                    {
                        "service": service,
                        "result": "restart_completed",
                        "health": "healthy",
                    }
                )
            else:
                results.append(
                    {
                        "service": service,
                        "result": "health_check_failed",
                        "health": "unhealthy",
                    }
                )

        except asyncio.TimeoutError:
            if process and process.returncode is None:
                process.kill()
                await process.wait()

            logger.error("Restart timed out: service=%s", service)
            results.append(
                {
                    "service": service,
                    "result": "restart_timeout",
                }
            )

        except Exception:
            logger.exception("Recovery execution failed: service=%s", service)
            results.append(
                {
                    "service": service,
                    "result": "execution_error",
                }
            )

    return {"results": results}
