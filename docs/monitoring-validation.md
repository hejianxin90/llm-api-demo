# LLM API 监控验证与故障排查

本文记录 `llm-api-demo` 项目监控、日志、Dashboard
和告警链路的验证方式，以及建设过程中遇到的典型问题。命令默认在仓库根目录执行。

## 1. 验证前提

当前 Kubernetes 集群为本地 kind 三节点集群，监控组件部署在 `monitoring`
命名空间，业务服务部署在 `llm-api` 命名空间。

先检查整体资源：

``` bash
kubectl get nodes
kubectl get pods -n monitoring -o wide
kubectl get svc -n monitoring
kubectl get pvc -n monitoring
kubectl get pods -n llm-api -o wide
```

重点确认：

-   三个节点状态为 Ready。
-   Prometheus、Grafana、Alertmanager、Loki、Webhook Receiver Pod 为
    Running/Ready。
-   Alloy DaemonSet 在三个节点上均有运行实例。
-   Prometheus、Grafana、Loki 的 PVC 处于 Bound。
-   `llm-api` Pod 正常运行。

不要为了排障而删除 PVC。当前 PVC 使用 local-path
存储，删除可能造成数据丢失。

## 2. Prometheus 验证

### 2.1 查看 Prometheus Targets

打开 Prometheus 页面（按当前端口转发方式访问，常见地址为
`http://localhost:9090`），进入 Status → Targets。

确认以下 job 的目标状态：

-   `llm-api`
-   `kubelet-cadvisor`
-   `coredns`

也可通过 Prometheus UI 的 Graph 页面执行 PromQL。

### 2.2 常用 PromQL

检查 API scrape 状态：

``` promql
up{job="llm-api"}
```

检查所有 API Pod CPU 使用：

``` promql
sum by (pod) (
  rate(container_cpu_usage_seconds_total{
    namespace="llm-api",
    container="api",
    cpu="total"
  }[5m])
)
```

检查 API 容器内存：

``` promql
container_memory_working_set_bytes{
  namespace="llm-api",
  container="api"
}
```

检查 Kubernetes 节点 CPU：

``` promql
sum by (instance) (
  rate(node_cpu_seconds_total{mode!="idle"}[5m])
)
```

若某个指标无数据，先确认 Prometheus
Targets、指标是否由当前采集目标暴露、标签是否匹配，再调整查询；不要直接将无数据解释为数值为零。

### 2.3 查看规则状态

在 Prometheus 页面进入 Alerts，确认规则已加载：

-   `LLMApiPodDown`
-   `LLMApiHighCPU`
-   `LLMApiHighMemory`

也可以检查规则文件挂载和 Prometheus 日志：

``` bash
kubectl get configmap prometheus-alert-rules -n monitoring
kubectl logs -n monitoring deployment/prometheus --since=10m
```

Prometheus 的 rule_files 使用 `/etc/prometheus/rules/*.yml`，ConfigMap
data key 为 `api-alerts.yml`。仓库源文件名 `api-alerts.yaml` 与挂载后的
key 不同，排查时应检查实际挂载文件名。

## 3. Grafana 指标 Dashboard 验证

本机 Grafana 地址：

``` text
http://localhost:3000
```

项目中有两个不同 Dashboard：

  名称                 UID         数据类型
  -------------------- ----------- -----------------
  LLM API Monitoring   `ad85f5z`   Prometheus 指标
  LLM API Logs         `ad6xn8v`   Loki 日志

打开 Dashboard 后检查：

-   数据源是否可用。
-   时间范围是否覆盖数据产生时间。
-   面板查询的 label/filter 是否与实际指标或日志标签一致。
-   统计面板无数据时是否按设计显示 0。
-   日志明细无数据时是否显示 No data。

Dashboard JSON 的语法检查命令：

``` bash
python -m json.tool LLM_API_Logs_dashboard_fixed.json > /dev/null \
  && echo "Dashboard JSON syntax: OK" \
  || echo "Dashboard JSON syntax: FAILED"
```

JSON 语法通过只代表文件格式有效，不代表 JSON 与 Grafana 当前 Dashboard
内容完全一致。导入前应核对 UID、数据源 UID、面板查询和变量。

## 4. Loki 与 Alloy 验证

### 4.1 检查 Alloy DaemonSet

``` bash
kubectl get daemonset -n monitoring
kubectl get pods -n monitoring -l app=alloy -o wide
```

