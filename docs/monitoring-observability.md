# LLM API 监控与可观测性架构

## 1. 项目目标

本文记录 `llm-api-demo` 学习项目中的 Kubernetes
监控与可观测性建设，包括指标监控、日志采集、可视化、告警通知和持久化存储。

当前环境为本地 kind Kubernetes 集群，包含三个节点：

-   `desktop-control-plane`
-   `desktop-worker`
-   `desktop-worker2`

主要命名空间：

-   `llm-api`：LLM API 服务及 Redis。
-   `monitoring`：Prometheus、Grafana、Alertmanager、Loki、Grafana Alloy
    和 Webhook Receiver。

本项目的重点是理解组件职责、数据流和故障排查方法。当前部署是学习环境，不等同于生产级高可用架构。

## 2. 总体架构

### 2.1 指标监控链路

``` text
LLM API Pods / Kubernetes Metrics
             |
             v
        Prometheus
             |
       PromQL / Rules
             |
             v
        Alertmanager
             |
             v
      Webhook Receiver
```

Prometheus 负责采集和存储时序指标，并根据规则计算告警状态。Alertmanager
接收 Prometheus 告警，负责分组、路由和通知。Webhook Receiver
用于接收并打印通知 payload，便于学习和验证。

### 2.2 日志采集与告警链路

``` text
Kubernetes Pod stdout/stderr
             |
             v
       Grafana Alloy
             |
             v
            Loki
             |
       Grafana Explore
             |
       Grafana Alerting
             |
       Contact Point
             |
             v
      Webhook Receiver
```

Alloy 在每个 Kubernetes 节点上运行，发现本节点 Pod
并读取容器日志，再将日志推送到 Loki。Grafana 使用 Loki
数据源查询日志，也可基于 LogQL 创建 Grafana-managed 告警规则。

当前项目存在两条独立告警链路：

1.  Prometheus → Alertmanager → Webhook Receiver。
2.  Alloy → Loki → Grafana Alerting → Contact Point → Webhook Receiver。

Grafana-managed 日志告警直接通过 Grafana Contact Point 发送，不需要经过
Alertmanager。不要将两条链路混为一谈。

## 3. 组件职责

  -----------------------------------------------------------------------
  组件                                主要职责
  ----------------------------------- -----------------------------------
  Prometheus                          采集、存储指标，执行 PromQL
                                      和告警规则

  Grafana                             指标和日志可视化，Explore
                                      查询，Grafana-managed Alerting

  Alertmanager                        接收 Prometheus
                                      告警，分组、路由和通知

  Webhook Receiver                    接收 HTTP webhook，输出
                                      payload，供实验验证

  Loki                                聚合、索引标签并存储日志流

  Grafana Alloy                       发现 Kubernetes
                                      Pod、采集容器日志并写入 Loki

  Metrics Server                      提供 Kubernetes
                                      CPU、内存资源指标，供 `kubectl top`
                                      和 HPA 使用
  -----------------------------------------------------------------------

## 4. Kubernetes 资源组织

监控组件部署在 `monitoring` 命名空间，业务服务部署在 `llm-api`
命名空间。

常用检查命令：

``` bash
kubectl get pods -n monitoring -o wide
kubectl get svc -n monitoring
kubectl get pvc -n monitoring
kubectl get pods -n llm-api -o wide
kubectl get svc -n llm-api
```

当前主要 Service：

  Service                     端口 用途
  ------------------ ------------- ------------------------------
  Prometheus                  9090 指标查询和规则状态
  Grafana                     3000 Dashboard、Explore、Alerting
  Alertmanager                9093 Prometheus 告警路由
  Loki                 3100 / 9096 日志 HTTP API / gRPC
  Alloy                      12345 Alloy HTTP 界面/服务端口
  Webhook Receiver            8080 接收告警通知

集群内访问 Loki 使用：

``` text
http://loki.monitoring.svc.cluster.local:3100
```

