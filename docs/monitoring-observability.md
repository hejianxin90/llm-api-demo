# LLM API 监控与可观测性实战

> 项目：`llm-api-demo`  
> Kubernetes Namespace：`llm-api`、`monitoring`  
> 整理范围：Prometheus、Grafana、Alertmanager、Webhook、HPA、CPU 压力测试与故障排查  
> 说明：本文根据本次项目实践记录整理。配置片段用于说明关键结构；若要直接部署，请以项目仓库中的实际 YAML 为准。

---

## 1. 实战目标与整体架构

本阶段完成了 LLM API 服务的监控、可视化、告警通知和自动扩缩容验证，并通过一次受控 CPU 压力测试走通告警恢复闭环。

### 1.1 组件与职责

| 组件 | Namespace | 主要职责 |
|---|---|---|
| LLM API | `llm-api` | 提供 API 服务 |
| Redis | `llm-api` | 为应用并发控制等功能提供 Redis 服务 |
| Prometheus | `monitoring` | 采集指标、执行 PromQL、计算告警规则 |
| Grafana | `monitoring` | 展示监控 Dashboard |
| Alertmanager | `monitoring` | 接收告警并按路由分组、转发 |
| Webhook Receiver | `monitoring` | 接收并记录告警 Webhook |
| HPA | `llm-api` | 根据 CPU 指标自动调整 API 副本数 |
| Metrics Server | `kube-system` | 为 Kubernetes Metrics API / HPA 提供资源指标 |

### 1.2 数据流

```text
LLM API Pods / Kubernetes 节点指标
              |
              v
         Prometheus
          |      |
          |      +---- PromQL / Alert Rules
          |                    |
          v                    v
       Grafana             Alertmanager
                               |
                               v
                        Webhook Receiver

Metrics Server ---> HPA ---> 调整 llm-api Deployment 副本数
```

要点：

- Prometheus 负责采集和评估规则，不负责最终通知渠道的管理。
- Alertmanager 负责告警分组、路由、抑制及通知。
- Grafana 主要负责可视化；Dashboard 有数据不代表业务功能一定正常。
- HPA 使用 Kubernetes 资源指标扩缩容，与 Prometheus 告警规则是两条相关但不同的链路。

---

## 2. Kubernetes 服务与运行状态

### 2.1 API 服务

Namespace：`llm-api`

主要资源：

- Deployment：`llm-api`
- Service：`llm-api`
- Redis StatefulSet：`redis`
- Redis Service：`redis`
- Redis Headless Service：`redis-headless`
- HPA：`llm-api`

API Service 为集群内服务，端口 `8000/TCP`。本地健康检查曾通过端口转发访问：

```bash
curl http://127.0.0.1:8000/health
```

返回示例：

```json
{"status":"healthy","service":"llm-api-learning"}
```

### 2.2 API 资源配置

已确认的 API 容器资源配置：

| 资源 | Request | Limit |
|---|---:|---:|
| CPU | `200m` | `1` core |
| Memory | `256Mi` | `768Mi` |

这些值在 CPU 告警表达式和内存使用率计算中被用作分母。

### 2.3 配置与敏感信息

- ConfigMap：`llm-api-config`
- 已确认的模型配置：`DEEPSEEK_MODEL=deepseek-flash`
- Secret：`llm-api-secrets`
- Secret 中保存 `DEEPSEEK_API_KEY`

**安全注意：** 不要将 Secret 内容、API Key 或其他凭据写入文档、日志、命令输出或 Git 仓库。只记录 Secret 的资源名称和用途即可。

---

## 3. Prometheus 指标采集

### 3.1 Prometheus 运行信息

- Namespace：`monitoring`
- Service 端口：`9090`
- 本地访问端口：`9091`
- 本地地址：`http://localhost:9091`
- Scrape interval：`15s`
- Evaluation interval：`15s`
- Prometheus PVC：`prometheus-data`，容量 `5Gi`，状态曾确认是 `Bound`

**不要为了清理环境而随意删除 Prometheus PVC**，否则可能丢失时序数据。

### 3.2 已配置的采集任务

| Job | 采集目标 |
|---|---|
| `llm-api` | 通过 Kubernetes Pod Service Discovery 发现 API Pods |
| `kubelet-cadvisor` | 采集节点 / 容器资源指标 |
| `coredns` | 采集 CoreDNS 指标 |