确认三个节点均有 Alloy Pod，且 Pod Ready。

查看 Alloy 日志：

``` bash
kubectl logs -n monitoring daemonset/alloy --since=10m
```

如果 DaemonSet 名称或标签与当前部署不一致，先通过
`kubectl get daemonset,pods -n monitoring --show-labels`
确认实际资源名和标签，再执行日志查询。

### 4.2 检查 Loki

``` bash
kubectl get deployment loki -n monitoring
kubectl get svc loki -n monitoring
kubectl logs -n monitoring deployment/loki --since=10m
```

Loki readiness 接口为 `/ready`，HTTP 端口为 3100。

### 4.3 Grafana Explore 中查询日志流

选择 Loki 数据源，先执行：

``` logql
{namespace="llm-api"}
```

确认能看到来自 API Pod 的日志。当前常见标签包括：

-   `namespace`
-   `pod`
-   `container`
-   `node`
-   `app`
-   `cluster`
-   `service_name`

再按 Pod 筛选：

``` logql
{namespace="llm-api", app="llm-api"}
```

按容器筛选：

``` logql
{namespace="llm-api", container="api"}
```

### 4.4 Structured metadata 与日志正文

项目中曾观察到 `detected_level` 作为 Loki structured metadata
出现。它不是普通索引 label，因此不能将它直接写进 stream selector：

``` logql
# 不适用于 detected_level 为 structured metadata 的情况
{namespace="llm-api", detected_level="warn"}
```

应先用 stream selector 选择日志流，再使用 pipeline filter：

``` logql
{namespace="llm-api"} | detected_level="warn"
```

也可统计最近一小时 warning：

``` logql
sum by (detected_level) (
  count_over_time(
    {namespace="llm-api"} | detected_level="warn" [1h]
  )
)
```

日志正文可使用行过滤器：

``` logql
{namespace="llm-api"} |= " ERROR "
```

解析 logfmt 字段：

``` logql
{namespace="llm-api"} | logfmt
```

解析后可检查诸如 `session_id`、`_request_id`
等日志字段。具体字段是否存在取决于应用实际输出。

### 4.5 Error 日志查询与空结果

当前 Grafana 日志告警使用正文匹配：

``` logql
sum(count_over_time({namespace="llm-api"} |= " ERROR " [5m])) or vector(0)
```

其中：

-   `count_over_time(...[5m])` 统计最近 5 分钟内符合条件的日志行数。
-   `sum(...)` 汇总日志流计数。
-   `or vector(0)` 在左侧无结果时提供数值
    0，便于统计面板和告警条件处理空结果。

`or vector(0)`
适合数值统计，不适合日志明细查询。日志明细无匹配记录时应正常显示 No
data。

## 5. Prometheus → Alertmanager → Webhook 验证

### 5.1 检查 Alertmanager

``` bash
kubectl get pods -n monitoring
kubectl logs -n monitoring deployment/alertmanager --since=10m
```

在 Alertmanager UI 中检查告警是否到达、分组和路由是否符合预期。

当前 Alertmanager 配置按 `severity` 路由：

-   `critical` → `critical-receiver`
-   `warning` → `warning-receiver`

Webhook 当前配置在 `warning-receiver` 下，并启用
`send_resolved: true`。不要假设 critical receiver 也已经配置相同
webhook。

### 5.2 查看 Webhook Receiver

``` bash
kubectl logs -n monitoring deployment/webhook-receiver --since=10m
```

成功接收时可看到：

``` text
=== Webhook Received ===
{...告警 JSON payload...}
```

HTTP 访问日志应显示 POST 返回 200。

历史验证中，`AlertmanagerResolveTest` 和 `LLMApiHighCPU` 均成功发送过
firing 和 resolved
通知。它们是此前测试结果，不代表当前时刻有告警正在触发。

### 5.3 CPU 告警测试说明

项目曾在 API Pod 内运行 CPU 计算循环，观察容器 CPU 上升及 HPA/Prometheus
告警行为。测试时曾观察到单个 API Pod CPU 达到约 1000m，HPA CPU 指标约
167% / 50%。

此为历史实验观测。若重新进行压力测试，应先确认测试 Pod、CPU
requests、HPA 阈值和告警 `for`
时间，再运行负载。结束后停止压力进程，并观察 HPA 是否恢复。