Webhook Receiver 的集群内 URL：

``` text
http://webhook-receiver.monitoring.svc.cluster.local:8080/
```

本机 Grafana 地址：

``` text
http://localhost:3000
```

本机地址依赖当前端口转发或本地访问配置；不要将 `localhost` 当成
Kubernetes Pod 内其他服务的地址。

## 5. Prometheus 配置与部署

### 5.1 采集配置

Prometheus 全局配置采用：

-   `scrape_interval: 15s`
-   `evaluation_interval: 15s`

配置通过 ConfigMap 提供，规则文件通过独立 ConfigMap 挂载。

当前 scrape jobs 包括：

-   `llm-api`：通过 Kubernetes Pod service discovery 发现 `llm-api`
    命名空间中标签为 `app=llm-api`、Ready 的 Pod，并抓取名为 `http`
    的端口。
-   `kubelet-cadvisor`：通过 Kubernetes Node service discovery 和 API
    Server proxy 抓取 kubelet/cAdvisor 指标，使用 ServiceAccount token。
-   `coredns`：通过 Pod service discovery 发现 `kube-system` 中带
    `k8s-app=kube-dns` 标签且暴露 `metrics` 端口的 Pod。

Prometheus 通过 RBAC 获取 Pod、Service、Endpoints、Namespace、Node
等发现所需资源，并允许访问 `nodes/proxy`。

### 5.2 部署要点

当前 Prometheus Deployment 的主要配置：

-   镜像：`prom/prometheus:v3.17.0`
-   副本数：1
-   更新策略：`Recreate`
-   数据保留：7 天
-   启用 lifecycle API
-   CPU requests：100m，limits：500m
-   Memory requests：256Mi，limits：512Mi
-   配置目录：`/etc/prometheus`
-   规则目录：`/etc/prometheus/rules`
-   数据目录：`/prometheus`
-   数据卷：PVC `prometheus-data`
-   使用 ServiceAccount：`prometheus`

Prometheus 规则文件 glob 为：

``` yaml
rule_files:
  - /etc/prometheus/rules/*.yml
```

规则 ConfigMap 的 key 是 `api-alerts.yml`，所以挂载后的文件名与 `*.yml`
匹配。仓库中的源 manifest 文件名是
`k8s/monitoring/rules/api-alerts.yaml`；这是 Kubernetes YAML 文件名与
ConfigMap data key 不同的情况。

### 5.3 当前告警规则

规则 ConfigMap `prometheus-alert-rules` 中包含：

-   `LLMApiPodDown`：当 `up{job="llm-api"} == 0` 持续 30 秒时触发，级别
    `critical`。
-   `LLMApiHighCPU`：按 Pod 汇总容器 CPU 使用率，与 0.2 CPU request
    基准比较，超过 80% 持续 5 分钟时触发，级别 `warning`。
-   `LLMApiHighMemory`：容器 working set memory 与 768 MiB
    基准比较，超过 80% 持续 5 分钟时触发，级别 `warning`。

注意：CPU 和内存规则中的基准值来自当前实验配置。若 Deployment 的
requests/limits 调整，应同步检查告警表达式，避免阈值与实际资源配置脱节。

## 6. Grafana 指标可视化

Grafana 使用持久化 PVC `grafana-data`，数据目录为
`/var/lib/grafana`。当前部署的主要配置：

-   镜像：`grafana/grafana:12.3.1`
-   副本数：1
-   更新策略：`Recreate`
-   CPU requests：100m，limits：500m
-   Memory requests：128Mi，limits：512Mi
-   `fsGroup: 472`
-   管理员凭据通过 Kubernetes Secret 注入，不应将 Secret 内容写入文档或
    Git。
-   数据源通过 ConfigMap provisioning 配置。