`llm-api` 采集配置的关键筛选条件包括：

- Namespace：`llm-api`
- Pod 标签：`app=llm-api`
- 容器端口名称：`http`
- 只保留 Ready Pod

实践中曾看到 Prometheus Targets 为 `8/8 UP`（3 个 API、3 个 kubelet/cAdvisor、2 个 CoreDNS）。API 副本数变化时，API Targets 数量也会变化。

### 3.3 常用 PromQL

#### 查看采集成功的目标数量

```promql
count(up == 1)
```

#### 按 Job 统计健康目标

```promql
count by (job) (up == 1)
```

该表达式只统计健康目标。若要看每个 Job 的可用比例，可使用：

```promql
100 * sum by (job) (up) / count by (job) (up)
```

#### 按 Pod 查看 API CPU 使用量

```promql
sum by (pod) (
  rate(container_cpu_usage_seconds_total{
    namespace="llm-api",
    container="api"
  }[5m])
)
```

#### 按 Pod 查看 API 内存工作集

```promql
sum by (pod) (
  container_memory_working_set_bytes{
    namespace="llm-api",
    container="api"
  }
)
```

> 指标名称、标签是否存在以及容器标签的实际值，应以 Prometheus 中查询到的序列为准。不同运行环境可能有所差异。

---

## 4. Grafana Dashboard

### 4.1 基本信息

- Grafana 版本：`v12.3.1`
- Namespace：`monitoring`
- Service 端口：`3000`
- 本地地址：`http://localhost:3000`
- Dashboard 标题：`LLM API Monitoring`
- Dashboard UID：`ad85f5z`
- 默认时间范围：`now-1h`
- 自动刷新：`30s`

### 4.2 已完成的 15 个 Panel

| # | Panel |
|---:|---|
| 1 | LLM Global Concurrency In Progress |
| 2 | LLM Global Concurrency Errors |
| 3 | Healthy Scrape Targets |
| 4 | LLM Request Failures |
| 5 | API Request Latency P99 |
| 6 | API Request Latency P95 |
| 7 | API Request Rate by Pod |
| 8 | API CPU Usage by Pod |
| 9 | API CPU Usage % of Request |
| 10 | API Memory Usage by Pod |
| 11 | API Memory Usage % of Limit |
| 12 | LLM Request Retries |
| 13 | LLM Request Timeouts |
| 14 | LLM Concurrency In Progress |
| 15 | LLM Concurrency Wait Timeouts |

上述 Panel 均曾确认有数据。

### 4.3 指标解释与注意事项

1. **CPU 使用率相对于 Request**
   - API CPU Request 是 `200m`，即 `0.2` core。
   - 使用率可以超过 100%，表示实际 CPU 使用量超过 Request；这不等于超过 CPU Limit。

2. **内存使用率相对于 Limit**
   - API Memory Limit 是 `768Mi`。
   - 内存百分比 Panel 使用工作集内存除以 `768Mi` 计算。

3. **P95 / P99 延迟**
   - Histogram quantile 是基于桶数据的估算。
   - 流量较低时，P99 可能不稳定或缺少足够样本。

4. **Healthy Scrape Targets**
   - `up == 1` 表示 Prometheus 成功抓取目标。
   - 它不等于应用业务逻辑完全健康。

5. **HTTP 请求指标**
   - 实践中观察到的 HTTP 请求指标主要来自 `/health`。
   - 不应据此推断已经产生真实 LLM 推理请求流量。

6. **LLM 并发指标**
   - `LLM Global Concurrency In Progress` 使用的是各 Pod 应用指标求和。
   - 它不一定等同于 Redis 中唯一的全局租约数量；精确语义需要结合应用代码确认。
   - `LLM Global Concurrency Errors` 汇总了等待超时、租约丢失、后端错误等事件。若表达式计算的是事件速率，单位应按事件/秒理解，而不是请求/秒。

7. **cAdvisor**
   - kubelet/cAdvisor Targets 是节点层面的采集目标。
   - API Pod 的过滤仍需要使用对应的 namespace、pod、container 等标签。

---

## 5. Prometheus 告警规则

告警规则文件：

```text
k8s/monitoring/rules/api-alerts.yaml
```

已保留 3 条告警规则，测试用规则已清理。

### 5.1 LLMApiPodDown

用途：API Pod 的 Prometheus 采集目标不可用时触发。

