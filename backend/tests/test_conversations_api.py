from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from config import settings
from enums import DeploymentMode, OrderStatus, RoutingStatus, TaskStatus
from models import Node, TaskInstance, TaskInstanceNode, TaskOrder
from tests.test_business_tasks_api import _auth_headers, _seed_business_fixture, _set_runtime_settings, _standard_placements


@pytest.mark.asyncio
async def test_conversation_parse_confirm_route_and_submit(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="external", intent_parser_mode="rule")
    headers, _user = await _auth_headers(client, db_session)
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "矩阵任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]
    assert create_response.json()["task_id"] == conversation_id

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    body = message_response.json()
    assert body["latest_draft"]["task_type"] == "high_throughput_matmul"
    assert body["latest_draft"]["parse_status"] == "valid"
    assert body["latest_draft"]["data_profile"]["matrix_size"] == 1024
    assert body["latest_draft"]["data_profile"]["batch_count"] == 50
    assert len(body["messages"]) == 2
    assert body["workflow_trace"]["engine"] == "rule_parser"

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200
    confirm_body = confirm_response.json()
    assert confirm_body["status"] == "awaiting_routing"
    assert confirm_body["materialized_order_id"] == conversation_id
    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    source_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "source")
    sink_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "sink")
    assert source_node["topology_node_id"] == "h1"
    assert source_node["business_ip"] == "10.0.1.1"
    assert sink_node["topology_node_id"] == "h2"
    assert sink_node["business_ip"] == "10.0.1.3"
    assert sink_node["business_port"] == 9000
    assert sink_node["callback_url"] == "http://10.0.1.3:9000/callback"
    assert order.runtime_config["platform_deployment"]["external_endpoints"]["sink"]["business_port"] == 9000
    assert order.runtime_config["business_task"]["callback_url"] == "http://10.0.1.3:9000/callback"

    claim_response = await client.patch(f"/api/routing-orders/{conversation_id}/claim")
    assert claim_response.status_code == 200
    assert claim_response.json()["order_id"] == conversation_id
    assert claim_response.json()["routing_status"] == "computing"

    result_response = await client.post(
        f"/api/routing-orders/{conversation_id}/result",
        json={
            "strategy": "fastest_completion",
            "placements": _standard_placements(),
            "estimated_metric": {
                "metric_key": "end_to_end_latency_ms",
                "metric_value": 180,
                "unit": "ms",
            },
            "external_routing_id": "router-mock-001",
            "require_network_ready": False,
        },
    )
    assert result_response.status_code == 200
    assert result_response.json()["order_id"] == conversation_id
    assert result_response.json()["routing_status"] == "completed"

    detail_response = await client.get(f"/api/conversations/{conversation_id}", headers=headers)
    assert detail_response.status_code == 200
    assert detail_response.json()["status"] == "submitted"
    routing_placements = detail_response.json()["latest_routing_request"]["placements"]
    compute_route = next(item for item in routing_placements if item["task_node_id"] == "compute")
    assert compute_route["topology_node_id"] == "compute-1"
    assert compute_route["gpu_device"] == "0"

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.runtime_config["platform_deployment"]["mode"] == "user_access_demo"
    assert order.runtime_config["platform_deployment"]["deployable_roles"] == ["compute"]
    assert order.materialized_instance_id
    order_placements = order.runtime_config["routing_result"]["placements"]
    compute_order_route = next(item for item in order_placements if item["task_node_id"] == "compute")
    assert compute_order_route["topology_node_id"] == "compute-1"
    assert compute_order_route["gpu_device"] == "0"

    inst_nodes = (
        await db_session.execute(
            select(TaskInstanceNode).where(TaskInstanceNode.instance_id == order.materialized_instance_id)
        )
    ).scalars().all()
    by_role = {node.env["TASK_ROLE"]: node for node in inst_nodes}
    assert by_role["compute"].node_id
    assert by_role["compute"].gpu_id == "0"
    assert by_role["compute"].env["GPU_DEVICE"] == "0"