项目中有两个不同的 Dashboard：

  -----------------------------------------------------------------------
  Dashboard               UID                     用途
  ----------------------- ----------------------- -----------------------
  LLM API Monitoring      `ad85f5z`               原有指标监控
                                                  Dashboard，包含
                                                  API/资源指标面板

  LLM API Logs            `ad6xn8v`               Loki 日志监控 Dashboard
  -----------------------------------------------------------------------

两个 Dashboard 不能混为同一个。`LLM_API_Logs_dashboard_fixed.json`
已通过 JSON 语法检查，但语法通过不代表导出文件与 Grafana 当前 Dashboard
内容已逐项核对一致。

## 7. Loki 日志存储

### 7.1 部署配置

当前 Loki 部署在 `monitoring` 命名空间：

-   镜像：`grafana/loki:3.6.3`
-   Deployment：`loki`
-   副本数：1
-   HTTP 端口：3100
-   gRPC 端口：9096
-   配置文件：`/etc/loki/loki.yaml`
-   数据目录：`/loki`
-   PVC：`loki-data`
-   CPU requests：100m，limits：1 CPU
-   Memory requests：256Mi，limits：1Gi
-   readiness/liveness 使用 `/ready`

Loki Service 为 `loki`，暴露 3100 和 9096。

### 7.2 Loki 配置要点

当前配置的关键点：

-   `auth_enabled: false`：学习集群内未启用多租户认证。
-   HTTP 监听端口 3100，gRPC 端口 9096。
-   `path_prefix: /loki`。
-   `replication_factor: 1`，ring 使用内存 KV store。
-   filesystem object store，chunks 存储于 `/loki/chunks`。
-   schema 使用 TSDB、`schema: v13`、24 小时 index period。
-   `allow_structured_metadata: true`。
-   关闭 analytics reporting。

当前 Loki
是单副本、单实例本地文件存储，适合本地学习，不具备生产级高可用、跨节点容灾或对象存储能力。

## 8. Grafana Alloy 日志采集

### 8.1 DaemonSet 设计

Alloy 以 DaemonSet 方式部署，目标是每个 Kubernetes
节点运行一个采集实例。当前集群三个节点均有 Alloy Pod Running。

主要配置：

-   镜像：`grafana/alloy:v1.12.2`
-   Namespace：`monitoring`
-   ServiceAccount：`alloy`
-   容忍 control-plane 的 `NoSchedule` taint
-   通过 `spec.nodeName` 注入 `HOSTNAME`
-   配置挂载到 `/etc/alloy`
-   Alloy 状态目录 `/var/lib/alloy/data`
-   readiness：`/-/ready`
-   liveness：`/-/healthy`
-   CPU requests 100m、limits 500m
-   Memory requests 128Mi、limits 512Mi
-   当前状态目录使用 `emptyDir`

Alloy RBAC 允许读取 Kubernetes Pods、Namespaces、Nodes，以及 `pods/log`
的 get/list/watch。不要授予超出日志发现与读取需要的权限。

### 8.2 Alloy 配置处理流程

当前配置的处理流程：

1.  `discovery.kubernetes "pods"` 使用 Pod discovery 发现 Pod。
2.  selector 使用 `spec.nodeName` 限制为当前节点。
3.  `discovery.relabel "pod_logs"` 将 Kubernetes 元数据映射为 Loki
    labels。
4.  `loki.source.kubernetes "pods"` 读取容器日志。
5.  `loki.write "default"` 将日志推送到 Loki。

主要标签：

  Kubernetes 元数据   Loki label
  ------------------- ------------------------
  namespace           `namespace`
  Pod name            `pod`
  Container name      `container`
  Node name           `node`
  `app` Pod label     `app`
  固定值              `cluster=llm-api-demo`

写入端点：

``` text
http://loki.monitoring.svc.cluster.local:3100/loki/api/v1/push
```

已验证日志流中可以看到
`app=llm-api`、`cluster=llm-api-demo`、`container=api`、`namespace=llm-api`、`pod`、`node`、`service_name=llm-api`
等标签。