```yaml
- alert: LLMApiPodDown
  expr: up{job="llm-api"} == 0
  for: 30s
  labels:
    severity: critical
```

### 5.2 LLMApiHighCPU

用途：单个 API Pod 的 CPU 使用量超过 CPU Request 的 80%，持续 5 分钟。

```yaml
- alert: LLMApiHighCPU
  expr: |
    (
      sum by (pod) (
        rate(container_cpu_usage_seconds_total{
          container="api",
          cpu="total",
          namespace="llm-api"
        }[5m])
      ) / 0.2 * 100
    ) > 80
  for: 5m
  labels:
    severity: warning
```

这里的 `0.2` 对应 `200m` CPU Request。

### 5.3 LLMApiHighMemory

用途：API Pod 工作集内存超过 `768Mi` Limit 的 80%，持续 5 分钟。

```yaml
- alert: LLMApiHighMemory
  expr: |
    (
      container_memory_working_set_bytes{
        container="api",
        namespace="llm-api"
      } / (768 * 1024 * 1024) * 100
    ) > 80
  for: 5m
  labels:
    severity: warning
```

### 5.4 规则校验

曾使用 `promtool check rules` 检查规则文件，结果通过，规则数为 3。

修改规则后，建议先执行语法校验，再应用配置并确认 Prometheus 已加载新规则。

---

## 6. Alertmanager 告警路由

### 6.1 基本信息

- Namespace：`monitoring`
- Service 端口：`9093`
- 本地地址：`http://localhost:9093`
- 使用的镜像版本：`prom/alertmanager:v0.28.1`

配置文件：

```text
k8s/monitoring/alertmanager-config.yaml
```

### 6.2 路由配置结构

实际配置的核心结构如下：

```yaml
global:
  resolve_timeout: 5m

route:
  receiver: default-receiver
  group_by:
    - alertname
    - namespace
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h

  routes:
    - matchers:
        - severity="critical"
      receiver: critical-receiver
      group_wait: 10s
      repeat_interval: 1h

    - matchers:
        - severity="warning"
      receiver: warning-receiver
      group_wait: 30s
      repeat_interval: 4h

receivers:
  - name: default-receiver

  - name: critical-receiver

  - name: warning-receiver
    webhook_configs:
      - url: http://webhook-receiver.monitoring.svc.cluster.local:8080/
        send_resolved: true
```

### 6.3 路由行为

| 严重级别 | Receiver | 分组等待 | 重复通知间隔 |
|---|---|---:|---:|
| critical | `critical-receiver` | 10s | 1h |
| warning | `warning-receiver` | 30s | 4h |
| 默认 | `default-receiver` | 30s | 4h |

**当前配置注意事项：**

- `warning-receiver` 配置了 Webhook，且 `send_resolved: true`。
- `critical-receiver` 当前没有配置 Webhook。
- 因此，当前 Webhook 验证覆盖的是 warning 路由；不要误以为 critical 告警也会通过同一个 Webhook 发送。

### 6.4 Firing 与 Resolved

- `Firing`：告警条件成立并满足 `for` 持续时间。
- `Resolved`：告警条件恢复，不再处于触发状态。
- `send_resolved: true`：通知接收端也会收到恢复通知。

---

## 7. Webhook Receiver

Webhook Receiver 是一个用于学习和验证通知链路的轻量 Python HTTP 服务。

- Namespace：`monitoring`
- Service：`webhook-receiver`
- Service 端口：`8080`
- Webhook 地址：

```text
http://webhook-receiver.monitoring.svc.cluster.local:8080/
```

它接收 Alertmanager 的 HTTP POST，并在日志中记录通知内容。

实践中完成了：

- 手动 POST 测试成功，HTTP 状态码为 `200`。
- 收到 Alertmanager 的 Firing 通知。
- 收到同一告警的 Resolved 通知。
- 两条通知具有相同 fingerprint：`7dbcdf497ae9bb62`。

该 Receiver 是 Python 标准库实现的学习用 HTTP 接收器，不是生产级通知平台。生产环境还需要考虑认证、访问控制、重试、持久化、消息队列和告警通知渠道等问题。

---

## 8. HPA 自动扩缩容

### 8.1 配置目标

已确认 HPA：

| 项目 | 值 |
|---|---:|
| HPA 名称 | `llm-api` |
| 目标 Deployment | `llm-api` |
| Min replicas | `3` |
| Max replicas | `6` |
| CPU target | `50%` |

