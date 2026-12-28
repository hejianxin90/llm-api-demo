# Alertmanager Grouping、Inhibition 与 Silence 实验记录

> 项目：`llm-api-demo`  
> 实验环境：Kubernetes / kind，namespace：`monitoring`  
> Alertmanager：`0.28.1`  
> 记录日期：2026-12-28

## 1. 实验目标

通过实际配置和 Alertmanager HTTP API，理解并验证以下告警管理机制：

- **Grouping（分组）**：将具有相同分组标签的告警合并为通知组。
- **Routing（路由）**：根据告警标签将通知发送到不同 Receiver。
- **Inhibition（抑制）**：当满足条件的源告警存在时，抑制关联目标告警的通知。
- **Silence（静默）**：人工创建带有匹配条件和有效期的静默规则，暂时抑制匹配告警的通知。

本次 Inhibition 和 Silence 的匹配验证使用 Alertmanager API 注入模拟告警，不会触发真实 Prometheus 告警规则，也不代表已经验证 Prometheus 到 Alertmanager 的完整真实告警触发链路。

## 2. 当前配置概览

配置文件：

```text
k8s/monitoring/alertmanager-config.yaml
```

ConfigMap：

```text
alertmanager-config
```

当前配置的核心内容：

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

inhibit_rules:
  - source_matchers:
      - alertname="LLMApiPodDown"
      - severity="critical"
    target_matchers:
      - alertname=~"LLMApiHighCPU|LLMApiHighMemory"
      - severity="warning"
    equal:
      - namespace
      - pod

receivers:
  - name: default-receiver
  - name: critical-receiver
  - name: warning-receiver
    webhook_configs:
      - url: http://webhook-receiver.monitoring.svc.cluster.local:8080/
        send_resolved: true
```

### 2.1 Grouping 配置说明

根路由的 `group_by` 是：

```yaml
group_by:
  - alertname
  - namespace
```

这意味着具有相同 `alertname` 和 `namespace` 的告警会进入同一个通知组。当前没有把 `pod` 加入 `group_by`，因此同一告警类型、同一 namespace 下不同 Pod 的告警可能被合并到一个通知组中。

### 2.2 Routing 配置说明

- `severity="critical"` 路由到 `critical-receiver`。
- `severity="warning"` 路由到 `warning-receiver`。
- 当前 Webhook 配置在 `warning-receiver` 下。
- `critical-receiver` 当前没有配置该 Webhook，因此不能期待 Critical 告警通过这条 Webhook 链路发送。

### 2.3 Inhibition 配置说明

源告警必须同时满足：

```yaml
source_matchers:
  - alertname="LLMApiPodDown"
  - severity="critical"
```

目标告警必须同时满足：

```yaml
target_matchers:
  - alertname=~"LLMApiHighCPU|LLMApiHighMemory"
  - severity="warning"
```

并且源告警与目标告警的以下标签值必须相等：

```yaml
equal:
  - namespace
  - pod
```

因此，同一 namespace、同一 Pod 的 `LLMApiPodDown` Critical 告警可以抑制对应的 CPU 或 Memory Warning；不同 Pod 不会因为这条规则而互相抑制。

## 3. Inhibition 实验

### 3.1 为什么使用 Alertmanager API 注入模拟告警

当前 kind 集群使用 `kindnet`。本次实验不依赖 NetworkPolicy 制造抓取失败，而是直接向 Alertmanager API 注入模拟告警，隔离验证 Inhibition 匹配逻辑。

这种方式验证的是 **Alertmanager 的抑制规则**，不是 Prometheus 真实规则触发和发送告警的完整链路。

确保本地 Alertmanager 端口转发可用：

```bash
kubectl port-forward -n monitoring svc/alertmanager 9093:9093
```

### 3.2 注入同 Pod 的源告警和目标告警

示例中，源告警和目标告警使用相同的 `namespace`、`pod`：

```bash
python - <<'PY' | curl -sS -X POST \
  http://127.0.0.1:9093/api/v2/alerts \
  -H 'Content-Type: application/json' \
  --data-binary @-
import json
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)

