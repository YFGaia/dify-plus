"""Exercise the workflow handoff and the worker against the same real receipt table."""

from decimal import Decimal

import pytest
from dify_agent.protocol.snapshot import SessionSnapshot
from kombu.exceptions import OperationalError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from clients.agent_backend import AgentBackendRunSucceededInternalEvent
from core.app.entities.app_invoke_entities import UserFrom
from core.workflow.nodes.agent_v2.output_adapter import WorkflowAgentOutputAdapter
from enums import DeploymentEdition
from extensions.ext_database import db
from graphon.engine_events import GraphRunStartedEvent, NodeRunStartedEvent, NodeRunSucceededEvent
from graphon.enums import BuiltinNodeTypes
from graphon.model_runtime.entities.llm_entities import LLMUsage
from graphon.node_events import NodeRunResult
from models.account_money_extend import AccountMoneyExtend
from models.billing_receipt_extend import BillingReceiptExtend
from models.model import App
from services import workflow_persistence as persistence
from tasks.extend.update_account_money_when_workflow_node_execution_created_extend import (
    update_account_money_when_workflow_node_execution_created_extend as task,
)
from tests.helpers.unit.config_override import apply_config_overrides
from tests.helpers.unit.model_factories import make_app
from tests.unit_tests.services.test_workflow_persistence import _make_layer, _naive_utc_now, _start_billable_node


def _succeed(node_type: str, result: NodeRunResult) -> None:
    layer, _, _, _ = _make_layer(user_from=UserFrom.ACCOUNT, node_run_indices={"exec": 1})
    layer.on_event(GraphRunStartedEvent())
    started = _naive_utc_now()
    layer.on_event(
        NodeRunStartedEvent(id="exec", node_id="node", node_type=node_type, start_at=started, node_title="node")
    )
    success = NodeRunSucceededEvent(
        id="exec",
        node_id="node",
        node_type=node_type,
        start_at=started,
        node_run_result=result,
    )
    layer.on_event(success)
    layer.on_event(success)


@pytest.mark.parametrize("node_type", ["agent", "knowledge-retrieval", "knowledge-retrieval-v2"])
@pytest.mark.parametrize(
    "edition", [DeploymentEdition.COMMUNITY, DeploymentEdition.CLOUD, DeploymentEdition.ENTERPRISE]
)
def test_terminal_model_cost_is_independent_of_structured_outputs(
    sqlite_session: Session, monkeypatch: pytest.MonkeyPatch, node_type: str, edition: DeploymentEdition
) -> None:
    apply_config_overrides(monkeypatch, DEPLOYMENT_EDITION=edition)
    sqlite_session.add(make_app(app_id="app", tenant_id="tenant"))
    sqlite_session.commit()
    monkeypatch.setattr(db, "session", sqlite_session)
    deliveries: list[dict[str, object]] = []
    monkeypatch.setattr(task, "delay", deliveries.append)
    if node_type == BuiltinNodeTypes.AGENT:
        result = WorkflowAgentOutputAdapter().build_success_result(
            event=AgentBackendRunSucceededInternalEvent(
                run_id="backend",
                output={"usage": {"total_price": "999"}},
                usage={"total_price": "0.25", "currency": "USD"},
                session_snapshot=SessionSnapshot(layers={}),
            ),
            inputs={},
            process_data={},
            metadata={},
        )
    else:
        result = NodeRunResult(llm_usage=LLMUsage.from_metadata({"total_price": "0.25", "currency": "USD"}))
    _succeed(node_type, result)
    if edition != DeploymentEdition.COMMUNITY:
        assert not deliveries
        return
    [payload] = deliveries
    assert payload["llm_usage"] == {"total_price": "0.25", "currency": "USD"}
    assert "outputs" not in payload
    task.run(payload)
    task.run(payload)
    receipt = sqlite_session.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.charge_key, receipt.tenant_id, receipt.price_usd) == (
        "workflow:run-id:exec",
        "tenant",
        Decimal("0.25"),
    )
    assert sqlite_session.scalar(select(AccountMoneyExtend.used_quota)) == Decimal("0.25")


@pytest.mark.parametrize(
    ("node_type", "cost"),
    [
        ("agent", "1"),
        ("tool", "1"),
        ("loop", "1"),
        ("iteration", "1"),
        ("knowledge-retrieval", "0"),
        ("knowledge-retrieval-v2", "-1"),
    ],
)
def test_legacy_agents_containers_and_unpriced_results_are_never_billed(
    monkeypatch: pytest.MonkeyPatch, node_type: str, cost: str
) -> None:
    deliveries: list[dict[str, object]] = []
    monkeypatch.setattr(task, "delay", deliveries.append)
    _succeed(
        node_type,
        NodeRunResult(
            outputs={"usage": {"total_price": "999"}}, llm_usage=LLMUsage.from_metadata({"total_price": cost})
        ),
    )
    assert not deliveries