HPA 根据 Pod CPU 使用率相对于 CPU Request 的比例进行扩缩容。

### 8.2 与 Prometheus 告警的区别

- HPA CPU 利用率通常反映所选 Pod 的平均利用率。
- `LLMApiHighCPU` 告警按 Pod 计算 CPU 使用量相对于 Request 的百分比。
- 因为统计范围和聚合方式不同，两者的百分比不必相同。

压力测试期间，Prometheus 单 Pod CPU 告警值曾达到约 `447.25%`，而 HPA 显示的平均 CPU 利用率是另一数值。这并不矛盾。

---

## 9. CPU 压力测试：完整告警与恢复闭环

> 测试已在一个 API Pod 上进行。压力进程运行约 360 秒后自动结束。测试期间可能造成短暂 CPU 竞争，因此不应在生产环境未经评估直接复现。

### 9.1 测试过程

在一个 API Pod 内启动 CPU 密集型循环，观察 CPU、HPA 和告警状态。

当时使用的压力进程大致为：

```bash
nohup python -c "while True: sum(i*i for i in range(10000))" \
  >/tmp/cpu-load.log 2>&1 &
```

容器内没有 `ps` 命令，因此通过 `kill -0` 检查进程是否仍存在。

### 9.2 观察到的变化

1. 被测试 Pod 的 CPU 使用量升高，最高接近 `998m`。
2. API CPU Limit 为 `1` core，因此该 Pod 已接近 CPU Limit。
3. HPA 从 3 个副本扩容到 6 个副本。
4. HPA CPU 利用率曾显示约 `167%/50%`，之后随负载分摊而变化。
5. Prometheus 中 `LLMApiHighCPU` 先进入 Pending，之后进入 Firing。
6. Alertmanager 将 warning 告警路由到 Webhook Receiver。
7. Webhook Receiver 日志记录了 Firing 通知。
8. 压力进程约 360 秒后自动结束。
9. CPU 使用量回落到低位。
10. HPA 自动缩容，最终回到 3 个副本。
11. Prometheus 告警最终变为 Inactive。
12. Webhook Receiver 日志记录了 Resolved 通知。

### 9.3 告警生命周期记录

曾观察到：

```text
fingerprint: 7dbcdf497ae9bb62
startsAt: 2026-12-27T03:04:21.057Z
endsAt:   2026-12-27T03:08:21.057Z
```

时间为 UTC。`endsAt` 表示告警结束时间，不代表通知实际抵达接收器的时间。

### 9.4 闭环结论

本次测试验证了以下链路：

```text
CPU 负载升高
    |
    v
Prometheus 采集指标
    |
    v
告警规则 Pending
    |
    v
告警规则 Firing
    |
    v
Alertmanager Warning 路由
    |
    v
Webhook Receiver 收到 Firing
    |
    v
压力进程结束，CPU 恢复
    |
    +----> HPA 自动缩容到 3 个副本
    |
    v
Prometheus 告警 Inactive
    |
    v
Webhook Receiver 收到 Resolved
```

这证明从指标采集、告警计算、告警路由、通知发送到恢复通知的流程已完整跑通。

---

## 10. 故障排查案例：localhost:9093 连接到了错误实例

### 10.1 现象

访问：

```bash
curl http://localhost:9093/api/v2/status
```

最初返回的 Alertmanager 版本是 `0.35.1`，配置中显示：

- Receiver：`default`、`api-recovery`
- `send_resolved: false`

但 Kubernetes 中实际运行的 Alertmanager 配置并不是这样。

### 10.2 排查本机端口占用

执行：

```bash
lsof -nP -iTCP:9093 -sTCP:LISTEN
```

发现本机 `9093` 端口被 Docker Desktop 相关进程占用。

再检查 kubectl port-forward：

```bash
ps aux | grep '[k]ubectl port-forward'
```

当时只看到 Grafana 和 Prometheus 的端口转发，没有 Alertmanager 的转发进程。

### 10.3 核对 Kubernetes Service

曾确认：

| Service | ClusterIP | Port |
|---|---|---:|
| alertmanager | `10.96.234.143` | `9093` |
| grafana | `10.96.170.200` | `3000` |
| prometheus | `10.96.46.212` | `9090` |
| webhook-receiver | `10.96.12.49` | `8080` |

