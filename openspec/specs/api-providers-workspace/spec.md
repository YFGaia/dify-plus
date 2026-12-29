# api-providers-workspace Specification

## Purpose

Keep provider packages and fork dependencies available to the API and its workers in local and container environments.

## Requirements

### Requirement: fork 引用的 vdb import 路径修正

上游把 `api/core/rag/datasource/vdb/` 的 66 个具体 provider 迁至 `api/providers/vdb/*`（`api/core/rag/datasource/vdb/` 仅保留基类/工厂/注册表）。fork 代码中引用旧具体 provider 路径的 import SHALL 全部修正为新路径；合并后 MUST 无孤儿 import。

#### Scenario: 应用可加载

- **WHEN** 执行 `uv run --project api python -c "from app_factory import create_app; create_app()"`
- **THEN** 无 ImportError/ModuleNotFoundError，应用工厂创建成功

#### Scenario: 无旧路径残留引用

- **WHEN** 扫描 fork 侧代码对已迁移 provider 模块的 import
- **THEN** 不存在指向 `api/core/rag/datasource/vdb/` 下已迁走 provider 的引用

### Requirement: API workspace runtime and dependencies

The API workspace SHALL support Python 3.13.x. Installing from the checked-in lockfile SHALL make the vector database providers, tracing providers, local Dify Agent package and fork dependencies available to the API.

#### Scenario: Synchronize local dependencies

- **WHEN** a developer synchronizes the API workspace from the lockfile with Python 3.13
- **THEN** the API environment contains the workspace packages and fork dependencies

#### Scenario: Run API unit tests

- **WHEN** a developer runs the API unit tests in the synchronized environment
- **THEN** tests can load the provider and fork dependencies

### Requirement: Fork API image dependencies

The fork API image SHALL provide Python 3.13.x and the locked dependencies needed by the API and workers.

#### Scenario: Build and start the API image

- **WHEN** an operator builds the fork API image and starts the API and workers with the fork deployment configuration
- **THEN** both services can load the provider packages and fork dependencies from the image