alerts = [
    {
        "labels": {
            "alertname": "LLMApiPodDown",
            "severity": "critical",
            "namespace": "llm-api",
            "pod": "inhibition-test-pod"
        },
        "startsAt": now.isoformat(),
        "endsAt": (now + timedelta(minutes=5)).isoformat(),
        "generatorURL": "http://localhost/inhibition-test"
    },
    {
        "labels": {
            "alertname": "LLMApiHighCPU",
            "severity": "warning",
            "namespace": "llm-api",
            "pod": "inhibition-test-pod"
        },
        "startsAt": now.isoformat(),
        "endsAt": (now + timedelta(minutes=5)).isoformat(),
        "generatorURL": "http://localhost/inhibition-test"
    }
]

print(json.dumps(alerts))
PY
```

查询结果中，目标告警状态为：

```json
{
  "state": "suppressed",
  "inhibitedBy": ["<source-alert-fingerprint>"]
}
```

源告警保持 active，目标告警被源告警抑制。

### 3.3 验证不同 Pod 不会被抑制

再注入一个 `pod` 不同的 Warning：

```json
{
  "alertname": "LLMApiHighCPU",
  "severity": "warning",
  "namespace": "llm-api",
  "pod": "another-test-pod"
}
```

实际验证结果：

- `inhibition-test-pod` 的 CPU Warning：`suppressed`，`inhibitedBy` 包含源告警 fingerprint。
- `another-test-pod` 的 CPU Warning：`active`，`inhibitedBy` 为空数组。

这证明 `equal: [namespace, pod]` 按 Pod 隔离抑制关系。

### 3.4 清理模拟告警

Alertmanager 的 `/api/v2/alerts` 不支持通过 `DELETE` 删除告警。实验中曾尝试 DELETE，得到：

```text
405 method DELETE is not allowed, but [POST,GET] are
```

正确做法是向相同告警标签重新 POST 一个已经过期的告警（`endsAt` 在过去），使其过期。

以下脚本用于清理本实验的三条模拟告警：

```bash
python - <<'PY' | curl -sS -X POST \
  http://127.0.0.1:9093/api/v2/alerts \
  -H 'Content-Type: application/json' \
  --data-binary @-
import json
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)
expired = (now - timedelta(minutes=1)).isoformat()

alerts = [
    {
        "labels": {
            "alertname": "LLMApiPodDown",
            "severity": "critical",
            "namespace": "llm-api",
            "pod": "inhibition-test-pod"
        },
        "startsAt": (now - timedelta(minutes=10)).isoformat(),
        "endsAt": expired,
        "generatorURL": "http://localhost/inhibition-test"
    },
    {
        "labels": {
            "alertname": "LLMApiHighCPU",
            "severity": "warning",
            "namespace": "llm-api",
            "pod": "inhibition-test-pod"
        },
        "startsAt": (now - timedelta(minutes=10)).isoformat(),
        "endsAt": expired,
        "generatorURL": "http://localhost/inhibition-test"
    },
    {
        "labels": {
            "alertname": "LLMApiHighCPU",
            "severity": "warning",
            "namespace": "llm-api",
            "pod": "another-test-pod"
        },
        "startsAt": (now - timedelta(minutes=10)).isoformat(),
        "endsAt": expired,
        "generatorURL": "http://localhost/inhibition-test"
    }
]

print(json.dumps(alerts))
PY
```

验证清理结果：

```bash
sleep 3
curl -s http://127.0.0.1:9093/api/v2/alerts \
  | python -c '
import json, sys
alerts = json.load(sys.stdin)
tests = [
    a for a in alerts
    if a.get("labels", {}).get("pod") in (
        "inhibition-test-pod",
        "another-test-pod"
    )
]
print("Remaining test alerts:", len(tests))
'
```

本次实际结果：

```text
Remaining test alerts: 0
```

## 4. Silence 实验

### 4.1 Silence 的作用

Silence 是人为创建的静默规则。它包含：

- 一组标签匹配条件（Matchers）。
- 生效时间 `startsAt`。
- 结束时间 `endsAt`。
- 创建者 `createdBy`。
- 备注 `comment`。

Silence 不会停止 Prometheus 规则计算，不会删除告警，也不会把告警规则改成 Normal。它只会抑制匹配告警的通知。Silence 到期或被删除后，仍处于 firing 状态的告警可以恢复通知。

### 4.2 创建一个 5 分钟的 Silence

本次实验目标：

| 标签 | 匹配值 |
|---|---|
| `alertname` | `LLMApiHighCPU` |
| `namespace` | `llm-api` |
| `pod` | `silence-test-pod` |

三个 Matcher 都是精确匹配，并且必须同时满足（AND）。

创建命令：

```bash
python - <<'PY' | curl -sS -X POST \
  http://127.0.0.1:9093/api/v2/silences \
  -H 'Content-Type: application/json' \
  --data-binary @-