不要将历史测试数据写成当前实时状态。

## 6. Grafana Loki Alert → Contact Point → Webhook 验证

### 6.1 规则配置摘要

Grafana-managed rule：

-   Rule：`LLMApiErrorLogDetected`
-   Folder：`LLM API Alerts`
-   Evaluation group：`llm-api-log-alerts`
-   Evaluation interval：1m
-   Pending period：1m
-   Contact point：`llm-api-webhook`
-   查询：

``` logql
sum(count_over_time({namespace="llm-api"} |= " ERROR " [5m])) or vector(0)
```

-   条件：`IS ABOVE 0`

### 6.2 Firing 验证

在 API 容器中产生一条包含 `ERROR` 的测试日志后：

1.  在 Grafana Explore 确认日志已进入 Loki。
2.  确认 LogQL 查询值大于 0。
3.  等待 evaluation interval 和 pending period。
4.  在 Grafana Alerting 中确认规则进入 Firing。
5.  查看 Webhook Receiver 日志，确认 payload 中 receiver 为
    `llm-api-webhook`、状态为 `firing`，HTTP POST 返回 200。

### 6.3 Resolved 验证

当前查询窗口为 `[5m]`。当测试日志离开最近 5 分钟窗口，查询值回到
0，规则满足恢复条件。

验证步骤：

1.  停止继续产生匹配日志。
2.  等待日志离开 5 分钟查询窗口。
3.  在 Grafana Alerting 中确认规则恢复为 Normal/Resolved。
4.  查看 Webhook Receiver，确认收到 `resolved` payload 和 HTTP 200。

此前已实际验证 firing 与 resolved 两种通知均送达 Receiver。历史测试
payload 的时间戳使用 UTC；与本机 UTC+8 时间显示可能相差 8 小时。

## 7. 常见问题与排查

### 7.1 日志正文是 ERROR，但 `detected_level` 查询不到

现象：

日志正文中包含 ERROR，但下面查询没有匹配结果：

``` logql
{namespace="llm-api"} | detected_level="error"
```

原因：

测试日志的 `detected_level` structured metadata 值为
`unknown`，虽然正文含有 ERROR，但 metadata 并不会自动根据正文内容变成
`error`。

排查方式：

``` logql
{namespace="llm-api"} |= " ERROR "
```

当前 Grafana 日志告警已采用正文匹配方式。若未来希望使用 `detected_level`
告警，应先确保应用日志解析或 Alloy pipeline 能可靠地产生正确的 level
metadata。

### 7.2 `detected_level` 不能放在 `{}` 标签选择器中

现象：

将 `detected_level` 放入 stream selector 后没有预期结果。

原因：

当前它是 structured metadata，不是索引 label。

正确方式：

``` logql
{namespace="llm-api"} | detected_level="warn"
```

### 7.3 日志时间显示相差 8 小时

现象：

Grafana 显示时间与容器日志时间不一致，相差约 8 小时。

原因：

Grafana 本地时区为 UTC+8，而部分日志正文或 webhook 时间戳采用 UTC。

处理方式：

先确认时间戳的时区和 Grafana Dashboard/Explore
的时区设置。不要仅凭显示差异判断日志采集延迟或时间错误。

### 7.4 Grafana Contact Point 测试成功，但告警没有通知

现象：

Contact Point 测试通知到达 Receiver，但实际告警触发时没有通知。

原因：

Contact Point 测试只验证通知目标可达，不代表某条 Alert Rule 已选择该
Contact Point，也不代表 Notification Policy 已匹配该规则。

排查：

1.  打开 `LLMApiErrorLogDetected` 规则。
2.  检查 Contact point 是否选择 `llm-api-webhook`。
3.  检查规则是否进入 Firing。
4.  检查 Notification policy 和 contact point 使用情况。
5.  查看 Webhook Receiver 日志。

此前的 Grafana 测试通知 payload 曾显示 receiver 为
`test`；真正的日志告警 payload 显示 receiver 为
`llm-api-webhook`。应以实际规则触发时的 payload 为准。

### 7.5 统计面板无数据时显示 0，日志面板显示 No data

统计查询可使用：

``` logql
sum(count_over_time({namespace="llm-api"} |= " ERROR " [$__range])) or vector(0)
```

无匹配日志的明细面板应显示 No
data。不要为了让明细面板有内容而伪造日志行。