@pytest.mark.asyncio
async def test_conversation_rejects_compute_node_as_source_or_destination_slot(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, intent_parser_mode="rule")
    headers, _user = await _auth_headers(client, db_session, username="compute-slot-user")
    _node_ids, _template_id = await _seed_business_fixture(client)

    create_response = await client.post("/api/conversations", json={"title": "错误端点"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 compute-1，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )

    assert message_response.status_code == 200
    body = message_response.json()
    draft = body["latest_draft"]
    assert draft["parse_status"] == "incomplete"
    assert draft["source_name"] == "h1"
    assert draft["destination_name"] is None
    assert "目的节点不存在：compute-1" in draft["validation_errors"]
    assert "目的节点不存在：compute-1" in body["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_confirm_intent_preserves_explicit_callback_url(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session, username="callback-url-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "回调矩阵任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    assert message_response.json()["latest_draft"]["parse_status"] == "valid"

    callback_url = "https://user.example.test/api/matmul-result"
    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"callback_url": callback_url},
        headers=headers,
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["latest_draft"]["callback_url"] == callback_url

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200
    routing_payload = confirm_response.json()["latest_routing_request"]["input_payload"]
    response_sink_node = next(item for item in routing_payload["nodes"] if item["task_node_id"] == "sink")
    assert "business_port" not in response_sink_node
    assert response_sink_node["callback_url"] == callback_url

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    business_task = order.runtime_config["business_task"]
    assert business_task["callback_url"] == callback_url
    assert order.runtime_config["platform_deployment"]["external_endpoints"]["sink"]["callback_url"] == callback_url
    sink_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "sink")
    assert sink_node["callback_url"] == callback_url


@pytest.mark.asyncio
async def test_confirm_intent_resolves_user_endpoint_inputs_into_routing_dag(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session, username="endpoint-input-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200
    source_node = (
        await db_session.execute(select(Node).where(Node.hostname == "h1"))
    ).scalar_one()
    source_node.display_name = "h1"
    source_node.agent_address = "http://172.16.0.11:8001"
    source_node.management_ip = "172.16.0.11"
    source_node.business_ip = "10.112.126.124"
    source_node.business_ipv6 = "2001:db8::1"
    source_node.topology_node_id = "h18001001"
    source_node.is_schedulable = True
    source_node.is_routable = True
    await db_session.flush()
    sink_response = await client.post(
        "/api/nodes",
        json={
            "hostname": "h3",
            "display_name": "h3",
            "agent_address": "http://172.16.0.13:8001",
            "management_ip": "172.16.0.13",
            "business_ip": "10.112.20.40",
            "node_kind": "terminal",
            "topology_node_id": "h18005003",
            "is_schedulable": True,
            "is_routable": True,
        },
    )
    assert sink_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "用户端点矩阵任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    assert message_response.json()["latest_draft"]["parse_status"] == "valid"

    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={
            "source_endpoint_input": "h1",
            "destination_endpoint_input": "10.112.20.40",
            "destination_port": 9000,
        },
        headers=headers,
    )
    assert patch_response.status_code == 200
    draft = patch_response.json()["latest_draft"]
    assert draft["source_name"] == "h1"
    assert draft["destination_name"] == "h3"
    assert draft["source_endpoint"]["business_ip"] == "10.112.126.124"
    assert draft["destination_endpoint"]["business_ip"] == "10.112.20.40"
    assert draft["callback_url"] == "http://10.112.20.40:9000/callback"

    refetch_response = await client.get(f"/api/conversations/{conversation_id}", headers=headers)
    assert refetch_response.status_code == 200
    refetched_draft = refetch_response.json()["latest_draft"]
    assert refetched_draft["runtime_plan"]["destination_port"] == 9000
    assert refetched_draft["callback_url"] == "http://10.112.20.40:9000/callback"

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.runtime_config["platform_deployment"]["deployable_roles"] == ["compute"]
    assert order.runtime_config["platform_deployment"]["external_endpoints"]["sink"]["business_port"] == 9000
    source_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "source")
    sink_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "sink")
    assert source_node["deployable"] is False
    assert source_node["topology_node_id"] == "h18001001"
    assert source_node["topology_alias"] == "h1"
    assert source_node["business_ip"] == "10.112.126.124"
    assert sink_node["deployable"] is False
    assert sink_node["topology_node_id"] == "h18005003"
    assert sink_node["topology_alias"] == "h3"
    assert sink_node["business_ip"] == "10.112.20.40"
    assert sink_node["business_port"] == 9000
    assert sink_node["callback_url"] == "http://10.112.20.40:9000/callback"


