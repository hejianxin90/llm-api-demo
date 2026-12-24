from prometheus_client import multiprocess


# 仅信任 Docker 内部网络中的代理。
# Docker Compose 默认网络通常使用 172.16.0.0/12、
# 192.168.0.0/16 或 10.0.0.0/8。
forwarded_allow_ips = "172.18.0.0/16"


def child_exit(server, worker):
    """Worker 退出后清理 Prometheus 多进程 Gauge 数据。"""
    multiprocess.mark_process_dead(worker.pid)