### 7.6 本机端口 9093 已被占用

现象：

尝试建立 Alertmanager port-forward 时提示本机 `9093` 端口已被占用。

原因：

本机可能已经有另一个 port-forward 进程监听该端口。

处理：

``` bash
lsof -nP -iTCP:9093 -sTCP:LISTEN
```

确认进程属于哪个端口转发后，再决定是否结束对应进程。也可以改用其他本机端口，例如：

``` bash
kubectl port-forward -n monitoring svc/alertmanager 19093:9093
```

之后通过 `http://localhost:19093` 访问。不要误杀无关进程。

### 7.7 Webhook Receiver 没有收到通知

按链路逐段检查：

``` bash
kubectl get pods -n monitoring
kubectl get svc webhook-receiver -n monitoring
kubectl logs -n monitoring deployment/webhook-receiver --since=10m
kubectl logs -n monitoring deployment/alertmanager --since=10m
```

再区分通知来源：

-   Prometheus 告警：检查 Prometheus Alerts、Alertmanager 路由和
    receiver。
-   Grafana-managed 告警：检查 Grafana Rule 状态、Contact Point 和
    Notification policy。

两条链路独立，不能只检查 Alertmanager 来排查 Grafana-managed 告警。

### 7.8 Alloy 有 Pod，但 Loki 没有日志

检查顺序：

1.  Alloy DaemonSet 是否覆盖所有节点。
2.  Alloy Pod 是否 Ready。
3.  Alloy 日志中是否有 Kubernetes API 权限或日志读取错误。
4.  ServiceAccount/ClusterRole 是否包含所需 Pods、Namespaces、Nodes 和
    `pods/log` 权限。
5.  Alloy 配置中的 Loki push URL 是否正确。
6.  Loki Service 和 Loki Pod 是否健康。
7.  Explore 查询的 namespace、app、pod 等标签是否与实际日志流一致。

可查看：

``` bash
kubectl get daemonset,pods -n monitoring -o wide
kubectl logs -n monitoring daemonset/alloy --since=10m
kubectl logs -n monitoring deployment/loki --since=10m
kubectl get svc loki -n monitoring
```

### 7.9 Prometheus 没有采集到 API 指标

检查顺序：

1.  API Pod 是否 Ready。
2.  Pod 是否具有 service discovery 选择器要求的标签。
3.  Pod 是否暴露名为 `http` 的端口。
4.  Prometheus RBAC 是否允许读取 Pod 等发现资源。
5.  Prometheus Targets 中对应 target 是否为 UP。
6.  查询的 metric name 和 labels 是否真实存在。

常用命令：

``` bash
kubectl get pods -n llm-api --show-labels
kubectl get pods -n llm-api -o yaml
kubectl logs -n monitoring deployment/prometheus --since=10m
```

## 8. 安全与数据保护提醒

-   不要把 `.env`、Kubernetes Secret 内容、Webhook token、API Key
    或密码写入文档。
-   不要将 Secret 文件加入 Git。
-   不要为清理测试环境而随意删除
    `prometheus-data`、`grafana-data`、`loki-data` PVC。
-   修改监控配置后，先检查 YAML 语法、ConfigMap key、挂载路径和 Pod
    rollout 状态。
-   Git 暂存时显式指定文件或目录，不要用 `git add .`
    将未知文件或敏感文件一并加入。

## 9. 验证完成标准

一次完整验证至少应满足：

-   [ ] monitoring 组件 Pod 正常运行。
-   [ ] Alloy 在三个节点均运行。
-   [ ] Prometheus Targets 正常。
-   [ ] Grafana 能查询 Prometheus 指标。
-   [ ] Grafana Explore 能查询 Loki 日志。
-   [ ] LogQL 能按 namespace、app、container 等标签过滤。
-   [ ] Structured metadata 与正文过滤方式使用正确。
-   [ ] `LLMApiErrorLogDetected` 能触发 Firing。
-   [ ] Grafana Contact Point 能将 firing 通知发送到 Webhook Receiver。
-   [ ] 日志离开查询窗口后规则能 Resolved。
-   [ ] Webhook Receiver 能收到 resolved 通知。
-   [ ] 关键 PVC 保持 Bound，未被误删。

## 10. 关联文档

-   [`monitoring-observability.md`](monitoring-observability.md)：监控组件架构、职责、部署配置与数据流。
