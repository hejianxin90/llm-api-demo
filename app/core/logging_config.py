
import logging
import os
from logging.handlers import RotatingFileHandler

from opentelemetry import trace

from app.core.request_context import request_id_var


class RequestIdFilter(logging.Filter):
    """自动为日志记录添加 Request ID。"""

    def filter(self, record):
        record.request_id = request_id_var.get()
        return True


class TraceContextFilter(logging.Filter):
    """自动为日志记录添加 OpenTelemetry Trace ID 和 Span ID。"""

    def filter(self, record):
        span_context = trace.get_current_span().get_span_context()

        if span_context.is_valid:
            record.trace_id = format(span_context.trace_id, "032x")
            record.span_id = format(span_context.span_id, "016x")
        else:
            # 当前日志不属于任何有效的 Trace
            record.trace_id = "-"
            record.span_id = "-"

        return True


def setup_logging():
    """配置项目统一日志系统。"""

    if logging.getLogger().handlers:
        return

    log_dir = "logs"
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "app.log")

    log_format = (
        "%(asctime)s %(levelname)s %(name)s "
        "[request_id=%(request_id)s "
        "trace_id=%(trace_id)s "
        "span_id=%(span_id)s]: %(message)s"
    )

    date_format = "%Y-%m-%d %H:%M:%S"

    # 文件日志
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.addFilter(RequestIdFilter())
    file_handler.addFilter(TraceContextFilter())
    file_handler.setFormatter(
        logging.Formatter(log_format, datefmt=date_format)
    )

    # 控制台日志
    console_handler = logging.StreamHandler()
    console_handler.addFilter(RequestIdFilter())
    console_handler.addFilter(TraceContextFilter())
    console_handler.setFormatter(
        logging.Formatter(log_format, datefmt=date_format)
    )

    logging.basicConfig(
        level=logging.INFO,
        handlers=[console_handler, file_handler],
    )
