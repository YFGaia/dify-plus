# Dify-Plus Web 与系统管理

Dify-Plus 的应用使用、应用开发和系统管理共用 Dify Web 与 Flask API。管理员在 Console 的「系统管理」中管理 Community 工作空间、企业集成、用户额度和代码执行权限。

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

Community 个人额度限制账号跨空间的使用量。费用归应用所属空间。Dify 订阅计划独立。管理员设置的是总额度，已用额度保留；余额为总额度减去已用额度。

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

Community 初始化空间的实际 owner 或 admin 可在左上角工作空间菜单或「系统管理 → 工作空间管理」创建空间。输入空间名称。所有者邮箱留空时由创建者担任 owner，也可指定唯一的已激活账号。指定他人时，创建者不会自动加入。创建后列表刷新，当前空间不变。新空间不获得实例管理权限。请核对空间月预算及所有者邮箱对应的完整沙箱授权。

#### 管理现有空间

在 `/system-manage-extend/workspaces` 按名称、ID、所有者姓名或邮箱搜索。重置后回到第一页。目录显示未加入的空间。查看目录不会授予应用或知识库访问权。

- 「编辑」支持改名。非初始化空间可选择正常或已归档，查看成员、应用、已启用的定时触发器和 API 密钥数量，确认影响后保存。若其他管理员已变更状态，刷新目录后再操作。
- 非初始化空间的「编辑」还可控制邀请成员和所有权转移。默认均允许。关闭邀请后，成员设置及系统管理目录均不能新增成员。关闭转移后，所有者不能自助转移，平台管理员仍可直接转移。开启开关仍需满足角色和套餐要求。
- 「显示成员」按页列出账号、邮箱和本地角色。「加入成员」仅在上游 RBAC 关闭且目标为其他正常空间时可用。输入已有活跃账号的邮箱，选择允许的非 owner 角色。不能添加自己，不能覆盖已有成员角色。移除成员继续在目标空间内办理。
- 「转移所有者」供平台管理员直接使用。仅支持关闭上游 RBAC 的非初始化正常空间。新所有者必须是已有活跃成员，不能是操作人。核对新旧所有者后确认。旧所有者降为普通成员，空间费用归属和用量不变，完整沙箱授权随其邮箱重新判断。此操作独立于所有者自助转移开关，系统记录审计。
- 「预算与用量」按月列出正费用笔数、USD 支出、个人及 Key 用量和应用费用前十名。总额包括榜外应用及推荐问题的实际正费用。未定价音频、模型调用分别计次。后者包括有 token 但未返回有效正价的调用，也包含免费调用。两项均不增加支出。只有正常空间的本月页面可编辑每月上限。调整上限保留已用金额，在途超额时剩余可为负。
- 「资源与插件」显示上传文件记录、字节数及各类凭据数量。记录大小不代表存储物理占用。关闭上游 RBAC 后，可为正常空间设置谁能安装插件、允许安装和升级哪些插件。白名单按 `author/name` 精确匹配，不含版本，最多 500 个不同 ID。关闭白名单不额外限制，开启后留空则全部禁止。原有安装权限、来源及签名限制仍生效，已安装插件不会因此卸载。
- 「跨空间凭据授权」由初始化空间统一授予和撤销使用权。适用条件见下文。
- 「管理审计」按时间、操作人、动作筛选当前目标空间的成功管理变更。默认查询近 90 天。结果不显示原始内容或 IP。
- 「退出预检」显示实时数量、自动阻塞项和人工检查项。普通归档保留授权关系。非初始化空间归档且无未完成工作流后，逐项核验并输入空间 ID，才可退出。退出保留数据并撤销关联的跨空间凭据授权。已退出空间禁止普通编辑，须对比数量基线、确认恢复事项并输入 ID 后专门恢复。授权需重新授予。详见[退出与恢复检查单](./plans/workspace-exit.md)。
- 归档保留成员和数据，限制进入及新请求。已派发任务可能继续执行，恢复后到期计划可能运行。高风险操作前先暂停相关调度、核对外部调用及密钥。

源码见[空间目录](../../web/app/routes/console/system-manage-extend/workspaces/page.tsx)和[管理权限](../../web/features/system-management/access.ts)。

#### 跨空间凭据授权

1. 在 Community 关闭上游 RBAC。源空间固定为实例初始化空间。在另一正常空间的行菜单中进入「跨空间凭据授权」。两端须安装同一已验证签名的 Marketplace 插件，版本及校验值均须一致。
2. 选择可用的供应商、模型或工具凭据。运行时仅支持官方插件的预定义 LLM、文本向量、重排模型，以及 Google、Tavily 搜索 API Key。私有凭据、OAuth、任意 HTTP 工具和自定义模型不在范围内。已保存授权仍须通过调用时检查。
3. 使用目标应用验证调用。目标空间原有本地配置优先。授权不复制凭据到目标空间，也不转移应用费用。撤销后，依赖该授权的新调用可能失败。归档后仍可撤销。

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
