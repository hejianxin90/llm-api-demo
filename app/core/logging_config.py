import logging
import os
from logging.handlers import RotatingFileHandler
from app.core.request_context import request_id_var


class RequestIdFilter(logging.Filter):
    """自动为日志记录添加 Request ID"""

    def filter(self, record):
        record.request_id = request_id_var.get()
        return True


def setup_logging():
    """配置项目统一日志系统"""
    if logging.getLogger().handlers:
        return
    log_dir = "logs"
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "app.log")

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.addFilter(RequestIdFilter())
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s [request_id=%(request_id)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    console_handler = logging.StreamHandler()
    console_handler.addFilter(RequestIdFilter())
    console_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s [request_id=%(request_id)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logging.basicConfig(
        level=logging.INFO,
        handlers=[console_handler, file_handler],
    )