### 10.4 直接检查 Pod 内的 Alertmanager

执行：

```bash
kubectl exec -n monitoring alertmanager-67f9454866-lmzlx -- \
  wget -qO- http://127.0.0.1:9093/api/v2/status
```

Pod 内返回版本 `0.28.1`，并且配置与 Kubernetes ConfigMap 一致，`send_resolved: true`。

由此确认：Kubernetes 中的 Alertmanager 本身配置正确，问题是本机 `localhost:9093` 指向了另一个进程，而不是 Kubernetes Pod。

### 10.5 建立正确的端口转发

先确保本地 `9093` 没有被其他程序占用，再执行：

```bash
kubectl port-forward -n monitoring svc/alertmanager 9093:9093
```

之后重新访问：

```bash
curl http://localhost:9093/api/v2/status
```

返回版本 `0.28.1` 和正确配置。

### 10.6 排障经验

- `localhost` 只表示本机，不保证连接到预期的 Kubernetes Service。
- 端口转发前先检查本地端口占用。
- 遇到配置不一致时，分别检查本机入口、Service、Pod 内部状态。
- 不要仅凭本机端口的返回结果，就判断 Kubernetes ConfigMap 没有生效。

### 10.7 另一个 API 路径误区

曾执行：

```bash
kubectl get --raw /api/v1/alerts
```

返回 NotFound 是预期现象：该路径是向 Kubernetes API Server 请求，并不是 Prometheus API。

Prometheus 告警 API 应访问 Prometheus 服务，例如本地端口转发建立后：

```bash
curl http://localhost:9091/api/v1/alerts
```

---

## 11. 最终验证清单

### 11.1 Kubernetes 资源

- [x] `llm-api` Deployment 最终为 3 个 Ready 副本
- [x] Redis Pod Running
- [x] Prometheus Pod Running
- [x] Grafana Pod Running
- [x] Alertmanager Pod Running
- [x] Webhook Receiver Pod Running
- [x] 测试结束后 API / Redis / 监控组件重启次数均为 0

### 11.2 监控与告警

- [x] Prometheus Targets 曾全部为 UP
- [x] Grafana 15 个 Panel 均确认有数据
- [x] Prometheus 3 条正式告警规则通过语法校验
- [x] Prometheus 已连接 Alertmanager
- [x] Warning 路由能够发送 Webhook
- [x] Webhook 收到 Firing
- [x] Webhook 收到 Resolved
- [x] 测试结束后 Prometheus 告警恢复为 Inactive

### 11.3 自动扩缩容

- [x] HPA 能够从 3 个副本扩容到 6 个副本
- [x] 压力解除后 HPA 能够自动缩容
- [x] 最终副本数恢复到 3

---

## 12. 本阶段学习总结

通过本次实战，掌握并验证了：

1. 使用 Kubernetes Service Discovery 让 Prometheus 自动发现 API Pods。
2. 使用 PromQL 查询 CPU、内存、请求和应用并发指标。
3. 使用 Grafana 将指标组织成可观察的 Dashboard。
4. 使用 Prometheus Rule 定义告警条件和持续时间。
5. 使用 Alertmanager 按严重级别路由告警。
6. 使用 Webhook Receiver 验证 Firing / Resolved 通知。
7. 使用 HPA 根据 CPU 指标自动扩缩容。
8. 通过 CPU 压力测试验证监控、告警、扩容和恢复闭环。
9. 通过检查本机端口、port-forward、Service 和 Pod 内部状态定位连接错实例问题。
10. 区分 Prometheus API 与 Kubernetes API，避免请求错误的 API 路径。

### 后续可以继续完善的方向

- 为 critical receiver 配置并验证独立通知渠道。
- 为 Webhook Receiver 增加认证、持久化和失败重试。
- 补充业务级健康检查与真实 LLM 请求指标。
- 为 Dashboard 增加告警状态、资源容量和 SLO 视图。
- 对 Prometheus / Grafana / Alertmanager 配置建立版本管理与变更验证流程。
- 在安全、可控的测试环境中补充 Pod 故障、节点故障和 Redis 故障演练。

---

## 附录：常用本地访问地址

| 服务 | 地址 |
|---|---|
| Prometheus | `http://localhost:9091` |
| Grafana | `http://localhost:3000` |
| Alertmanager | `http://localhost:9093` |

以上地址依赖对应的 `kubectl port-forward` 进程正在运行。
