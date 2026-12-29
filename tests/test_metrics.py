from unittest.mock import Mock

from app.core import metrics


def test_get_metrics_with_multiprocess_enabled(monkeypatch):
    """启用 Prometheus 多进程模式时，使用 MultiProcessCollector。"""
    registry = Mock()
    generated_metrics = b"multiprocess_metrics"

    registry_factory = Mock(return_value=registry)
    collector_factory = Mock()
    generate_latest_mock = Mock(return_value=generated_metrics)

    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "/tmp/prometheus-multiproc")

    monkeypatch.setattr(
        metrics,
        "CollectorRegistry",
        registry_factory,
    )
    monkeypatch.setattr(
        metrics.multiprocess,
        "MultiProcessCollector",
        collector_factory,
    )
    monkeypatch.setattr(
        metrics,
        "generate_latest",
        generate_latest_mock,
    )

    result, content_type = metrics.get_metrics()

    registry_factory.assert_called_once_with()
    collector_factory.assert_called_once_with(registry)
    generate_latest_mock.assert_called_once_with(registry)

    assert result == generated_metrics
    assert content_type == metrics.CONTENT_TYPE_LATEST