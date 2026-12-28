
#!/usr/bin/env bash

set -Eeuo pipefail

# ============================================================
# Prometheus Alert Rules Validation
# ============================================================

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

NAMESPACE="monitoring"
RULE_FILE="${PROJECT_ROOT}/k8s/monitoring/rules/api-alerts.yaml"
TEST_FILE="${PROJECT_ROOT}/tests/prometheus/api-alerts-test.yml"

REMOTE_RULE_FILE="/tmp/api-alerts.yaml"
REMOTE_TEST_FILE="/tmp/api-alerts-test.yml"

log() {
    printf '\n[%s] %s\n' "$(date '+%H:%M:%S')" "$1"
}

fail() {
    printf '\n[ERROR] %s\n' "$1" >&2
    exit 1
}

# 1. Check local files
log "Checking local rule and test files"

[[ -f "$RULE_FILE" ]] || fail "Rule file not found: $RULE_FILE"
[[ -f "$TEST_FILE" ]] || fail "Test file not found: $TEST_FILE"

# 2. Check kubectl connectivity
log "Checking Kubernetes connectivity"

kubectl cluster-info >/dev/null 2>&1 \
    || fail "Cannot connect to Kubernetes cluster"

# 3. Find a running Prometheus Pod
log "Finding a running Prometheus Pod"

POD="$(
    kubectl get pods -n "$NAMESPACE" \
        -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.phase}{"\n"}{end}' \
    | awk '$1 ~ /^prometheus-/ && $2 == "Running" { print $1; exit }'
)"

[[ -n "$POD" ]] || fail "No running Prometheus Pod found in namespace $NAMESPACE"

log "Using Pod: $POD"

# 4. Copy rule file
log "Copying Prometheus rule file"

kubectl cp "$RULE_FILE" \
    "${NAMESPACE}/${POD}:${REMOTE_RULE_FILE}" \
    || fail "Failed to copy rule file"

# 5. Copy test file
log "Copying Prometheus test file"

kubectl cp "$TEST_FILE" \
    "${NAMESPACE}/${POD}:${REMOTE_TEST_FILE}" \
    || fail "Failed to copy test file"

# 6. Replace local relative rule path with remote path
log "Preparing test file inside Prometheus Pod"

kubectl exec -n "$NAMESPACE" "$POD" -- \
    sed -i \
    's#../../k8s/monitoring/rules/api-alerts.yaml#/tmp/api-alerts.yaml#' \
    "$REMOTE_TEST_FILE" \
    || fail "Failed to prepare test file"

# 7. Validate rule syntax
log "Running promtool check rules"

kubectl exec -n "$NAMESPACE" "$POD" -- \
    promtool check rules "$REMOTE_RULE_FILE" \
    || fail "Prometheus rule syntax validation failed"

# 8. Run rule behavior tests
log "Running promtool test rules"

kubectl exec -n "$NAMESPACE" "$POD" -- \
    promtool test rules "$REMOTE_TEST_FILE" \
    || fail "Prometheus rule tests failed"

log "All Prometheus rule validations passed"
