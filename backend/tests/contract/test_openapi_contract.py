"""OpenAPI 契约模糊测试（schemathesis）：按 schema 随机生成参数，验证实现不偏离自己声明的接口。

这一层专门抓"手写用例想不到的输入"：越界 limit、畸形 id、任意字符串 region_code、超长路径段。
契约探测的目的是发现偏差，不是把 CI 变成压测，因此：

- 只打只读端点（写侧会在平台内制造真实链路状态；SSE 长连接会挂住探测）；
- 显式限制 max_examples；
- `/api/v1/tasks/{id}` 单独放行 404：随机生成的 id 必然查不到，"查不到"是声明过的行为。

容器只装配不启动：只读接口只读内存视图，起总线只会让探测变慢、变不确定。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
import schemathesis
from hypothesis import settings
from schemathesis.specs.openapi.checks import positive_data_acceptance

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.container import PlatformContainer, create_container
from hypothesis_depth import examples

# /readyz 与 /api/v1/retrieval/search 不在模糊集合里：503 是它们自身的语义（未就绪/未启用就该 503），
# schemathesis 把任何 5xx 记为 ServerError，把它们放进来只会稳定红一条；两者的 503 与 200 分别由
# tests/api 与 tests/unit/test_retrieval_wiring.py:540 的显式用例验证，比随机撞更准确。
READ_ONLY = (
    r"^/healthz$|^/api/v1/(telemetry|warnings|agents|collaboration|metrics/latency|integrations|cases/recall|stations)$"
    r"|^/api/v1/workflow/versions/"
    r"|^/api/v1/workflow/lineages/[^/]+/versions$"
)
TASK_LOOKUP = r"^/api/v1/tasks/"
BASE_URL = "http://testserver"

_settings = Settings(env="test", bus_backend="memory", delivery_mode="mock", simulator_enabled=False)
_container: PlatformContainer = create_container(_settings)
APP = create_app(_settings, container=_container)
SCHEMA = schemathesis.openapi.from_asgi("/openapi.json", app=APP)


def test_the_openapi_document_covers_the_sla_bearing_endpoints() -> None:
    """契约测试的前提是"契约存在"：考核指标涉及的端点必须出现在文档里。"""
    paths = set(APP.openapi().get("paths", {}))
    required = {
        "/healthz",
        "/readyz",
        "/api/v1/telemetry",
        "/api/v1/warnings",
        "/api/v1/collaboration",
        "/api/v1/metrics/latency",
        "/api/v1/integrations",
        "/api/v1/accuracy/replay",
        "/api/v1/knowledge/cases",
        "/api/v1/drill/run",
    }
    missing = required - paths
    assert not missing, f"考核相关端点未进 OpenAPI: {sorted(missing)}"


def test_web_client_operations_match_server_contract() -> None:
    """核对实际 TS 适配器的 HTTP 方法、路径、静态查询参数和显式请求体，避免只检查手抄的接口表。"""
    frontend = Path(__file__).resolve().parents[3] / "frontend"
    node = shutil.which("node")
    if not node or not (frontend / "node_modules/typescript").is_dir():
        pytest.skip("需安装前端 TypeScript 依赖，CI 的后端门禁已安装")
    calls = json.loads(subprocess.check_output([node, "scripts/api-operations.mjs"], cwd=frontend, timeout=30))
    spec = APP.openapi()
    paths = {re.sub(r"\{[^}]+\}", "{}", path): route for path, route in spec["paths"].items()}
    files = {Path(call["file"]).name for call in calls}
    assert {
        "overview.ts",
        "alerts.ts",
        "spaces.ts",
        "assistant.ts",
        "datasets.ts",
        "reports.ts",
        "hazards.ts",
        "hazardsRuns.ts",
        "hazardsReview.ts",
        "map.ts",
        "useEventStream.ts",
    } <= files
    assert any(call["path"].startswith("/api/v1/workflow/") for call in calls)
    problems = []
    for call in calls:
        where = f"{call['file']}:{call['line']} {call['method']} {call['path']}"
        op = paths.get(call["path"], {}).get(call["method"])
        if not op:
            problems.append(f"{where} 无匹配路由")
            continue
        queries = {entry["name"] for entry in op.get("parameters", []) if entry["in"] == "query"}
        if extra := set(call["query"]) - queries:
            problems.append(f"{where} 未声明的查询参数 {sorted(extra)}")
        if call["body"] is None:
            continue
        schema = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
        if "$ref" in schema:
            schema = spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
        if missing := set(schema.get("required", [])) - set(call["body"]):
            problems.append(f"{where} 缺少请求字段 {sorted(missing)}")
        if "properties" in schema and (extra := set(call["body"]) - set(schema["properties"])):
            problems.append(f"{where} 未声明的请求字段 {sorted(extra)}")
    assert not problems, "\n".join(problems)


def test_filter_patterns_are_regex_and_select_real_operations() -> None:
    """过滤器静默失配会让整层契约测试空转，所以先把"确实选到了操作"钉成断言。"""
    assert re.compile(READ_ONLY).match("/api/v1/telemetry")
    assert re.compile(READ_ONLY).match("/api/v1/cases/recall")
    assert re.compile(READ_ONLY).match("/api/v1/stations")
    assert not re.compile(READ_ONLY).match("/api/v1/retrieval/search")
    # 案例入库会触发图谱写入（一次 add_episode ≈ 4—7 次 LLM 调用），绝不能被算进"只读"模糊测试集合
    assert not re.compile(READ_ONLY).match("/api/v1/knowledge/cases")
    assert not re.compile(READ_ONLY).match("/api/v1/drill/run")
    assert not re.compile(READ_ONLY).match("/api/v1/events/stream")
    assert len(list(SCHEMA.include(path_regex=READ_ONLY).get_all_operations())) >= 7
    assert len(list(SCHEMA.include(path_regex=TASK_LOOKUP).get_all_operations())) >= 1


def test_telemetry_declares_the_window_rejection_response() -> None:
    """逆序窗只能运行期判，但 422 的响应形状必须进 OpenAPI——文档缺这一支，调用方只能靠猜。

    模糊测试对它的放行口径（见下一条用例）以这份声明为前提，所以先把声明钉死。
    """
    from fastapi.testclient import TestClient

    spec = APP.openapi()
    body_schema = spec["paths"]["/api/v1/telemetry"]["get"]["responses"]["422"]["content"]["application/json"]["schema"]
    object_branch = next(branch for branch in body_schema["anyOf"] if branch.get("type") == "object")
    detail_schema = object_branch["properties"]["detail"]
    assert set(detail_schema["required"]) == {"code", "message"}

    response = TestClient(APP).get(
        "/api/v1/telemetry",
        params={"since": "2026-01-02T00:00:00Z", "until": "2026-01-01T00:00:00Z"},
    )
    assert response.status_code == 422
    body = response.json()
    assert set(body) == {"detail"}
    assert body["detail"]["code"] == "E_BAD_WINDOW"
    assert isinstance(body["detail"]["message"], str)


def _is_aware_iso(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _normalize_generated_window(case: schemathesis.Case) -> None:
    """schemathesis 4.28 对 `format: date-time` 的正向生成会漏出非 ISO 串或裸时间（如 "AAA"）。

    那不在接口声明域内（`since`/`until` 明确要求带时区），先用合法值替换再打，
    免得参数校验的 422 与业务窗口拒绝混在一起，把后者的放行口径撑成"任何 422 都行"。
    """
    if case.operation.path != "/api/v1/telemetry":
        return
    for key in ("since", "until"):
        if key in case.query and not _is_aware_iso(case.query[key]):
            case.query[key] = "2026-01-01T00:00:00Z"


@pytest.mark.slow
@SCHEMA.include(path_regex=READ_ONLY).parametrize()
@settings(max_examples=examples(25), deadline=None)
def test_read_operations_satisfy_the_declared_contract(case: schemathesis.Case) -> None:
    """状态码与响应结构必须与声明一致，且不得出现 5xx。

    `/api/v1/telemetry` 的 `since`/`until` 是两个独立参数，先后关系表达不进 OpenAPI；
    逆序窗返回声明过的 422（`E_BAD_WINDOW`）。仅这一种响应按契约放行：
    响应体仍须符合声明的 422 形状，且 code 必须是 `E_BAD_WINDOW`；
    参数校验产生的 422（`detail` 是数组）照常走完整校验，不放行。
    """
    _normalize_generated_window(case)
    response = case.call(base_url=BASE_URL)
    if case.operation.path == "/api/v1/telemetry" and response.status_code == 422:
        detail = response.json().get("detail")
        if isinstance(detail, dict) and detail.get("code") == "E_BAD_WINDOW":
            case.validate_response(response, excluded_checks=[positive_data_acceptance])
            return
    case.validate_response(response)


def test_readyz_reports_503_before_the_bus_connects_and_200_after() -> None:
    """就绪探针的两态：未连接必须 503（这正是它存在的意义），连接后必须 200。

    刻意不进 TestClient 的上下文管理器：那会触发 lifespan 并自动 start 容器，
    "未就绪"这一态就永远测不到了。
    """
    import asyncio

    from fastapi.testclient import TestClient

    cold = create_container(_settings)
    assert TestClient(create_app(_settings, container=cold)).get("/readyz").status_code == 503

    warm = create_container(_settings)
    asyncio.run(warm.start())
    try:
        ready = TestClient(create_app(_settings, container=warm)).get("/readyz")
        assert ready.status_code == 200, ready.text
        assert ready.json()["bus"] == "memory"
    finally:
        asyncio.run(warm.shutdown())


@pytest.mark.slow
@SCHEMA.include(path_regex=TASK_LOOKUP).parametrize()
@settings(max_examples=examples(12), deadline=None)
def test_task_lookup_accepts_only_declared_shapes(case: schemathesis.Case) -> None:
    """随机 id 查不到是声明过的 404；除此之外的响应必须仍然符合 schema。"""
    response = case.call(base_url=BASE_URL)
    if response.status_code == 404:
        return
    case.validate_response(response)