@pytest.mark.asyncio
async def test_confirm_intent_prefers_business_ipv6_for_callback_when_enabled(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    monkeypatch.setattr(settings, "prefer_business_ipv6", True)
    headers, _user = await _auth_headers(client, db_session, username="endpoint-ipv6-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200
    source_response = await client.post(
        "/api/nodes",
        json={
            "hostname": "h-ipv6-source",
            "display_name": "h-ipv6-source",
            "agent_address": "http://172.16.2.11:8001",
            "management_ip": "172.16.2.11",
            "business_ip": "10.112.126.124",
            "business_ipv6": "2001:db8:215:6a01::11",
            "node_kind": "terminal",
            "topology_node_id": "h-ipv6-source-id",
            "is_schedulable": True,
            "is_routable": True,
        },
    )
    assert source_response.status_code == 200
    sink_response = await client.post(
        "/api/nodes",
        json={
            "hostname": "h-ipv6-sink",
            "display_name": "h-ipv6-sink",
            "agent_address": "http://172.16.2.12:8001",
            "management_ip": "172.16.2.12",
            "business_ip": "10.112.253.42",
            "business_ipv6": "2001:db8:215:6a01::12",
            "node_kind": "terminal",
            "topology_node_id": "h-ipv6-sink-id",
            "is_schedulable": True,
            "is_routable": True,
        },
    )
    assert sink_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "IPv6 端点矩阵任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200

    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={
            "source_endpoint_input": "h-ipv6-source",
            "destination_endpoint_input": "h-ipv6-sink",
            "destination_port": 9000,
        },
        headers=headers,
    )
    assert patch_response.status_code == 200
    draft = patch_response.json()["latest_draft"]
    assert draft["callback_url"] == "http://[2001:db8:215:6a01::12]:9000/callback"

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200
    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    sink_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "sink")
    assert sink_node["business_ip"] == "10.112.253.42"
    assert sink_node["business_ipv6"] == "2001:db8:215:6a01::12"
    assert sink_node["callback_url"] == "http://[2001:db8:215:6a01::12]:9000/callback"
    assert order.runtime_config["business_task"]["callback_url"] == "http://[2001:db8:215:6a01::12]:9000/callback"


@pytest.mark.asyncio
async def test_update_draft_can_clear_destination_port_and_generated_callback(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session, username="clear-port-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200
    sink_response = await client.post(
        "/api/nodes",
        json={
            "hostname": "h-clear-sink",
            "display_name": "h-clear-sink",
            "agent_address": "http://172.16.1.13:8001",
            "management_ip": "172.16.1.13",
            "business_ip": "10.112.220.40",
            "node_kind": "terminal",
            "topology_node_id": "h-clear-sink-id",
            "is_schedulable": True,
            "is_routable": True,
        },
    )
    assert sink_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "清空端口"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200

    set_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"destination_endpoint_input": "h-clear-sink", "destination_port": 9000},
        headers=headers,
    )
    assert set_response.status_code == 200
    assert set_response.json()["latest_draft"]["callback_url"] == "http://10.112.220.40:9000/callback"

    clear_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"destination_port": None},
        headers=headers,
    )
    assert clear_response.status_code == 200
    cleared_draft = clear_response.json()["latest_draft"]
    assert "destination_port" not in (cleared_draft["runtime_plan"] or {})
    assert cleared_draft["callback_url"] is None


@pytest.mark.asyncio
async def test_confirm_intent_rejects_unroutable_user_endpoint(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session, username="bad-endpoint-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200
    bad_node_response = await client.post(
        "/api/nodes",
        json={
            "hostname": "bad-terminal",
            "agent_address": "http://172.16.2.10:8001",
            "management_ip": "172.16.2.10",
            "business_ip": "10.112.2.10",
            "node_kind": "terminal",
            "topology_node_id": "bad-terminal-id",
            "is_schedulable": True,
            "is_routable": False,
        },
    )
    assert bad_node_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "不可路由端点"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"source_name": "bad-terminal"},
        headers=headers,
    )
    assert patch_response.status_code == 200

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )

    assert confirm_response.status_code == 400
    assert "源端点不可用" in confirm_response.json()["detail"]
    order = (await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))).scalar_one_or_none()
    assert order is None


