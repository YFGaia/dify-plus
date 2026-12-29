#!/usr/bin/env bash
# Native image smoke only; use disposable infrastructure, never deployment data.
set -euo pipefail
component=${1:?component required}
image=${2:?image required}
architecture=${3:?architecture required}
revision=${4:?source revision required}
test_prefix="dify-plus-smoke-${component}-${architecture}-${RANDOM}"
network="${test_prefix}-net"
containers=()
cleanup() {
  local status=$?
  if [ "$status" -ne 0 ]; then
    for container in "${containers[@]}"; do docker logs --tail 100 "$container" 2>&1 || true; done
  fi
  for container in "${containers[@]}"; do docker rm -f "$container" >/dev/null 2>&1 || true; done
  docker network rm "$network" >/dev/null 2>&1 || true
  return "$status"
}
trap cleanup EXIT
test "$(docker image inspect "$image" --format '{{.Architecture}}')" = "$architecture"
test "$(docker image inspect "$image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')" = "$revision"
docker image inspect "$image" --format '{{json .Config.Env}}' | python3 -c \
  'import json, sys; assert "COMMIT_SHA=" + sys.argv[1] in json.load(sys.stdin)' "$revision"
docker network create "$network" >/dev/null
# Synthetic CI-only values. No deployed credentials or host volumes are used.
secret_key=$(python3 -c 'import base64; print(base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("="))')
common_env=(-e DEEPEVAL_DISABLE_DOTENV=1 -e DEEPEVAL_TELEMETRY_OPT_OUT=1 -e "DIFY_AGENT_SERVER_SECRET_KEY=$secret_key" -e SECRET_KEY=ci-image-smoke-only -e MIGRATION_ENABLED=false)
start_redis() {
  containers+=("${test_prefix}-redis")
  docker run -d --name "${test_prefix}-redis" --network "$network" --network-alias redis redis:6-alpine >/dev/null
  for _ in $(seq 1 30); do
    if docker exec "${test_prefix}-redis" redis-cli ping | grep -qx PONG; then return; fi
    sleep 1
  done
  return 1
}
wait_http() {
  local container=$1 port=$2 path=$3
  local host_port
  host_port=$(docker port "$container" "$port/tcp" | sed 's/.*://')
  python3 - "$host_port" "$path" "$container" <<'PY'
import json, subprocess, sys, time, urllib.request
url = f"http://127.0.0.1:{sys.argv[1]}{sys.argv[2]}"
for attempt in range(120):
    state = subprocess.check_output(['docker', 'inspect', '--format', '{{.State.Status}}', sys.argv[3]], text=True).strip()
    if state != 'running':
        raise RuntimeError(f'Image smoke container exited before HTTP readiness: {state}')
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            assert response.status == 200
            body = response.read()
            if sys.argv[2] == '/openapi.json':
                schema = json.loads(body)
                assert schema['info']['title'] == 'Dify Agent Run Server'
                assert '/runs' in schema['paths']
            print('HTTP image smoke passed:', sys.argv[2])
            break
    except Exception:
        if attempt == 119: raise
        time.sleep(1)
PY
}
case "$component" in
  api)
    docker run --rm "${common_env[@]}" --entrypoint python "$image" -c '
import importlib, importlib.metadata as m, pathlib, os, tomllib
for module in ("casdoor", "jwt", "cryptography", "gevent", "psycopg2", "dify_agent", "dify_trace_sdk"):
    importlib.import_module(module)
for package in ("deepeval", "ragas"):
    m.version(package)
projects = [tomllib.loads(p.read_text())["project"] for p in pathlib.Path("providers").glob("*/*/pyproject.toml")
            if p.parent.parent.name in ("vdb", "trace")]
expected = sorted(project["name"] for project in projects)
providers = sorted({d.metadata["Name"] for d in m.distributions()
                    if d.metadata["Name"].startswith(("dify-vdb-", "dify-trace-"))})
assert len(expected) == 40 and providers == expected, (expected, providers)
for group, count in (("dify.vector_backends", 32), ("dify.trace_providers", 11)):
    declared = sorted((project["name"], name, target) for project in projects
                      for name, target in project.get("entry-points", {}).get(group, {}).items())
    entries = list(m.entry_points(group=group))
    installed = sorted((entry.dist.name, entry.name, entry.value) for entry in entries)
    assert len(declared) == count and installed == declared, (declared, installed)
    for entry in entries:
        entry.load()
