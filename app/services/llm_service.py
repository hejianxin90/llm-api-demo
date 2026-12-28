import time
import asyncio
from app.services.retry import run_with_retry, run_with_retry_sync
from openai import OpenAI, AsyncOpenAI
from datetime import datetime
from zoneinfo import ZoneInfo
from app.core.config import settings
from app.services.global_concurrency import global_concurrency_limiter
from app.core.metrics import (
    LLM_CACHE_TOKENS_TOTAL,
    LLM_ERRORS_TOTAL,
    LLM_REQUEST_DURATION,
    LLM_REQUESTS_TOTAL,
    LLM_TOKENS_TOTAL,
    LLM_COST_TOTAL,
    LLM_REQUEST_RETRIES,
    LLM_REQUEST_TIMEOUTS,
    LLM_REQUEST_FAILURES,
)
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode


class LLMService:
    def __init__(self):
        # 普通聊天：同步客户端
        self.client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=str(settings.deepseek_base_url),
            timeout=settings.llm_request_timeout,
            max_retries=0,
        )

        # 流式聊天：异步客户端
        self.async_client = AsyncOpenAI(
            api_key=settings.deepseek_api_key,
            base_url=str(settings.deepseek_base_url),
            timeout=settings.llm_request_timeout,
            max_retries=0,
        )

        # 初始化可靠性指标
        LLM_REQUEST_RETRIES.labels(model=settings.deepseek_model)
        LLM_REQUEST_TIMEOUTS.labels(model=settings.deepseek_model)
        LLM_REQUEST_FAILURES.labels(model=settings.deepseek_model)

    @staticmethod
    def _is_peak_hours() -> bool:
        """判断当前是否处于 DeepSeek 高峰计费时段（北京时间）。"""

        now = datetime.now(ZoneInfo("Asia/Shanghai"))

        # 周一至周五：09:00–12:00、14:00–18:00
        if now.weekday() >= 5:
            return False

        morning_peak = 9 <= now.hour < 12
        afternoon_peak = 14 <= now.hour < 18

        return morning_peak or afternoon_peak

    @staticmethod
    def _record_usage(usage, model: str) -> float:
        """记录模型返回的 Token 用量。"""

        if usage is None:
            return 0.0

        prompt_tokens = getattr(usage, "prompt_tokens", None)
        completion_tokens = getattr(usage, "completion_tokens", None)

        cache_hit_tokens = getattr(usage, "prompt_cache_hit_tokens", None)
        cache_miss_tokens = getattr(usage, "prompt_cache_miss_tokens", None)

        if isinstance(prompt_tokens, int) and prompt_tokens > 0:
            LLM_TOKENS_TOTAL.labels(direction="input").inc(prompt_tokens)

        if isinstance(completion_tokens, int) and completion_tokens > 0:
            LLM_TOKENS_TOTAL.labels(direction="output").inc(completion_tokens)

        if isinstance(cache_hit_tokens, int) and cache_hit_tokens > 0:
            LLM_CACHE_TOKENS_TOTAL.labels(cache_type="hit").inc(cache_hit_tokens)

        if isinstance(cache_miss_tokens, int) and cache_miss_tokens > 0:
            LLM_CACHE_TOKENS_TOTAL.labels(cache_type="miss").inc(cache_miss_tokens)

        # 根据请求发生时的峰谷时段选择价格
        is_peak = LLMService._is_peak_hours()

        cache_hit_price = (
            settings.llm_cache_hit_price_peak
            if is_peak
            else settings.llm_cache_hit_price_off_peak
        )

        cache_miss_price = (
            settings.llm_cache_miss_price_peak
            if is_peak
            else settings.llm_cache_miss_price_off_peak
        )

        output_price = (
            settings.llm_output_price_peak
            if is_peak
            else settings.llm_output_price_off_peak
        )
        total_cost = 0.0
        # 缓存命中输入成本
        if isinstance(cache_hit_tokens, int) and cache_hit_tokens > 0:
            cost = cache_hit_tokens * cache_hit_price / 1_000_000
            total_cost += cost

            LLM_COST_TOTAL.labels(
                cost_type="input_cache_hit",
                currency="CNY",
                model=model,
            ).inc(cost)

        # 缓存未命中输入成本
        if isinstance(cache_miss_tokens, int) and cache_miss_tokens > 0:
            cost = cache_miss_tokens * cache_miss_price / 1_000_000
            total_cost += cost

            LLM_COST_TOTAL.labels(
                cost_type="input_cache_miss",
                currency="CNY",
                model=model,
            ).inc(cost)

        # 输出成本
        if isinstance(completion_tokens, int) and completion_tokens > 0:
            cost = completion_tokens * output_price / 1_000_000
            total_cost += cost

            LLM_COST_TOTAL.labels(
                cost_type="output",
                currency="CNY",
                model=model,
            ).inc(cost)
        return total_cost

    def chat(self, messages: list[dict]) -> str:
        """普通非流式模型调用。"""

        start_time = time.perf_counter()
        method = "chat"

        LLM_REQUESTS_TOTAL.labels(method=method).inc()

        try:

            def operation():
                return self.client.chat.completions.create(
                    model=settings.deepseek_model,
                    messages=messages,
                    stream=False,
                    extra_body={"thinking": {"type": "disabled"}},
                )

            response = run_with_retry_sync(
                operation,
                max_retries=settings.llm_max_retries,
                base_delay=settings.llm_retry_base_delay,
                max_delay=settings.llm_retry_max_delay,
                on_retry=lambda exc: LLM_REQUEST_RETRIES.labels(
                    model=settings.deepseek_model,
                ).inc(),
                on_timeout=lambda: LLM_REQUEST_TIMEOUTS.labels(
                    model=settings.deepseek_model,
                ).inc(),
                on_final_failure=lambda: LLM_REQUEST_FAILURES.labels(
                    model=settings.deepseek_model,
                ).inc(),
            )

            self._record_usage(
                getattr(response, "usage", None),
                model=settings.deepseek_model,
            )

            return response.choices[0].message.content or ""

        except Exception:
            LLM_ERRORS_TOTAL.labels(method=method).inc()
            raise

        finally:
            LLM_REQUEST_DURATION.labels(method=method).observe(
                time.perf_counter() - start_time
            )

    async def chat_async_with_cost(
        self,
        messages: list[dict],
    ) -> tuple[str, float]:
        """异步非流式模型调用，同时返回本次请求成本。"""

        start_time = time.perf_counter()
        method = "chat_async"

        LLM_REQUESTS_TOTAL.labels(method=method).inc()

        try:
            async with global_concurrency_limiter.acquire():

                async def operation():
                    return await self.async_client.chat.completions.create(
                        model=settings.deepseek_model,
                        messages=messages,
                        stream=False,
                        extra_body={"thinking": {"type": "disabled"}},
                    )

                tracer = trace.get_tracer(__name__)

                with tracer.start_as_current_span(
                    "llm.provider.request"
                ) as span:
                    span.set_attribute(
                        "gen_ai.system",
                        "deepseek",
                    )
                    span.set_attribute(
                        "gen_ai.request.model",
                        settings.deepseek_model,
                    )
                    span.set_attribute(
                        "llm.retry.max_retries",
                        settings.llm_max_retries,
                    )

                    try:
                        response = await run_with_retry(
                            operation,
                            max_retries=settings.llm_max_retries,
                            base_delay=settings.llm_retry_base_delay,
                            max_delay=settings.llm_retry_max_delay,
                            on_retry=lambda exc: LLM_REQUEST_RETRIES.labels(
                                model=settings.deepseek_model,
                            ).inc(),
                            on_timeout=lambda: LLM_REQUEST_TIMEOUTS.labels(
                                model=settings.deepseek_model,
                            ).inc(),
                            on_final_failure=lambda: LLM_REQUEST_FAILURES.labels(
                                model=settings.deepseek_model,
                            ).inc(),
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

                cost = self._record_usage(
                    getattr(response, "usage", None),
                    model=settings.deepseek_model,
                )

                answer = response.choices[0].message.content or ""

                return answer, cost

        except Exception:
            LLM_ERRORS_TOTAL.labels(method=method).inc()
            raise

        finally:
            LLM_REQUEST_DURATION.labels(method=method).observe(
                time.perf_counter() - start_time
            )

    async def chat_async(self, messages: list[dict]) -> str:
        """异步非流式模型调用，保持原有字符串返回格式。"""

        answer, _ = await self.chat_async_with_cost(messages)
        return answer

    async def chat_stream(
        self,
        messages: list[dict],
        on_cost=None,
    ):
        """异步流式模型调用，记录 OpenTelemetry Span。"""

        start_time = time.perf_counter()
        method = "chat_stream"

        LLM_REQUESTS_TOTAL.labels(method=method).inc()

        try:
            # 获取 Redis 全局并发许可
            async with global_concurrency_limiter.acquire():

                async def operation():
                    return await self.async_client.chat.completions.create(
                        model=settings.deepseek_model,
                        messages=messages,
                        stream=True,
                        stream_options={"include_usage": True},
                        extra_body={"thinking": {"type": "disabled"}},
                    )

                tracer = trace.get_tracer(__name__)

                # 模型提供商请求 Span
                with tracer.start_as_current_span(
                    "llm.provider.stream"
                ) as span:

                    provider_start_time = time.perf_counter()

                    span.set_attribute(
                        "gen_ai.system",
                        "deepseek",
                    )
                    span.set_attribute(
                        "gen_ai.request.model",
                        settings.deepseek_model,
                    )
                    span.set_attribute(
                        "llm.retry.max_retries",
                        settings.llm_max_retries,
                    )

                    stream = None
                    first_token_time = None
                    chunk_count = 0
                    outcome = "error"

                    try:
                        # 创建流式请求，保留原有重试机制
                        stream = await run_with_retry(
                            operation,
                            max_retries=settings.llm_max_retries,
                            base_delay=settings.llm_retry_base_delay,
                            max_delay=settings.llm_retry_max_delay,
                            on_retry=lambda exc: LLM_REQUEST_RETRIES.labels(
                                model=settings.deepseek_model,
                            ).inc(),
                            on_timeout=lambda: LLM_REQUEST_TIMEOUTS.labels(
                                model=settings.deepseek_model,
                            ).inc(),
                            on_final_failure=lambda: LLM_REQUEST_FAILURES.labels(
                                model=settings.deepseek_model,
                            ).inc(),
                        )

                        # 逐块读取模型响应
                        async for chunk in stream:

                            # 处理最后一个 usage chunk
                            usage = getattr(chunk, "usage", None)

                            if usage is not None:
                                request_cost = self._record_usage(
                                    usage,
                                    model=settings.deepseek_model,
                                )

                                if on_cost is not None:
                                    on_cost(request_cost)

                            # 最后的 usage chunk 可能没有 choices
                            choices = getattr(chunk, "choices", None)

                            if not choices:
                                continue

                            content = choices[0].delta.content

                            if content:
                                chunk_count += 1

                                # 记录首个非空内容块到达时间
                                if first_token_time is None:
                                    first_token_time = time.perf_counter()

                                yield content

                        outcome = "success"

                    except (asyncio.CancelledError, GeneratorExit) as exc:
                        # 客户端取消请求或生成器关闭
                        outcome = "cancelled"

                        span.set_attribute(
                            "llm.stream.cancelled",
                            True,
                        )
                        span.set_attribute(
                            "llm.stream.cancellation_type",
                            type(exc).__name__,
                        )

                        raise

                    except Exception as exc:
                        # 普通异常
                        outcome = "error"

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
                        # 记录流式请求统计信息
                        end_time = time.perf_counter()

                        span.set_attribute(
                            "llm.stream.outcome",
                            outcome,
                        )
                        span.set_attribute(
                            "llm.stream.chunk_count",
                            chunk_count,
                        )
                        span.set_attribute(
                            "llm.stream.duration_ms",
                            round(
                                (end_time - provider_start_time) * 1000,
                                2,
                            ),
                        )

                        # 记录首个内容块到达时间
                        if first_token_time is not None:
                            span.set_attribute(
                                "llm.stream.ttft_ms",
                                round(
                                    (first_token_time - provider_start_time) * 1000,
                                    2,
                                ),
                            )

                        # 确保关闭模型流
                        if stream is not None:
                            await stream.close()

        except Exception:
            LLM_ERRORS_TOTAL.labels(method=method).inc()
            raise

        finally:
            # 保留原有 Prometheus 请求总耗时指标
            LLM_REQUEST_DURATION.labels(method=method).observe(
                time.perf_counter() - start_time
            )

# 创建全局模型服务实例
llm_service = LLMService()