@pytest.mark.asyncio
async def test_update_draft_rejects_invalid_callback_url(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session, username="bad-callback-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200
    create_response = await client.post("/api/conversations", json={"title": "非法回调"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200

    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"callback_url": "not-a-url"},
        headers=headers,
    )

    assert patch_response.status_code == 400
    assert "目的端接收地址必须" in patch_response.json()["detail"]


@pytest.mark.asyncio
async def test_confirm_intent_supports_route_only_mode(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session, username="route-only-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "只路由矩阵任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    assert message_response.json()["latest_draft"]["parse_status"] == "valid"

    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"route_only": True},
        headers=headers,
    )
    assert patch_response.status_code == 200
    preview_nodes = patch_response.json()["latest_draft"]["routing_dag_preview"]["nodes"]
    assert all(node["deployable"] is False for node in preview_nodes)

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.runtime_config["platform_deployment"]["mode"] == "route_only"
    assert order.runtime_config["platform_deployment"]["deployable_roles"] == []
    assert all(node["deployable"] is False for node in order.routing_input_dag["nodes"])

    route_response = await client.post(
        f"/api/conversations/{conversation_id}/demo-route",
        headers=headers,
    )
    assert route_response.status_code == 200, route_response.text
    route_body = route_response.json()
    assert route_body["status"] == "submitted"

    await db_session.refresh(order)
    assert order.status == OrderStatus.MATERIALIZED
    assert order.materialized_instance_id
    assert order.runtime_config["platform_deployment"]["mode"] == "user_access_demo"
    assert order.runtime_config["platform_deployment"]["deployable_roles"] == ["compute"]