### 8.3 日志状态目录说明

当前 Alloy 状态目录使用 `emptyDir`。Pod
重建后状态可能丢失，在某些情况下可能重新读取近期日志或产生重复日志。对本地学习环境可以接受；生产部署应评估持久化状态、日志读取位置和重复采集风险。

## 9. Alertmanager 与 Webhook Receiver

### 9.1 Alertmanager 路由

当前 Alertmanager 配置：

-   `resolve_timeout: 5m`
-   默认 receiver：`default-receiver`
-   `group_by`：`alertname`、`namespace`
-   默认 `group_wait: 30s`
-   默认 `group_interval: 5m`
-   默认 `repeat_interval: 4h`
-   `severity="critical"` 路由到 `critical-receiver`
-   `severity="warning"` 路由到 `warning-receiver`
-   `warning-receiver` 配置 Webhook Receiver，并设置
    `send_resolved: true`

当前配置中 webhook 绑定在 warning receiver 下。因此不要假设 critical
告警也会发送到同一个 webhook；若要通知 critical 告警，需要显式配置对应
receiver 的通知集成。

### 9.2 Webhook Receiver

Webhook Receiver 是本项目用于实验的轻量 HTTP 服务：

-   监听 `0.0.0.0:8080`
-   接收 POST 请求
-   读取请求 body 并打印
-   返回 HTTP 200 和 `ok`

它用于观察通知
payload，不具备消息队列、身份认证、持久化、重试管理或生产级安全能力。不要将其当作生产通知服务。

### 9.3 Grafana Contact Point

Grafana 中创建了 Contact Point：

-   名称：`llm-api-webhook`
-   类型：Webhook
-   URL：`http://webhook-receiver.monitoring.svc.cluster.local:8080/`

该 Contact Point 已通过测试通知验证能够到达 Receiver。测试通知的
receiver 可能显示为 `test`；这只验证 Grafana
测试通知功能，不代表某条告警规则已使用该 Contact Point。

## 10. Grafana Loki 日志 Dashboard 与告警

### 10.1 LLM API Logs Dashboard

Dashboard：

-   名称：`LLM API Logs`
-   UID：`ad6xn8v`
-   数据源：Loki
-   默认时间范围：最近 1 小时
-   自动刷新：1 分钟

Dashboard 包含 5 个 Row、12 个 Panel：

1.  Log Overview：Total Logs、Warning Logs、Error Logs、Log Volume。
2.  Log Levels：Logs by Level、Warning & Error Distribution。
3.  Application Logs：API Application Logs、API Error Details。
4.  Kubernetes Logs：Logs by Pod、Logs by Container。
5.  Request Troubleshooting：Request ID Search、Session ID Search。

统计类面板希望无数据时显示 0；日志明细类面板无日志时显示 No
data。统计查询可用 `or vector(0)`
处理空结果。不要对日志明细查询使用这种方式制造一条虚构日志。

### 10.2 Grafana-managed 日志告警

当前已创建 Grafana-managed alert rule：

-   Rule name：`LLMApiErrorLogDetected`
-   Folder：`LLM API Alerts`
-   Evaluation group：`llm-api-log-alerts`
-   Evaluation interval：1m
-   Pending period：1m
-   Keep firing for：0
-   Contact point：`llm-api-webhook`
-   Summary：`LLM API detected an ERROR log`

Description：

``` text
An ERROR-level log was detected in namespace llm-api. Check Grafana Explore and the LLM API Logs dashboard for details.
```

当前实际使用的查询为正文匹配：

``` logql
sum(count_over_time({namespace="llm-api"} |= " ERROR " [5m])) or vector(0)
```

条件为 `IS ABOVE 0`。

这里匹配的是日志正文中包含 `ERROR` 的记录，并不依赖 `detected_level`
structured metadata。

