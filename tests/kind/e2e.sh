#!/usr/bin/env bash
# End-to-end test of the Helm chart in a kind cluster (SPEC section 11): a good dump in S3 passes,
# a truncated one fails. Needs docker, kind, kubectl and helm, a kind cluster, and the image
# loaded into it as restorecheck:e2e (`kind load docker-image restorecheck:e2e`).
set -euo pipefail
cd "$(dirname "$0")/../.."

NS=restorecheck-e2e
RELEASE=restorecheck
CRONJOB="${RELEASE}-shop"
SOURCE=restorecheck-e2e-source
WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"; docker rm -f "${SOURCE}" > /dev/null 2>&1 || true' EXIT

step() { printf '\n==> %s\n' "$*"; }
fail() {
  printf '\nFAILED: %s\n' "$*" >&2
  exit 1
}

# wait_job NAME EXPECTED SECONDS: waits until the Job succeeded or failed; EXPECTED is either.
wait_job() {
  local name="$1" expected="$2" deadline=$((SECONDS + $3)) state=timeout
  while ((SECONDS < deadline)); do
    if [[ "$(kubectl -n "${NS}" get job "${name}" -o jsonpath='{.status.succeeded}')" -ge 1 ]]; then
      state=succeeded
      break
    fi
    if [[ "$(kubectl -n "${NS}" get job "${name}" -o jsonpath='{.status.failed}')" -ge 1 ]]; then
      state=failed
      break
    fi
    sleep 5
  done
  if [[ "${state}" != "${expected}" ]]; then
    kubectl -n "${NS}" describe job "${name}" || true
    kubectl -n "${NS}" logs "job/${name}" --all-containers --prefix || true
    fail "job ${name} ${state}, expected ${expected}"
  fi
  echo "ok: job ${name} ${state}"
}

# upload FILE KEY: copies a dump from the dumps ConfigMap to s3://backups/KEY with boto3 from the
# restorecheck image, so the test needs no S3 client image of its own.
upload() {
  local name
  name="upload-$(date +%s%N)"
  kubectl -n "${NS}" apply -f - << EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: ${name}
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: upload
          image: restorecheck:e2e
          imagePullPolicy: Never
          command: ["python", "-c"]
          args:
            - |
              import boto3
              s3 = boto3.client("s3", endpoint_url="http://minio:9000", region_name="us-east-1")
              if "backups" not in [b["Name"] for b in s3.list_buckets()["Buckets"]]:
                  s3.create_bucket(Bucket="backups")
              s3.upload_file("/dumps/$1", "backups", "$2")
              print("uploaded $1 as $2")
          env:
            - name: AWS_ACCESS_KEY_ID
              valueFrom: { secretKeyRef: { name: minio-credentials, key: access-key-id } }
            - name: AWS_SECRET_ACCESS_KEY
              valueFrom: { secretKeyRef: { name: minio-credentials, key: secret-access-key } }
          volumeMounts:
            - { name: dumps, mountPath: /dumps }
      volumes:
        - name: dumps
          configMap: { name: dumps }
EOF
  wait_job "${name}" succeeded 180
}

step "Making the dumps"
docker run -d --name "${SOURCE}" -e POSTGRES_PASSWORD=source postgres:19-alpine > /dev/null
until docker exec "${SOURCE}" pg_isready -q -h 127.0.0.1; do sleep 1; done
docker exec -i "${SOURCE}" psql -q -U postgres -v ON_ERROR_STOP=1 << 'SQL'
CREATE ROLE shop_app NOLOGIN;
CREATE TABLE orders (id int PRIMARY KEY, total numeric(10, 2) NOT NULL);
INSERT INTO orders SELECT g, g * 1.5 FROM generate_series(1, 5000) g;
ALTER TABLE orders OWNER TO shop_app;
SQL
docker exec "${SOURCE}" pg_dump -U postgres -Fc postgres > "${WORK}/good.dump"
size=$(wc -c < "${WORK}/good.dump")
head -c "$((size / 2))" "${WORK}/good.dump" > "${WORK}/broken.dump"
echo "good.dump: ${size} bytes, broken.dump: $((size / 2)) bytes"

step "Starting MinIO"
# A fresh namespace, so the test can run again in the same cluster.
kubectl delete namespace "${NS}" --ignore-not-found --wait=true
kubectl create namespace "${NS}"
kubectl -n "${NS}" apply -f tests/kind/minio.yaml
kubectl -n "${NS}" rollout status deployment/minio --timeout=180s
kubectl -n "${NS}" create configmap dumps \
  --from-file=good.dump="${WORK}/good.dump" --from-file=broken.dump="${WORK}/broken.dump"
upload good.dump shop/shop-1.dump

step "Installing the chart"
helm upgrade --install "${RELEASE}" charts/restorecheck -n "${NS}" -f tests/kind/values.yaml --wait
kubectl -n "${NS}" get cronjob "${CRONJOB}"

step "A good backup passes"
kubectl -n "${NS}" create job verify-good --from="cronjob/${CRONJOB}"
wait_job verify-good succeeded 600
kubectl -n "${NS}" logs job/verify-good -c restorecheck | grep -q '1 passed (exit 0)' \
  || fail "the log of verify-good does not report a pass"

step "A truncated backup fails"
upload broken.dump shop/shop-2.dump
kubectl -n "${NS}" create job verify-broken --from="cronjob/${CRONJOB}"
wait_job verify-broken failed 600
log=$(kubectl -n "${NS}" logs job/verify-broken -c restorecheck)
grep -qE 'restore_succeeded +failed' <<< "${log}" && grep -q '1 failed (exit 1)' <<< "${log}" \
  || fail "the log of verify-broken does not report the failed restore"

step "serve mode verifies on its schedule and exports the result"
helm upgrade "${RELEASE}" charts/restorecheck -n "${NS}" \
  -f tests/kind/values.yaml -f tests/kind/serve-values.yaml --wait --timeout 5m
# The newest dump is still the truncated one.
expected='restorecheck_last_run_status{status="failed",target="shop"} 1.0'
deadline=$((SECONDS + 240))
until kubectl -n "${NS}" exec "deployment/${RELEASE}" -c restorecheck -- python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9187/metrics', timeout=5).read().decode())" \
  2> /dev/null | grep -qF "${expected}"; do
  if ((SECONDS >= deadline)); then
    kubectl -n "${NS}" logs "deployment/${RELEASE}" --all-containers --prefix || true
    fail "serve did not export ${expected}"
  fi
  sleep 5
done
echo "ok: serve exports ${expected}"

step "Passed: the chart verifies a good backup and catches a broken one"