@pytest.mark.parametrize("failure", [OperationalError, OSError])
def test_lost_broker_acknowledgements_settle_once_in_an_independent_transaction(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    failure: type[Exception],
) -> None:
    sqlite_session.add(make_app(app_id="app", tenant_id="tenant"))
    sqlite_session.commit()
    sqlite_session.add(make_app(app_id="pending"))
    deliveries: list[dict[str, object]] = []

    def lost_ack(payload: dict[str, object]) -> None:
        deliveries.append(payload)
        raise failure("lost delivery acknowledgement")

    monkeypatch.setattr(db, "session", sqlite_session)
    monkeypatch.setattr(persistence.session_factory, "get_session_maker", lambda: sqlite_session_factory)
    monkeypatch.setattr(task, "delay", lost_ack)
    layer, success = _start_billable_node()
    layer.on_event(success)
    layer.on_event(success)
    assert len(deliveries) == 2
    assert deliveries[0] == deliveries[1]
    assert not layer._failed_billing_dispatches
    with sqlite_session_factory() as reader:
        assert reader.get(App, "pending") is None
        assert reader.scalars(select(BillingReceiptExtend)).one().price_usd == 1
    assert sqlite_session.new
    sqlite_session.rollback()
    for payload in deliveries:
        task.run(payload)
    assert sqlite_session.scalars(select(AccountMoneyExtend)).one().used_quota == 1
    assert sqlite_session.scalars(select(BillingReceiptExtend)).one().price_usd == 1


@pytest.mark.parametrize("edition", [DeploymentEdition.CLOUD, DeploymentEdition.ENTERPRISE])
def test_other_editions_keep_the_original_broker_retry_behavior(
    monkeypatch: pytest.MonkeyPatch, edition: DeploymentEdition
) -> None:
    apply_config_overrides(monkeypatch, DEPLOYMENT_EDITION=edition)
    deliveries: list[dict[str, object]] = []

    def unavailable(payload: dict[str, object]) -> None:
        deliveries.append(payload)
        raise OperationalError("broker unavailable")

    monkeypatch.setattr(task, "delay", unavailable)
    monkeypatch.setattr(persistence.session_factory, "get_session_maker", lambda: pytest.fail("unexpected fallback"))
    layer, success = _start_billable_node()
    layer.on_event(success)
    assert len(deliveries) == 2
    assert layer._failed_billing_dispatches == {success.id}


def test_fallback_rolls_back_failed_usage_and_allows_replay(
    sqlite_session: Session,
    sqlite_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sqlite_session.add(make_app(app_id="app", tenant_id="tenant"))
    sqlite_session.connection().exec_driver_sql(
        "CREATE TRIGGER fail_limit BEFORE INSERT ON account_money_extend "
        "BEGIN SELECT RAISE(ABORT, 'usage write failed'); END"
    )
    sqlite_session.commit()

    def unavailable(_payload: dict[str, object]) -> None:
        raise OperationalError("broker unavailable")

    monkeypatch.setattr(persistence.session_factory, "get_session_maker", lambda: sqlite_session_factory)
    monkeypatch.setattr(task, "delay", unavailable)
    layer, success = _start_billable_node()
    layer.on_event(success)
    assert layer._failed_billing_dispatches == {success.id}
    assert "Failed to enqueue billing" in caplog.text
    assert sqlite_session.scalar(select(BillingReceiptExtend)) is None
    sqlite_session.connection().exec_driver_sql("DROP TRIGGER fail_limit")
    sqlite_session.commit()
    layer.on_event(success)
    assert not layer._failed_billing_dispatches
    assert sqlite_session.scalars(select(BillingReceiptExtend)).one().price_usd == 1
    assert sqlite_session.scalars(select(AccountMoneyExtend)).one().used_quota == 1


@pytest.mark.parametrize("node_type", ["llm", "agent", "knowledge-retrieval", "knowledge-retrieval-v2"])
def test_unpriced_leaf_is_dispatched_once_and_can_be_priced_later(
    node_type: str, monkeypatch: pytest.MonkeyPatch, sqlite_session: Session
) -> None:
    sqlite_session.add(make_app(app_id="app", tenant_id="tenant"))
    sqlite_session.commit()
    monkeypatch.setattr(db, "session", sqlite_session)
    deliveries: list[dict[str, object]] = []
    monkeypatch.setattr(task, "delay", deliveries.append)
    layer, _, _, _ = _make_layer(user_from=UserFrom.END_USER, node_run_indices={"exec": 1})
    layer.on_event(GraphRunStartedEvent())
    started = _naive_utc_now()
    layer.on_event(
        NodeRunStartedEvent(id="exec", node_id="node", node_type=node_type, start_at=started, node_title="node")
    )
    for price in ("0", "0", "0.25", "0.25"):
        result = NodeRunResult(
            outputs={"usage": {"prompt_tokens": 33, "completion_tokens": 8, "total_price": price}}
            if node_type == "llm"
            else {},
            llm_usage=LLMUsage.empty_usage()
            if node_type == "llm"
            else LLMUsage.from_metadata({"total_tokens": 41, "total_price": price}),
        )
        layer.on_event(
            NodeRunSucceededEvent(
                id="exec",
                node_id="node",
                node_type=node_type,
                node_version="2",
                start_at=started,
                node_run_result=result,
            )
        )
    initial, corrected = deliveries
    task.run(initial)
    assert sqlite_session.scalars(select(BillingReceiptExtend)).one().price_usd == 0
    task.run(corrected)
    task.run(initial)
    receipt = sqlite_session.scalars(select(BillingReceiptExtend)).one()
    assert (receipt.charge_key, receipt.price_usd, receipt.payer_account_id) == (
        "workflow:run-id:exec",
        Decimal("0.25"),
        None,
    )
    assert sqlite_session.scalar(select(AccountMoneyExtend)) is None