import json
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)

silence = {
    "matchers": [
        {
            "name": "alertname",
            "value": "LLMApiHighCPU",
            "isRegex": False,
            "isEqual": True
        },
        {
            "name": "namespace",
            "value": "llm-api",
            "isRegex": False,
            "isEqual": True
        },
        {
            "name": "pod",
            "value": "silence-test-pod",
            "isRegex": False,
            "isEqual": True
        }
    ],
    "startsAt": now.isoformat(),
    "endsAt": (now + timedelta(minutes=5)).isoformat(),
    "createdBy": "llm-api-learning",
    "comment": "Learning Alertmanager Silence"
}

print(json.dumps(silence))
PY
```

本次创建成功，返回的 Silence ID：

```text
d2c24e27-3cce-4ca9-b77a-8def713dc6c4
```

### 4.3 查看 Silence 状态

```bash
curl -s \
  http://127.0.0.1:9093/api/v2/silence/d2c24e27-3cce-4ca9-b77a-8def713dc6c4 \
  | python -m json.tool
```

实际结果中的关键字段：

```json
{
  "id": "d2c24e27-3cce-4ca9-b77a-8def713dc6c4",
  "status": {
    "state": "active"
  },
  "comment": "Learning Alertmanager Silence",
  "createdBy": "llm-api-learning",
  "matchers": [
    {
      "name": "alertname",
      "value": "LLMApiHighCPU",
      "isRegex": false,
      "isEqual": true
    },
    {
      "name": "namespace",
      "value": "llm-api",
      "isRegex": false,
      "isEqual": true
    },
    {
      "name": "pod",
      "value": "silence-test-pod",
      "isRegex": false,
      "isEqual": true
    }
  ]
}
```

`status.state=active` 表示静默规则当前生效。

### 4.4 注入两条模拟告警

一条告警完全匹配 Silence；另一条只改变 Pod 名称：

```bash
python - <<'PY' | curl -sS -X POST \
  http://127.0.0.1:9093/api/v2/alerts \
  -H 'Content-Type: application/json' \
  --data-binary @-
import json
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)

alerts = [
    {
        "labels": {
            "alertname": "LLMApiHighCPU",
            "severity": "warning",
            "namespace": "llm-api",
            "pod": "silence-test-pod"
        },
        "annotations": {
            "summary": "Silence matching test"
        },
        "startsAt": now.isoformat(),
        "endsAt": (now + timedelta(minutes=4)).isoformat(),
        "generatorURL": "http://localhost/silence-test"
    },
    {
        "labels": {
            "alertname": "LLMApiHighCPU",
            "severity": "warning",
            "namespace": "llm-api",
            "pod": "another-silence-test-pod"
        },
        "annotations": {
            "summary": "Silence non-matching test"
        },
        "startsAt": now.isoformat(),
        "endsAt": (now + timedelta(minutes=4)).isoformat(),
        "generatorURL": "http://localhost/silence-test"
    }
]

print(json.dumps(alerts))
PY
```

查询模拟告警：

```bash
curl -s http://127.0.0.1:9093/api/v2/alerts \
  | python -c '
import json, sys

alerts = json.load(sys.stdin)

for alert in alerts:
    pod = alert.get("labels", {}).get("pod", "")
    if pod in (
        "silence-test-pod",
        "another-silence-test-pod"
    ):
        print({
            "pod": pod,
            "status": alert.get("status", {})
        })
'
```

实际结果：

```text
another-silence-test-pod:
  state = active
  silencedBy = []

silence-test-pod:
  state = suppressed
  silencedBy = [
    "d2c24e27-3cce-4ca9-b77a-8def713dc6c4"
  ]
```

结论：

- 完全匹配的告警进入 `suppressed` 状态。
- `silencedBy` 指向创建的 Silence ID。
- 不匹配的 Pod 告警保持 `active`。
- Silence 的三个 Matcher 按 AND 关系匹配。

### 4.5 删除 Silence

通过 Silence ID 删除静默规则：

```bash
curl -sS -X DELETE \
  http://127.0.0.1:9093/api/v2/silence/d2c24e27-3cce-4ca9-b77a-8def713dc6c4