assert pathlib.Path("migrations/versions").is_dir()
assert pathlib.Path("migrations_extend/versions").is_dir()
assert os.environ["COMMIT_SHA"]
print("API dependencies, 40 providers, 32 vector and 11 trace entrypoints loaded, migration directories present")'
    docker run --rm --entrypoint node "$image" --version
    start_redis
    containers+=("${test_prefix}-postgres")
    docker run -d --name "${test_prefix}-postgres" --network "$network" --network-alias postgres \
      -e POSTGRES_PASSWORD=ci-smoke-only -e POSTGRES_DB=dify postgres:15-alpine >/dev/null
    postgres_ready=false
    for _ in $(seq 1 60); do
      if docker exec "${test_prefix}-postgres" pg_isready -h 127.0.0.1 -U postgres -d dify >/dev/null; then postgres_ready=true; break; fi
      sleep 1
    done
    test "$postgres_ready" = true
    api_env=(-e DB_TYPE=postgresql -e DB_HOST=postgres -e DB_PORT=5432 -e DB_USERNAME=postgres \
      -e DB_PASSWORD=ci-smoke-only -e DB_DATABASE=dify -e REDIS_HOST=redis -e REDIS_PORT=6379 \
      -e REDIS_PASSWORD= -e CELERY_BROKER_URL=redis://redis:6379/1 -e STORAGE_TYPE=opendal -e OPENDAL_SCHEME=fs \
      -e OPENDAL_FS_ROOT=/app/api/storage -e VECTOR_STORE=weaviate)
    docker run --rm --network "$network" "${common_env[@]}" "${api_env[@]}" --entrypoint /bin/bash "$image" \
      -ec 'flask db upgrade && flask extend_db upgrade && flask db current && flask extend_db current'
    test "$(docker exec "${test_prefix}-postgres" psql -U postgres -d dify -Atc 'SELECT version_num FROM alembic_version')" = 2c85aed4013a
    test "$(docker exec "${test_prefix}-postgres" psql -U postgres -d dify -Atc 'SELECT version_num FROM alembic_version_extend')" = 027_billing_receipt
    containers+=("${test_prefix}-app")
    docker run -d --name "${test_prefix}-app" --network "$network" -p 127.0.0.1::5001 \
      "${common_env[@]}" "${api_env[@]}" -e MODE=api "$image" >/dev/null
    wait_http "${test_prefix}-app" 5001 /health
    wait_http "${test_prefix}-app" 5001 /console/api/system-features
    ;;
  web)
    containers+=("${test_prefix}-app")
    docker run -d --name "${test_prefix}-app" --network "$network" -p 127.0.0.1::3000 "$image" >/dev/null
    wait_http "${test_prefix}-app" 3000 /signin
    ;;
  agent-backend)
    start_redis
    containers+=("${test_prefix}-app")
    docker run -d --name "${test_prefix}-app" --network "$network" -p 127.0.0.1::5050 \
      "${common_env[@]}" -e DIFY_AGENT_REDIS_URL=redis://redis:6379/0 \
      -e DIFY_AGENT_LOCAL_SANDBOX_ENDPOINT=http://unused-sandbox:5004 \
      -e DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN=ci-sandbox-only -e DIFY_AGENT_API_TOKEN=ci-smoke-only "$image" >/dev/null
    wait_http "${test_prefix}-app" 5050 /openapi.json
    agent_port=$(docker port "${test_prefix}-app" 5050/tcp | sed 's/.*://')
    python3 - "$agent_port" <<'PY'
import json, sys, urllib.error, urllib.request
url = f"http://127.0.0.1:{sys.argv[1]}/runs/ci-smoke-missing-run"
auth = {"Authorization": "Bearer ci-smoke-only", "Content-Type": "application/json"}
for headers, expected in (({}, 401), ({"Authorization": "Bearer incorrect"}, 401), (auth, 404)):
    try:
        urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10)
    except urllib.error.HTTPError as error:
        assert error.code == expected, (error.code, expected)
    else:
        raise AssertionError('Agent run boundary unexpectedly accepted request')
# Exercise authenticated v2 admission and Redis idempotency without a model or provider credentials.
runs = f"http://127.0.0.1:{sys.argv[1]}/runs"
payload = json.dumps({"idempotency_key": "ci-smoke", "composition": {
    "schema_version": 2, "layers": [{"name": "prompt", "config": {"user": "hello"}}]
}}).encode()
def admit():
    with urllib.request.urlopen(urllib.request.Request(runs, data=payload, headers=auth), timeout=10) as response:
        assert response.status == 202
        return json.load(response)["run_id"]
run_id = admit()
assert run_id and admit() == run_id
with urllib.request.urlopen(urllib.request.Request(f"{runs}/{run_id}", headers=auth), timeout=10) as response:
    assert response.status == 200 and json.load(response)["run_id"] == run_id
print("Agent v2 authentication, admission, replay and Redis status read passed")
PY
    ;;
  agent-local-sandbox)
    docker run --rm --entrypoint sh "$image" -ec 'node --version; pnpm --version; uv --version; python --version; test -x /usr/local/bin/dify-agent; test -x /usr/local/libexec/dify-agent/difyctl; test -d /usr/local/share/dify-agent/skills/difyctl'
    containers+=("${test_prefix}-app")
    docker run -d --name "${test_prefix}-app" --network "$network" -p 127.0.0.1::5004 \
      -e SHELLCTL_AUTH_TOKEN=ci-sandbox-only "$image" shellctl serve --listen 0.0.0.0:5004 --require-auth-token >/dev/null
    wait_http "${test_prefix}-app" 5004 /healthz
    sandbox_url="http://$(docker port "${test_prefix}-app" 5004/tcp)/v1/jobs"
    test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "$sandbox_url")" = 401
    test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' -H 'Authorization: Bearer ci-sandbox-only' "$sandbox_url")" = 200
    ;;
  *) echo "Unknown component: $component" >&2; exit 1 ;;
esac
echo "Native image smoke passed: $component $architecture $revision"
