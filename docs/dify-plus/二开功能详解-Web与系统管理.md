# Dify-Plus Web 与系统管理

Dify-Plus 的应用使用、应用开发和系统管理共用 Dify Web 与 Flask API。管理员在 Console 的「系统管理」中配置企业集成、用户额度和代码执行权限。

本文介绍当前用户可访问的二开功能。后端计费、身份规则和接口语义见[后端与数据层说明](./二开功能详解-后端与数据层.md)，运行配置见[部署配置与运维说明](./二开部署配置与运维说明.md)。

## 应用访问权限

在 Community 且 `RBAC_ENABLED=false` 时，当前空间的 `owner` 或 `admin` 可以管理本空间应用。进入应用侧栏「访问权限」或打开「设置 → 角色与权限 → 角色」选择应用。即使失去应用查看权，仍可从设置页修复策略。该入口只显示管理所需的应用信息和成员权限，不授予内容访问权。

1. 核对空间和应用。选择「按角色权限」沿用原规则，或选择「全部成员」「仅指定成员」。全部成员包含以后加入的有效成员。仅指定成员时，空名单会阻止所有人访问。
2. 搜索成员，按人选择权限集。筛选或翻页不会清空其他页的选择。可在「权限集」页查看固定动作。预览显示原角色上限、最终权限和受阻动作。
3. 首次可选择「试算，不改变实际权限」并保存。确认影响人数和[渠道检查结果](./二开功能详解-后端与数据层.md#应用访问权限)后，选择启用限制，重新预览并确认。若版本或成员发生变化，重新加载后再操作。
4. 启用后不能切回试算。紧急时选择「冻结，仅允许修复」。恢复历史版本前需选择原因并重新预览。改回「按角色权限」可能扩大访问范围，确认后再保存。

| 固定权限集 | 在原空间角色允许范围内可做的操作 |
| --- | --- |
| 按角色权限 | 沿用原角色可用动作 |
| 使用者 | 使用已发布应用 |
| 审阅者 | 在工作室查看应用 |
| 开发者 | 使用、查看、调试和编辑 |
| 发布者 | 查看并发布已保存的工作流 |
| 运维人员 | 查看应用与允许访问的日志 |
| 无权限 | 拒绝该成员的应用访问 |

**成员权限复核**。在「设置 → 角色与权限」的应用权限页面选择成员。列表包含无权限的应用。按应用名搜索，或只看允许发布、导出或管理的应用。试算中的规则不改变复核结果。各渠道还会检查登录、发布状态等条件。

**授权变更记录**。按应用或操作人筛选，展开版本查看成员授权前后差异。操作人筛选只列当前活跃成员。已离开成员以账号尾号显示。已删除应用的记录在「全部应用」中以应用 ID 尾号显示，不能进入管理。选择管理按钮回到应用，按原流程预览和确认恢复。两张报表均为只读。

普通成员即使被选为开发者也不能编辑。已有受控应用仅允许具备使用权的当前空间成员登录使用。相关界面位于 [应用权限组件](../../web/app/components/app/access-config/plus/) 和[设置页](../../web/app/components/header/account-setting/roles-and-permissions-page/index.tsx)。

[试算界面](./images/resource-access-shadow.png) · [授权预览](./images/resource-access-preview.png) · [发布确认](./images/resource-access-publisher.png) · [开发者试运行](./images/resource-access-developer.png)

## 应用中心与模板共享

应用中心位于 `/explore/apps-center-extend`，展示本空间拥有且当前账号可访问的已发布应用。应用卡片展示名称、图标、类型与说明，用户可通过“新建对话”进入对应的已安装应用。列表保持服务端的使用量排序，支持分类、标签、名称或说明关键词筛选；同一个应用具有多个标签时，筛选后的卡片按应用 ID 去重。

未受控应用的开发者可在工作室应用卡片菜单中“同步到应用模板”或“取消同步”，供其他用户按权限从模板创建独立应用。此操作要求当前用户具有工作区管理权限，同时满足二开管理与工作区权限，且已取得应用的同步状态；普通应用使用者不具有模板发布权限。

侧栏的「已发布应用」打开 `/published-apps`，可查看、排序或置顶当前空间的已发布安装。升级前从其他空间安装的应用仍从这里访问，受当前账号的可见权限约束。1.21.1 已移除手动安装和卸载操作。

| 能力 | 当前源码入口 |
| --- | --- |
| 应用路由与深链 | `web/app/routes/router.ts`、`web/app/routes/auth.routes.ts`、`web/app/routes/console.routes.ts` |
| 应用个人统计页 | `web/app/routes/console/app-detail/overview/user-overview-extend.route.tsx` |
| 应用中心页面 | `web/app/routes/console/apps-center-extend.route.tsx` |
| 分类、标签、关键词筛选 | `web/app/components/explore/app-list-center-extend/index.tsx` |
| 应用卡片、新建对话 | `web/app/components/explore/app-card-extend/index.tsx` |
| 已安装应用查询与排序保留 | `web/service/use-explore.ts`、`web/service/explore.ts` |
| 模板同步操作与确认 | `web/app/components/apps/app-card/interactions.tsx` |
| 应用目录同步状态 | `web/app/components/apps/app-list-catalog.tsx` |
| 主导航与个人余额 | `web/app/components/main-nav/index.tsx` |

## 企业 SSO 与登录

### Casdoor 统一身份认证

登录页通过服务端公开的 Casdoor 展示接口判断入口是否可用，使用配置的按钮名称发起企业 SSO 登录。授权和回调由后端承接，Web 不读取 Client Secret，也不把授权码或访问令牌作为结果页的展示内容。登录结果页 `/signin/casdoor-result` 提供登录结果与必要提示。

Casdoor SSO 配置支持工作区角色映射，让通过企业认证的用户进入对应工作区。角色映射按工作区选择目标，支持 `admin`、`editor`、`normal`，单份配置最多 100 条映射，不能通过映射赋予 `owner`。

同一绑定用户此前被 Dify 移除后，重新命中已启用的显式角色映射可在登录时恢复对应空间及角色；默认普通成员兜底不会触发恢复，现存人工角色覆盖仍保留。恢复条件及排障方法见[Casdoor SSO 配置指南](./Casdoor-SSO配置指南.md)。

| 能力 | 当前源码入口 |
| --- | --- |
| 普通登录入口 | `web/app/routes/auth/signin/normal-form.tsx`、`web/features/casdoor/signin/entry.tsx` |
| SSO 授权与回调 | `api/controllers/console/auth/casdoor_extend.py` |
| 登录结果 | `web/features/casdoor/signin-result/index.tsx` |
| 工作区角色映射 | `web/features/casdoor/configuration-form/workspace-mappings.tsx` |

### Web App 访问认证

应用的 Web App 访问卡片提供“访问认证”开关，默认开启。未受控应用在 Web App 已运行且当前成员有编辑权限时可切换。受控应用不能关闭登录要求。

开启时，访问遵循平台账号和应用访问权限要求；关闭可允许匿名访问，但仍需满足 Web App 已发布、可运行等条件。组织成员、指定成员组与外部成员 SSO 采用对应的 Web App 登录流程。登录回跳目标经过校验后才用于导航。

源码：`web/app/components/app/access-point/built-in-access-points/web-app-card.tsx`、`web/service/webapp-auth.ts`、`web/app/routes/webapp/webapp-signin/signin.route.tsx`。

## 个人余额与应用 API Key 限额

主导航展示个人已用额度、总额度与余额。金额来自 `/account/money`，按系统配置的汇率换算成人民币显示，并对余额较低等情况提示。未取得有效账号、额度或汇率，或者总额度为零时不展示余额组件。

个人额度是 Dify-Plus 的使用余额，不是 Dify 订阅计划额度。管理员设置的是总额度，已用额度保留；余额为总额度减去已用额度。

应用 API Key 弹窗支持：

- 创建密钥时填写用途描述和日、月限额；描述最多 50 个字符。
- 编辑现有应用密钥的描述和限额。
- 查看累计用量、当日用量、当月用量及相应限额。
- 复制或删除密钥，按应用权限控制可用操作。

日、月限额接受非负数，`-1` 表示不限额；`0` 是零额度限制。累计用量 `accumulated_quota` 仅作统计，不是终身消费上限。日、月限额表单适用于应用密钥，不应套用到知识库或环境密钥。

源码：`web/app/components/main-nav/components/account-money-extend.tsx`、`web/app/components/api-key/app-quota-form.tsx`、`web/app/components/api-key/api-key-table.tsx`、`web/app/components/base/param-item/day-limit-item-extend.tsx`、`web/app/components/base/param-item/month-limit-item-extend.tsx`。

## 会话上下文控制

经典聊天应用配置提供记忆上下文数量控制，可用滑杆或数字输入设置保留数量。默认 5，最小 1，最大 20，分别由 `NEXT_CONTEXT_RETENTION_DEFAULT_COUNT`、`NEXT_CONTEXT_RETENTION_MIN_COUNT`、`NEXT_CONTEXT_RETENTION_MAX_COUNT` 控制。界面关闭数量控制时使用后端约定值 `999`。

会话中显示已清除上下文的分界标记，用户可恢复对应分界。上下文记录通过当前 Console 会话查询，匿名 Web App 没有 Console 会话时不会发起受保护的上下文读写。

源码：`web/app/components/app/configuration/retention-number-extend/index.tsx`、`web/app/components/base/chat/chat/index.tsx`、`web/service/message-context-extend.ts`。

## 原生系统管理

系统管理位于 `/system-manage-extend`，默认进入系统集成页。系统管理权限由服务端认定：当前工作区必须是数据库固定关联的初始化工作区，且当前用户在该工作区的实际角色是 `owner` 或 `admin`。其他工作区的 owner/admin 不自动获得全局管理权限。导航、页面布局和后端接口共同检查权限；Casdoor 配置还需要服务端授予 `can_manage_casdoor`。

权限源码：`web/features/system-management/access.ts`、`web/features/casdoor/management-access/use-casdoor-management-access.ts`、`web/app/routes/console/system-manage-extend/layout.tsx`、`api/controllers/console/system_manage_extend.py`、`api/services/system_management_access_service_extend.py`。

### 创建额外工作空间

在 Community 部署中，切换到初始化空间，打开左上角工作空间菜单，选择「创建工作空间」。仅该空间的实际 owner 或 admin 可操作。输入名称并创建，列表会刷新。创建者是新空间的 owner，当前空间不自动切换。新空间不会取得实例系统管理权限。需要继续创建时请回到初始化空间。

源码：`web/app/components/main-nav/components/create-managed-workspace.tsx`、`web/features/system-management/access.ts`。

### 系统集成

`/system-manage-extend/system-integration` 包含 Casdoor、钉钉和 OAuth2 标签页，标签保存在 URL 的 `tab` 参数中。

| 集成 | 配置与交互 | 当前源码入口 |
| --- | --- | --- |
| Casdoor | 浏览器访问地址、组织、应用、Client ID、Secret；高级后端地址与 issuer；工作区角色映射；保存、测试登录和启用/停用 | `web/features/casdoor/configuration-form/` |
| 钉钉 | 扫码创建或授权、手动凭证两个入口；连接测试、真实登录诊断、显式账号绑定与验证后启用 | `web/app/routes/console/system-manage-extend/system-integration/dingtalk-config.tsx` |
| 钉钉邮箱查询 | 可选查询 URL、GET/POST、用户 ID 参数名、结果路径、认证方式、请求头与请求体；使用指定测试用户 ID 测试邮箱查询 | 同上 |
| OAuth2 | 启用状态、Client ID/Secret、服务器/授权/Token/用户信息/退出地址、scope、按钮名称和回调地址；保存与连接测试 | `web/app/routes/console/system-manage-extend/system-integration/oauth2-config.tsx` |

Casdoor 配置区分草稿和生效版本。保存草稿后可测试登录；启用需要服务端确认指定版本的验证与测试结果。并发修改、保存结果无法确认或读取失败时，页面要求刷新重新核对。Secret 输入为空表示保留既有 Secret，已保存 Secret 不回填到表单。

SSO 回调地址由配置区提供，需与 Casdoor 应用登记的回调地址一致。工作区角色映射为登录用户指定可进入的目标工作区和角色。

### 用户额度管理

`/system-manage-extend/quota-management` 提供按成员名或邮箱搜索的用户列表，展示使用排名、头像、成员、邮箱、已用额度、总额度和余额，金额单位为 USD。支持分页和 10/30/50/100 条每页选择。

管理员可修改用户总额度为非负数，提交成功后刷新列表。额度管理面向账号个人余额，不能理解为工作区订阅计划管理。

源码：`web/app/routes/console/system-manage-extend/quota-management/page.tsx`、`web/service/console/policies/system-manage-extend.ts`。

### 代码执行控制

`/system-manage-extend/code-execution-control` 管理代码节点完整执行环境授权名单。管理员通过工作区 owner 邮箱新增授权项，查看邮箱和创建时间，并通过确认弹窗删除授权项。后端以运行工作区的 owner 邮箱匹配名单，并据此选择 `sandbox-full` 完整执行端点；页面保存失败或缓存投影未同步时会给出相应提示。

此功能依赖部署中实际配置完整执行环境，添加名单本身不会部署或启动 `sandbox-full`。

源码：`web/app/routes/console/system-manage-extend/code-execution-control/page.tsx`、`web/service/console/policies/system-manage-extend.ts`、`api/core/workflow/nodes/code/control_extend.py`。

## 功能截图与维护

![应用中心](./images/apps-center.png)

![应用 API 密钥日/月限额](./images/api-key-quota.png)

![Casdoor SSO 配置（已脱敏）](./images/casdoor-configuration.png)

![用户额度管理（已脱敏）](./images/account-quota.png)

![Web App 访问认证（已脱敏）](./images/webapp-access.png)

![代码执行控制（已脱敏）](./images/code-execution-control.png)

功能截图随根目录 [README](../../README.md) 的功能展示维护。截图应来自真实页面，使用演示数据或不可逆遮挡；Casdoor/OAuth2 地址、组织、Client ID、账号、邮箱、密码、Secret、Token 与密钥都需要检查。密码输入框的圆点遮罩不能代替对页面其他敏感字段的检查。

新增功能说明时，应先核对实际路由、生产挂载点和后端权限。仅存在源码文件的旧组件或未挂载组件不构成可用页面。本文以当前可访问入口为范围，Casdoor 说明聚焦 SSO 集成。
