import logging
import os
import pytest
from logging.handlers import RotatingFileHandler
from unittest.mock import patch, MagicMock
from app.core.logging_config import RequestIdFilter, setup_logging
from app.core.request_context import request_id_var


@pytest.fixture
def isolated_root_logger():
    """隔离 root logger，临时移除 pytest 的日志捕获 handler。"""
    root = logging.getLogger()

    old_handlers = root.handlers[:]
    old_level = root.level

    for handler in old_handlers:
        root.removeHandler(handler)

    yield root

    # 关闭测试期间创建的 handler
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()

    # 恢复 pytest 原有 handler
    for handler in old_handlers:
        root.addHandler(handler)

    root.setLevel(old_level)


@pytest.mark.unit
def test_request_id_filter_adds_request_id():
    """过滤器应将当前 Request ID 写入日志记录。"""
    token = request_id_var.set("test-request-123")

    try:
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="测试日志",
            args=(),
            exc_info=None,
        )

        log_filter = RequestIdFilter()

        assert log_filter.filter(record) is True
        assert record.request_id == "test-request-123"

    finally:
        request_id_var.reset(token)


@pytest.mark.unit
def test_setup_logging_creates_handlers(tmp_path, monkeypatch):
    """应创建日志目录，并将两个 handler 交给 basicConfig。"""
    monkeypatch.chdir(tmp_path)

    with patch("app.core.logging_config.logging.getLogger") as mock_get_logger, patch(
        "app.core.logging_config.logging.basicConfig"
    ) as mock_basic_config, patch(
        "app.core.logging_config.RotatingFileHandler"
    ) as mock_file_handler, patch(
        "app.core.logging_config.logging.StreamHandler"
    ) as mock_stream_handler:

        mock_get_logger.return_value.handlers = []

        mock_file_handler.return_value = MagicMock()
        mock_stream_handler.return_value = MagicMock()

        setup_logging()

        assert (tmp_path / "logs").is_dir()

        mock_file_handler.assert_called_once()
        mock_stream_handler.assert_called_once()

        mock_basic_config.assert_called_once()

        kwargs = mock_basic_config.call_args.kwargs

        assert kwargs["level"] == logging.INFO
        assert len(kwargs["handlers"]) == 2


@pytest.mark.unit
def test_file_handler_rotation_config(tmp_path, monkeypatch):
    """文件 handler 应使用预期的轮转参数和 UTF-8 编码。"""
    monkeypatch.chdir(tmp_path)

    with patch("app.core.logging_config.logging.getLogger") as mock_get_logger, patch(
        "app.core.logging_config.logging.basicConfig"
    ), patch("app.core.logging_config.RotatingFileHandler") as mock_file_handler, patch(
        "app.core.logging_config.logging.StreamHandler"
    ):

        mock_get_logger.return_value.handlers = []

        setup_logging()

        mock_file_handler.assert_called_once_with(
            os.path.join("logs", "app.log"),
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )


@pytest.mark.unit
def test_setup_logging_does_not_duplicate_handlers(isolated_root_logger):
    """root logger 已有 handler 时，不应重复配置。"""
    root = isolated_root_logger

    existing_handler = logging.StreamHandler()
    root.addHandler(existing_handler)

    original_handlers = root.handlers[:]

    setup_logging()

    assert root.handlers == original_handlers