已验证该规则能够进入 Firing，并通过 `llm-api-webhook` Contact Point
将通知发送到 Webhook Receiver；随后在日志离开 5 分钟查询窗口后规则恢复为
Resolved，Receiver 也收到了 resolved 通知。

## 11. Metrics Server、HPA 与资源压力测试

Metrics Server 提供 Kubernetes CPU/内存资源指标。部署后可使用：

``` bash
kubectl top nodes
kubectl top pods -n llm-api
```

当前 `llm-api` HPA：

-   min replicas：3
-   max replicas：6
-   CPU target：50%
-   指标按 Pod CPU request 百分比计算

历史压力测试中，曾在一个 API Pod 内运行 CPU 计算循环，使该 Pod CPU
使用率升至约 1000m，HPA 观察到 CPU 利用率约 167% /
50%，并进入扩容评估过程。该结果是当时测试环境的历史观测，不代表当前集群实时状态。

测试结束后应停止压力进程，并确认 Deployment/HPA
副本数回到预期范围。不要为了测试而删除 PVC 或监控数据目录。

## 12. 持久化与存储

当前关键 PVC：

  PVC                   容量 用途
  ------------------- ------ -----------------
  `prometheus-data`      5Gi Prometheus TSDB
  `grafana-data`         2Gi Grafana 数据
  `loki-data`            5Gi Loki 日志数据

StorageClass `standard` 使用 local-path provisioner，reclaimPolicy 为
`Delete`。数据存储依赖本地 kind 节点环境。

**重要：不要随意删除这些 PVC。** 删除 PVC/PV 可能导致 Prometheus
历史指标、Grafana 数据和 Loki 日志丢失。学习环境中删除 Deployment 与删除
PVC 是两种不同操作，维护时应明确区分。

## 13. 生产化差距与限制

当前实现适合学习 Kubernetes 可观测性，生产化前至少需要评估：

-   Prometheus、Grafana、Loki、Alertmanager 的高可用和故障恢复。
-   Loki 对象存储、容量规划、保留策略和备份。
-   Prometheus TSDB 备份、保留策略和远程存储。
-   Alloy 状态持久化、日志丢失/重复、权限最小化。
-   Webhook Receiver 的认证、TLS、可靠投递、限流和审计。
-   Grafana/Prometheus/Alertmanager 的访问控制和凭据管理。
-   告警分级、静默、抑制、通知升级和告警噪声治理。
-   资源 requests/limits、HPA 指标和告警阈值之间的一致性。
-   Kubernetes Secret 与 `.env` 等敏感配置不得提交到 Git。

## 14. 仓库目录建议

与本次可观测性建设相关的主要目录：

``` text
k8s/
└── monitoring/
    ├── alloy/
    │   ├── alloy-config.yaml
    │   ├── alloy-daemonset.yaml
    │   ├── alloy-rbac.yaml
    │   └── alloy-service.yaml
    ├── loki/
    │   ├── loki-config.yaml
    │   ├── loki-deployment.yaml
    │   ├── loki-pvc.yaml
    │   └── loki-service.yaml
    └── rules/
        └── api-alerts.yaml

docs/
├── monitoring-observability.md
└── monitoring-validation.md
```

具体目录以仓库实际文件为准。Dashboard JSON 导出文件可单独放在
`k8s/monitoring/grafana/` 或 `dashboards/`，并在文档中注明 UID
和数据源依赖。

## 15. 总结

本项目已经建立指标和日志两条可观测性链路：

-   Prometheus 负责指标采集、PromQL 查询和规则评估。
-   Alertmanager 负责 Prometheus 告警分组与路由。
-   Alloy 负责 Kubernetes 容器日志采集。
-   Loki 负责日志存储和 LogQL 查询。
-   Grafana 负责指标/日志可视化和 Grafana-managed 日志告警。
-   Webhook Receiver 用于验证通知链路。

后续验证与故障排查步骤见
[`monitoring-validation.md`](monitoring-validation.md)。