```

再次查询模拟告警：

```bash
curl -s http://127.0.0.1:9093/api/v2/alerts \
  | python -c '
import json, sys

alerts = json.load(sys.stdin)

for alert in alerts:
    pod = alert.get("labels", {}).get("pod", "")
    if pod in ("silence-test-pod", "another-silence-test-pod"):
        print(
            pod,
            "state =", alert.get("status", {}).get("state"),
            "silencedBy =", alert.get("status", {}).get("silencedBy")
        )
'
```

实际结果：

```text
another-silence-test-pod state = active silencedBy = []
silence-test-pod state = active silencedBy = []
```

结论：

- 删除 Silence 后，匹配告警从 `suppressed` 恢复为 `active`。
- `silencedBy` 变为空数组。
- 告警本身没有被删除。
- 不匹配的告警不受影响。

## 5. Alertmanager 告警状态字段

通过 `/api/v2/alerts` 查询时，重点关注：

| 字段 | 含义 |
|---|---|
| `inhibitedBy` | 该告警被哪些源告警通过 Inhibition 抑制 |
| `mutedBy` | 该告警被哪些 Mute Time Interval 静默 |
| `silencedBy` | 该告警被哪些 Silence 规则静默 |
| `state` | Alertmanager 当前计算出的告警状态，例如 `active` 或 `suppressed` |

`inhibitedBy`、`mutedBy`、`silencedBy` 是不同的抑制来源，不能混为一谈。

## 6. 四种核心机制对比

| 机制 | 触发方式 | 主要作用 |
|---|---|---|
| Grouping | 自动 | 合并相关告警，减少重复通知 |
| Routing | 自动 | 按标签将通知发送到不同 Receiver |
| Inhibition | 自动 | 源告警存在时，抑制匹配的目标告警通知 |
| Silence | 人工创建 | 在指定时间范围内静默匹配的告警通知 |

需要牢记：

1. Grouping 影响通知组织方式。
2. Routing 决定通知发往哪里。
3. Inhibition 根据告警之间的关系自动抑制通知。
4. Silence 根据人为定义的匹配器和时间范围抑制通知。
5. Inhibition 和 Silence 都不会停止 Prometheus 规则计算，也不会删除告警。

## 7. 本次实验结论与边界

本次已经实际验证：

- Alertmanager 配置加载成功。
- Inhibition 能抑制同 Pod 的匹配 Warning。
- Inhibition 不会抑制不同 Pod 的 Warning。
- 三条 Inhibition 模拟告警已清理，API 查询结果为 `Remaining test alerts: 0`。
- Silence 创建成功，状态为 `active`。
- Silence 能抑制完全匹配的模拟告警。
- Silence 不影响不同 Pod 的模拟告警。
- 删除 Silence 后，匹配告警恢复为 `active`，`silencedBy` 为空。

实验边界：

- Inhibition 和 Silence 的匹配测试使用 Alertmanager API 注入模拟告警。
- 这些模拟告警不是 Prometheus 规则真实产生的告警。
- 本实验验证了 Alertmanager 的匹配和抑制行为，不等同于完整验证生产环境中的通知可靠性、接收端可用性或真实告警恢复流程。
- 本次 Silence 的两条模拟告警在删除 Silence 后仍处于 active；它们设置了约 4 分钟的过期时间，会在到期后自然结束。若立即重复实验，应先确认旧测试告警已不再活跃，避免混淆结果。

## 8. 常用 API 速查

| 操作 | API |
|---|---|
| 查询所有告警 | `GET /api/v2/alerts` |
| 注入/更新告警 | `POST /api/v2/alerts` |
| 查询单条 Silence | `GET /api/v2/silence/{silenceID}` |
| 创建 Silence | `POST /api/v2/silences` |
| 删除 Silence | `DELETE /api/v2/silence/{silenceID}` |
| 查看 Alertmanager 状态 | `GET /api/v2/status` |

本地实验地址以端口转发为例：

```text
http://127.0.0.1:9093
```

端口转发命令：

```bash
kubectl port-forward -n monitoring svc/alertmanager 9093:9093
```

---

**实验完成。** 下一阶段可以继续学习 Prometheus 与 Alertmanager 的生产级告警设计，包括告警分级、阈值与持续时间设计、通知模板和告警生命周期管理。
