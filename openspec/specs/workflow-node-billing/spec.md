# workflow-node-billing Specification

## Purpose

Record the cost of each successful workflow or chatflow LLM execution once for its admitted payer and associated app key, without changing the workflow result.

## Requirements

### Requirement: workflow 节点成功事件 SHALL 派发计费任务

`api/core/app/workflow/layers/persistence.py` 的 `_handle_node_succeeded` SHALL 在节点执行成功时，构造包含 `created_by_role`（按 `UserFrom.ACCOUNT`/`UserFrom.END_USER` 映射为 `CreatorUserRole`）与 `workflow_run_id`（来自 `self._workflow_execution.id_`）的 domain execution dict，并调用 `update_account_money_when_workflow_node_execution_created_extend.delay(...)` 异步派发计费任务，行为与 `origin/main`（约 L290-302）等价。派发 MUST 为异步（`.delay`），扣费计算与失败重试由 Celery 任务自身负责（任务定义 `queue="extend_high"`、`max_retries=3`），任务执行失败 MUST NOT 影响 workflow 主流程结果。

#### Scenario: LLM 节点成功后账号额度被扣减

- **WHEN** 通过 Console 调试或 Service API 运行一个包含 LLM 节点的 workflow 且节点执行成功
- **THEN** `extend_high` 队列收到一条 `update_account_money_when_workflow_node_execution_created_extend` 任务，任务消费后对应账号在 `account_money_extend.used_quota` 上产生增量

#### Scenario: chatflow 的 LLM 节点同样触发扣费

- **WHEN** 运行 advanced-chat（chatflow）应用且其中 LLM 节点执行成功
- **THEN** 同样经 `persistence.py` 挂点派发计费任务并产生 `used_quota` 增量

#### Scenario: 扣费任务失败不影响 workflow 结果

- **WHEN** 计费 Celery 任务在 worker 侧执行失败
- **THEN** 任务按自身 `max_retries=3` 策略重试，workflow 节点执行结果与运行状态不受影响

### Requirement: A successful LLM execution is billed once

Each successful LLM execution with a positive cost and an admitted payer SHALL count once toward personal usage and any associated key's daily, monthly and cumulative usage. Replaying a delivery SHALL NOT change those amounts.

#### Scenario: Redelivery after successful billing

- **WHEN** the same completed execution is delivered again
- **THEN** the payer and linked key retain their first charge only

#### Scenario: Distinct executions of the same node

- **WHEN** a loop runs the same LLM node twice or another run executes it again
- **THEN** each distinct successful execution contributes its own cost

#### Scenario: Retry after a failed charge

- **WHEN** a charge fails before completion and the same execution is processed again
- **THEN** the failed attempt leaves no partial usage and a successful retry records one charge