@pytest.mark.asyncio
async def test_terminal_route_transfer_uses_source_sink_dag_without_instance(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="external", intent_parser_mode="rule")
    headers, _user = await _auth_headers(client, db_session, username="terminal-route-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "terminal_route_transfer",
            "modality": "low_latency_forwarding",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "端到端传输路由"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "端到端传输路由任务，从 h1 到 h2 建立链路，现在开始跑2小时，低时延策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    draft = message_response.json()["latest_draft"]
    assert draft["parse_status"] == "valid"
    assert draft["task_type"] == "terminal_route_transfer"
    assert draft["runtime_plan"]["route_only"] is True
    preview = draft["routing_dag_preview"]
    assert [node["task_node_id"] for node in preview["nodes"]] == ["source", "sink"]
    assert preview["edges"] == [
        {
            "from": "source",
            "to": "sink",
            "data_mb": 1,
            "bandwidth_mbps": 10,
            "flow": {
                "flow_id": "terminal_route_transfer:source->sink",
                "protocol": "tcp",
                "dst_port_ref": "sink.sink",
                "priority": 1,
            },
        }
    ]
    assert all(node["deployable"] is False for node in preview["nodes"])

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200
    assert confirm_response.json()["status"] == "awaiting_routing"

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.runtime_config["platform_deployment"]["mode"] == "route_only"
    assert order.runtime_config["platform_deployment"]["deployable_roles"] == []
    assert [node["task_node_id"] for node in order.routing_input_dag["nodes"]] == ["source", "sink"]

    claim_response = await client.patch(f"/api/routing-orders/{conversation_id}/claim")
    assert claim_response.status_code == 200
    result_response = await client.post(
        f"/api/routing-orders/{conversation_id}/result",
        json={
            "strategy": "low_latency_forwarding",
            "placements": [
                {"task_node_id": "source", "topology_node_id": "h1"},
                {"task_node_id": "sink", "topology_node_id": "h2"},
            ],
            "require_network_ready": True,
        },
    )
    assert result_response.status_code == 200
    assert result_response.json()["instance_id"] is None
    assert result_response.json()["network_ready_required"] is True
    assert result_response.json()["network_ready"] is False
    assert result_response.json()["routing_status"] == "network_binding_ready"

    await db_session.refresh(order)
    assert order.materialized_instance_id is None
    assert order.status == OrderStatus.PENDING
    assert order.routing_status == RoutingStatus.NETWORK_BINDING_READY.value
    instances = (await db_session.execute(select(TaskInstance))).scalars().all()
    assert instances == []

    detail_response = await client.get(f"/api/conversations/{conversation_id}", headers=headers)
    assert detail_response.status_code == 200
    assert detail_response.json()["status"] == "ready_to_submit"

    ready_response = await client.post(f"/api/routing-orders/{conversation_id}/network-ready")
    assert ready_response.status_code == 200
    assert ready_response.json()["instance_id"] is None
    await db_session.refresh(order)
    assert order.status == OrderStatus.COMPLETED
    assert order.routing_status == RoutingStatus.COMPLETED.value

    business_tasks_response = await client.get("/api/business-tasks", headers=headers)
    assert business_tasks_response.status_code == 200
    listed_order = next(item for item in business_tasks_response.json()["items"] if item["order_id"] == conversation_id)
    assert listed_order["order_status"] == "completed"
    assert listed_order["routing_status"] == "completed"
    assert listed_order["deployment_status"] is None

    final_detail_response = await client.get(f"/api/conversations/{conversation_id}", headers=headers)
    assert final_detail_response.status_code == 200
    assert final_detail_response.json()["status"] == "submitted"

    list_response = await client.get("/api/business-tasks", headers=headers)
    assert list_response.status_code == 200
    listed_order = next(item for item in list_response.json()["items"] if item["order_id"] == conversation_id)
    assert listed_order["order_status"] == "completed"
    assert listed_order["routing_status"] == "completed"
    assert listed_order["runtime_config"]["platform_deployment"]["mode"] == "route_only"


@pytest.mark.asyncio
async def test_video_conversation_demo_route_materializes_same_order(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="external")
    headers, _user = await _auth_headers(client, db_session)
    _node_ids, _template_id = await _seed_business_fixture(client)
    terminal_response = await client.post(
        "/api/nodes",
        json={
            "hostname": "aaa-terminal",
            "agent_address": "http://127.0.0.1:7999",
            "management_ip": "10.99.0.1",
            "business_ip": "10.99.1.1",
            "node_kind": "terminal",
            "is_schedulable": True,
            "is_routable": True,
        },
    )
    assert terminal_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "视频推理任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "视频AI推理任务，从 h1 到 h2，720p视频，100帧，统计30帧，30fps，现在开始跑2小时，低时延策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    body = message_response.json()
    assert body["latest_draft"]["task_type"] == "low_latency_video_pipeline"
    assert body["latest_draft"]["parse_status"] == "valid"
    assert body["latest_draft"]["data_profile"]["resolution"] == "720p"

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200
    assert confirm_response.json()["materialized_order_id"] == conversation_id
    assert confirm_response.json()["status"] == "awaiting_routing"

    route_response = await client.post(
        f"/api/conversations/{conversation_id}/demo-route",
        headers=headers,
    )
    assert route_response.status_code == 200
    route_body = route_response.json()
    assert route_body["status"] == "submitted"
    assert route_body["materialized_order_id"] == conversation_id
    assert route_body["latest_routing_request"]["status"] == "completed"
    routing_placements = route_body["latest_routing_request"]["placements"]
    routing_compute = next(item for item in routing_placements if item["task_node_id"] == "compute")
    assert routing_compute["topology_node_id"] == "compute-1"
    assert routing_compute["gpu_device"] == "0"

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.status == "materialized"
    assert order.routing_status == "completed"
    assert order.materialized_instance_id
    assert order.runtime_config["business_task"]["task_type"] == "low_latency_video_pipeline"

    route_placements = order.runtime_config["routing_result"]["placements"]
    compute_route = next(item for item in route_placements if item["task_node_id"] == "compute")
    assert compute_route["topology_node_id"] == "compute-1"
    assert compute_route["gpu_device"] == "0"

    inst_nodes = (
        await db_session.execute(
            select(TaskInstanceNode).where(TaskInstanceNode.instance_id == order.materialized_instance_id)
        )
    ).scalars().all()
    by_role = {node.env["TASK_ROLE"]: node for node in inst_nodes}
    assert by_role["compute"].env["TASK_TYPE"] == "low_latency_video_pipeline"
    assert by_role["compute"].env["TASK_MODALITY"] == "低时延转发模态"
    assert by_role["compute"].env["ROUTING_STRATEGY"] == "low_latency_forwarding"
    assert by_role["compute"].env["USE_GPU"] == "true"
    assert by_role["compute"].env["GPU_DEVICE"] == "0"
    assert by_role["compute"].gpu_id == "0"
    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    sink_node = next(item for item in order.routing_input_dag["nodes"] if item["task_node_id"] == "sink")
    assert sink_node["business_port"] == 9100
    assert sink_node["callback_url"] == "http://10.0.1.3:9100/callback"


@pytest.mark.asyncio
async def test_confirm_intent_auto_routes_when_internal_auto_enabled(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="internal_auto")
    headers, _user = await _auth_headers(client, db_session, username="auto-route-conversation-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "自动分配矩阵任务"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200, confirm_response.text
    body = confirm_response.json()
    assert body["status"] == "submitted"
    assert body["materialized_order_id"] == conversation_id
    assert body["latest_routing_request"]["status"] == "completed"

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.status == "materialized"
    assert order.routing_status == "completed"
    assert order.materialized_instance_id
    assert order.runtime_config["business_task"]["runtime_plan"]["routing_strategy"] == "resource_guarantee"
    assert order.runtime_config["routing_result"]["strategy"] == "resource_guarantee"
    assert order.runtime_config["routing_result"]["metadata"]["route_source"] == "platform_managed"
    assert order.runtime_config["routing_result"]["metadata"]["route_source_label"] == "系统自动分配"
    placements = order.runtime_config["routing_result"]["placements"]
    assert placements == [{"task_node_id": "compute", "topology_node_id": "compute-1", "gpu_device": "0"}]

    inst_nodes = (
        await db_session.execute(
            select(TaskInstanceNode).where(TaskInstanceNode.instance_id == order.materialized_instance_id)
        )
    ).scalars().all()
    assert [node.env["TASK_ROLE"] for node in inst_nodes] == ["compute"]


@pytest.mark.asyncio
async def test_confirm_intent_auto_route_skips_occupied_compute_gpu(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="internal_auto")
    headers, _user = await _auth_headers(client, db_session, username="auto-route-fallback-user")
    node_ids, template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    worker_b = (
        await db_session.execute(select(Node).where(Node.hostname == "compute-1"))
    ).scalar_one()
    worker_b.gpu_count = 1
    extra_compute = Node(
        hostname="compute-2",
        agent_address="http://127.0.0.1:8004",
        management_ip="10.0.0.4",
        business_ip="10.0.1.4",
        node_kind="worker",
        is_schedulable=True,
        is_routable=True,
        gpu_count=1,
    )
    db_session.add(extra_compute)
    await db_session.flush()

    occupied_instance = TaskInstance(
        template_id=template_id,
        name="占用 compute-1 gpu0 的历史工单",
        status=TaskStatus.RUNNING,
        deployment_mode=DeploymentMode.SCHEDULED,
        scheduled_start_time=datetime.utcnow() - timedelta(days=1),
        scheduled_end_time=datetime.utcnow() + timedelta(days=1),
    )
    db_session.add(occupied_instance)
    await db_session.flush()
    occupied_order = TaskOrder(
        id="occupied-compute-1-gpu0",
        template_id=template_id,
        name="占用 compute-1 gpu0 的历史工单",
        source_name="h1",
        destination_name="h2",
        business_start_time=datetime.utcnow() - timedelta(days=1),
        business_end_time=datetime.utcnow() + timedelta(days=1),
        deployment_mode=DeploymentMode.SCHEDULED,
        status=OrderStatus.MATERIALIZED,
        routing_status=RoutingStatus.COMPLETED.value,
        materialized_instance_id=occupied_instance.id,
        runtime_config={
            "routing_result": {
                "placements": [
                    {"task_node_id": "compute", "topology_node_id": "compute-1", "gpu_device": "0"},
                ],
            },
        },
    )
    db_session.add(occupied_order)
    await db_session.flush()

    create_response = await client.post("/api/conversations", json={"title": "自动分配避让"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )

    assert confirm_response.status_code == 200, confirm_response.text
    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    placements = order.runtime_config["routing_result"]["placements"]
    assert placements == [{"task_node_id": "compute", "topology_node_id": "compute-2", "gpu_device": "0"}]


@pytest.mark.asyncio
async def test_routing_result_requiring_network_ready_keeps_conversation_pending(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="external")
    headers, _user = await _auth_headers(client, db_session, username="network-ready-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "等待网络就绪"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200

    claim_response = await client.patch(f"/api/routing-orders/{conversation_id}/claim")
    assert claim_response.status_code == 200
    result_response = await client.post(
        f"/api/routing-orders/{conversation_id}/result",
        json={
            "strategy": "resource_guarantee",
            "placements": _standard_placements(),
            "require_network_ready": True,
        },
    )
    assert result_response.status_code == 200
    assert result_response.json()["routing_status"] == "network_binding_ready"

    detail_response = await client.get(f"/api/conversations/{conversation_id}", headers=headers)
    assert detail_response.status_code == 200
    assert detail_response.json()["status"] == "ready_to_submit"


@pytest.mark.asyncio
async def test_submit_after_network_ready_reuses_compute_only_order(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="external")
    headers, _user = await _auth_headers(client, db_session, username="submit-compute-only-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "网络就绪后提交"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200

    claim_response = await client.patch(f"/api/routing-orders/{conversation_id}/claim")
    assert claim_response.status_code == 200
    result_response = await client.post(
        f"/api/routing-orders/{conversation_id}/result",
        json={
            "strategy": "resource_guarantee",
            "placements": [{"task_node_id": "compute", "topology_node_id": "compute-1", "gpu_device": "0"}],
            "require_network_ready": True,
        },
    )
    assert result_response.status_code == 200
    assert result_response.json()["routing_status"] == "network_binding_ready"

    submit_response = await client.post(f"/api/conversations/{conversation_id}/submit", headers=headers)
    assert submit_response.status_code == 200, submit_response.text
    submit_body = submit_response.json()
    assert submit_body["order_id"] == conversation_id
    assert submit_body["instance_id"]
    assert submit_body["task_type"] == "high_throughput_matmul"

    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    assert order.runtime_config["platform_deployment"]["deployable_roles"] == ["compute"]
    inst_nodes = (
        await db_session.execute(
            select(TaskInstanceNode).where(TaskInstanceNode.instance_id == order.materialized_instance_id)
        )
    ).scalars().all()
    assert [node.env["TASK_ROLE"] for node in inst_nodes] == ["compute"]


@pytest.mark.asyncio
async def test_submit_after_network_ready_ignores_non_deployable_endpoint_placements(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    await _set_runtime_settings(db_session, benchmark_routing_mode="external")
    headers, _user = await _auth_headers(client, db_session, username="submit-extra-placements-user")
    _node_ids, _template_id = await _seed_business_fixture(client)
    catalog_response = await client.post(
        "/api/business-template-catalog",
        json={
            "task_type": "high_throughput_matmul",
            "modality": "high_throughput_compute",
            "template_id": _template_id,
            "source_node_name": "source",
            "compute_node_name": "compute",
            "sink_node_name": "sink",
        },
    )
    assert catalog_response.status_code == 200

    create_response = await client.post("/api/conversations", json={"title": "额外端点 placement"}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "矩阵乘法任务，从 h1 到 h2，1024阶矩阵，50批，现在开始跑2小时，资源保障策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 200

    claim_response = await client.patch(f"/api/routing-orders/{conversation_id}/claim")
    assert claim_response.status_code == 200
    result_response = await client.post(
        f"/api/routing-orders/{conversation_id}/result",
        json={
            "strategy": "resource_guarantee",
            "placements": _standard_placements(),
            "require_network_ready": True,
        },
    )
    assert result_response.status_code == 200

    submit_response = await client.post(f"/api/conversations/{conversation_id}/submit", headers=headers)
    assert submit_response.status_code == 200, submit_response.text
    order = (
        await db_session.execute(select(TaskOrder).where(TaskOrder.id == conversation_id))
    ).scalar_one()
    inst_nodes = (
        await db_session.execute(
            select(TaskInstanceNode).where(TaskInstanceNode.instance_id == order.materialized_instance_id)
        )
    ).scalars().all()
    assert [node.env["TASK_ROLE"] for node in inst_nodes] == ["compute"]
    runtime_placements = order.runtime_config["routing_result"]["placements"]
    assert {item["task_node_id"] for item in runtime_placements} == {"source", "compute", "sink"}


@pytest.mark.asyncio
async def test_conversation_ignores_user_supplied_video_latency_threshold(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session)

    create_response = await client.post("/api/conversations", json={}, headers=headers)
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "视频AI推理任务，从 h1 到 h2，720p视频，100帧，统计30帧，30fps，现在开始跑2小时，端到端时延低于 1ms"},
        headers=headers,
    )
    assert message_response.status_code == 200
    body = message_response.json()
    assert body["status"] == "drafting"
    assert body["latest_draft"]["parse_status"] == "valid"
    assert body["latest_draft"]["task_type"] == "low_latency_video_pipeline"
    assert body["latest_draft"]["business_objective"] == {
        "metric_key": "frame_latency_p90_ms",
        "operator": "<=",
        "unit": "ms",
    }


@pytest.mark.asyncio
async def test_user_video_conversation_uses_fixed_demo_profile(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session)

    create_response = await client.post("/api/conversations", json={}, headers=headers)
    conversation_id = create_response.json()["id"]
    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "视频AI推理任务，从 h1 到 h2，现在开始跑2小时，低时延策略"},
        headers=headers,
    )

    assert message_response.status_code == 200
    draft = message_response.json()["latest_draft"]
    assert draft["parse_status"] == "valid"
    assert draft["data_profile"]["measured_frames"] == 30
    assert draft["data_profile"]["frame_count"] == 100
    assert not any("参与统计帧数" in error for error in draft["validation_errors"] or [])


@pytest.mark.asyncio
async def test_user_video_conversation_defaults_missing_video_fps(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session)

    create_response = await client.post("/api/conversations", json={"title": "缺参数视频任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "视频AI推理任务，从 h1 到 h2，720p视频，100帧，现在开始跑2小时，低时延策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    body = message_response.json()
    assert body["latest_draft"]["task_type"] == "low_latency_video_pipeline"
    assert body["latest_draft"]["parse_status"] == "valid"
    assert body["latest_draft"]["data_profile"]["fps"] == 30
    assert body["latest_draft"]["data_profile"]["measured_frames"] == 30


@pytest.mark.asyncio
async def test_confirm_intent_rejects_invalid_video_fps(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "intent_parser_engine", "rule")
    headers, _user = await _auth_headers(client, db_session)

    create_response = await client.post("/api/conversations", json={"title": "非法参数视频任务"}, headers=headers)
    assert create_response.status_code == 200
    conversation_id = create_response.json()["id"]

    message_response = await client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"content": "视频AI推理任务，从 h1 到 h2，720p视频，100帧，统计30帧，30fps，现在开始跑2小时，低时延策略"},
        headers=headers,
    )
    assert message_response.status_code == 200
    assert message_response.json()["latest_draft"]["parse_status"] == "valid"

    patch_response = await client.patch(
        f"/api/conversations/{conversation_id}/draft",
        json={"data_profile": {"frame_count": 100, "measured_frames": 30, "resolution": "720p", "fps": 0}},
        headers=headers,
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["latest_draft"]["parse_status"] == "incomplete"

    confirm_response = await client.post(
        f"/api/conversations/{conversation_id}/confirm-intent",
        headers=headers,
    )
    assert confirm_response.status_code == 400
    assert "fps" in "；".join(confirm_response.json()["detail"]["validation_errors"])
    assert "1-240" in "；".join(confirm_response.json()["detail"]["validation_errors"])
