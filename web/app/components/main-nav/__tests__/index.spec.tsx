import type { CloudPlan } from '@dify/contracts/api/console/features/types.gen'
import type { GetVersionResponse } from '@dify/contracts/api/console/version/types.gen'
import type {
  GetWorkspacesCurrentSummaryResponse,
  TenantListItemResponse,
} from '@dify/contracts/api/console/workspaces/types.gen'
import type { ReactNode } from 'react'
import type { UserProfileWithMeta } from '@/features/account-profile/client'
import type { ConsoleStateFixture } from '@/test/console/state-fixture'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createStore, Provider as JotaiProvider } from 'jotai'
import { queryClientAtom } from 'jotai-tanstack-query'
import Cookies from 'js-cookie'
import { NuqsTestingAdapter } from 'nuqs/adapters/testing'
import { DETAIL_SIDEBAR_COOKIE_NAME } from '@/app/components/detail-sidebar/cookie'
import { LEARN_DIFY_HIDDEN_STORAGE_KEY } from '@/app/components/explore/learn-dify/storage'
import { GotoAnything } from '@/app/components/goto-anything'
import { ACCOUNT_SETTING_TAB } from '@/app/components/header/account-setting/constants'
import {
  stepByStepTourChecklistMinimizedAtom,
  stepByStepTourSessionAtom,
  stepByStepTourSkipRecoveryVisibleAtom,
} from '@/app/components/step-by-step-tour/state'
import { toast } from '@/app/notifications'
import SystemManageLayout from '@/app/routes/console/system-manage-extend/layout'
import { getWorkspaceRoleFlags } from '@/context/app-context-normalizers'
import { userProfileQueryOptions } from '@/features/account-profile/client'
import { loginConfigQueryOptions } from '@/features/system-features/client'
import { consoleQuery } from '@/service/console'
import { TEST_WORKSPACE_ID } from '@/test/console/ids'
import { createConsoleQueryClient } from '@/test/console/query-data'
import { renderWithConsoleQuery as renderWithoutPricingWithoutRouter } from '@/test/console/render'
import { createSystemFeaturesFixture } from '@/test/console/system-features'
import { createStepByStepTourService } from '@/test/fixtures/onboarding'
import { createRouterTestRenderer, createTestNavigation } from '@/test/navigation'
import { MainNav } from '../index'

const testNavigation = createTestNavigation()
const renderWithoutPricing = createRouterTestRenderer(
  renderWithoutPricingWithoutRouter,
  testNavigation,
)

const balanceMocks = vi.hoisted(() => ({ money: vi.fn(), loginConfig: vi.fn() }))
const managementPermission = vi.hoisted(() => vi.fn())

const onPricingUrlUpdate = vi.hoisted(() => vi.fn())

const mockTrackEvent = vi.hoisted(() => vi.fn())
const mockConfig = vi.hoisted(() => ({ ENABLE_HITL_IM: true }))

const { mockInstalledAppsRequest, mockIsAgentV2Enabled, mockSwitchWorkspace } = vi.hoisted(() => ({
  mockInstalledAppsRequest: vi.fn(),
  mockIsAgentV2Enabled: vi.fn(() => true),
  mockSwitchWorkspace: vi.fn(),
}))
const mockStepByStepTour = createStepByStepTourService()

type MainNavConsoleState = ConsoleStateFixture & {
  profileMeta: UserProfileWithMeta['meta']
  versionData: GetVersionResponse
}

const mockConsoleState = vi.hoisted(() => ({
  current: undefined as MainNavConsoleState | undefined,
}))
let skillEnabled = true
let educationEnabled = false

vi.mock('@tanstack/react-virtual')

vi.mock('@/features/agent-v2/feature-flag', () => ({
  isAgentV2Enabled: () => mockIsAgentV2Enabled(),
}))

vi.mock('@/app/components/base/amplitude/utils', () => ({
  trackEvent: mockTrackEvent,
}))

vi.mock('react-i18next', async () => {
  const actual = await vi.importActual<typeof import('react-i18next')>('react-i18next')
  const { createReactI18nextMock } = await import('@/test/i18n-mock')

  return {
    ...actual,
    ...createReactI18nextMock({
      'onboarding.stepByStepTour.title': 'Get to know Dify',
      'onboarding.stepByStepTour.duration': 'A quick tour — about 5 minutes',
      'onboarding.stepByStepTour.skip': 'Skip tour',
      'onboarding.stepByStepTour.minimize': 'Minimize tour',
      'onboarding.stepByStepTour.learnMore': 'Learn more',
      'onboarding.stepByStepTour.skipRecovery.label': 'Step-by-step Tour recovery tip',
      'onboarding.stepByStepTour.skipRecovery.message':
        'Tour hidden. Turn it back on anytime in Help → Step-by-step Tour.',
      'onboarding.stepByStepTour.skipRecovery.dismiss': 'Got it',
      'onboarding.stepByStepTour.tasks.home.title': 'Try a Learn Dify lesson',
      'onboarding.stepByStepTour.tasks.home.description':
        'Open a hands-on lesson from Learn Dify to see Dify in action.',
      'onboarding.stepByStepTour.tasks.home.primaryActionLabel': 'Show me',
      'onboarding.stepByStepTour.tasks.studio.title': 'Manage your apps in Studio',
      'onboarding.stepByStepTour.tasks.studio.description':
        'All your apps live in Studio — edit, organize, and publish them here.',
      'onboarding.stepByStepTour.tasks.studio.primaryActionLabel': 'Take a look',
      'onboarding.stepByStepTour.tasks.knowledge.title': 'Add your own data',
      'onboarding.stepByStepTour.tasks.knowledge.description':
        'Build a knowledge base so your apps answer from your documents.',
      'onboarding.stepByStepTour.tasks.knowledge.primaryActionLabel': 'Take a look',
      'onboarding.stepByStepTour.tasks.integration.title': 'Explore integrations',
      'onboarding.stepByStepTour.tasks.integration.description':
        'Models, tools, data sources & more — explore what you can connect.',
      'onboarding.stepByStepTour.tasks.integration.primaryActionLabel': 'Take a look',
    }),
  }
})

vi.mock('@/service/console', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/service/console')>()
  const { withConsoleClientResponses, withConsoleResponses } =
    await import('@/test/console/service-responses')
  return {
    ...actual,
    consoleClient: withConsoleClientResponses(actual.consoleClient, {
      'auth.casdoor.session.get': async () => ({
        source: 'local_only',
        verified: false,
        rp_logout_available: false,
        expires_at: null,
      }),
    }),
    consoleQuery: withConsoleResponses(actual.consoleQuery, {
      'workspaces.switch.post': mockSwitchWorkspace,
      'account.money.get': balanceMocks.money,
      'loginConfig.get': balanceMocks.loginConfig,
      'systemManageExtend.permissions.get': managementPermission,
      'onboarding.stepByStepTour.state.get': async () => mockStepByStepTour.state,
      'onboarding.stepByStepTour.state.patch': (input) => mockStepByStepTour.patchState(input),
      'installedApps.get': mockInstalledAppsRequest,
    }),
  }
})

vi.mock('@/config', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/config')>()
  return {
    ...actual,
    get ENABLE_HITL_IM() {
      return mockConfig.ENABLE_HITL_IM
    },
    SUPPORT_EMAIL_ADDRESS: '',
    ZENDESK_WIDGET_KEY: 'test-key',
  }
})

let mockWorkspaces: TenantListItemResponse[] = []

const ownerWorkspacePermissionKeys = [
  'contact.view',
  'workspace.member.manage',
  'workspace.role.manage',
  'app_library.access',
  'app.create_and_management',
  'dataset.create_and_management',
  'dataset.external.connect',
  'tool.manage',
  'mcp.manage',
  'agent.acl.preview',
  'skill.view',
]

const datasetOperatorWorkspacePermissionKeys = [
  'plugin.install',
  'dataset.create_and_management',
  'dataset.external.connect',
]

const mainNavUserProfile = {
  id: '11111111-1111-4111-8111-111111111111',
  name: 'Evan Z',
  email: 'evan@example.com',
  avatar: '',
  avatar_url: '',
  is_password_set: true,
}
const accountMenuAccessibleName = `${mainNavUserProfile.name} accountSettings.account.account`

const consoleState: MainNavConsoleState = {
  userProfile: mainNavUserProfile,
  currentWorkspace: {
    id: TEST_WORKSPACE_ID,
    name: 'Solar Studio',
    plan: 'team',
    credits: 7500,
    role: 'owner',
    admin_extend: false,
    tenant_extend: false,
  },
  isCurrentWorkspaceManager: true,
  isCurrentWorkspaceOwner: true,
  isCurrentWorkspaceDatasetOperator: false,
  refreshCurrentWorkspace: vi.fn(),
  profileMeta: {
    currentEnv: 'testing',
    currentVersion: '1.0.0',
  },
  versionData: {
    version: '1.0.0',
    release_notes: '',
  },
  isLoadingCurrentWorkspace: false,
  isLoadingWorkspacePermissionKeys: false,
  workspacePermissionKeys: ownerWorkspacePermissionKeys,
}
const workspaceMenuAccessibleName = /Solar Studio.*navigation\.mainNav\.workspace\.openMenu/

const systemManageRoutes = [
  {
    name: 'extend.systemManage.menu.integration',
    href: '/system-manage-extend/system-integration',
  },
  { name: 'extend.systemManage.menu.quota', href: '/system-manage-extend/quota-management' },
  {
    name: 'extend.systemManage.menu.codeExecutionControl',
    href: '/system-manage-extend/code-execution-control',
  },
]

const createSystemManageConsoleState = (
  role: GetWorkspacesCurrentSummaryResponse['role'],
  id: string = TEST_WORKSPACE_ID,
): MainNavConsoleState & { currentWorkspace: GetWorkspacesCurrentSummaryResponse } => {
  const currentWorkspace: GetWorkspacesCurrentSummaryResponse = {
    id,
    name: 'Solar Studio',
    plan: 'team',
    credits: 7500,
    role,
    admin_extend: true,
    tenant_extend: true,
  }
  return {
    ...consoleState,
    currentWorkspace,
    ...getWorkspaceRoleFlags(currentWorkspace),
  }
}

type MainNavSystemFeatures = Exclude<
  NonNullable<Parameters<typeof renderWithoutPricing>[1]>['systemFeatures'],
  null | undefined
>

const defaultMainNavSystemFeatures: MainNavSystemFeatures = {
  deployment_edition: 'CLOUD',
  branding: { enabled: false },
  enable_marketplace: true,
  enable_step_by_step_tour: true,
}

const renderMainNav = (
  systemFeatures: MainNavSystemFeatures = defaultMainNavSystemFeatures,
  options: {
    store?: ReturnType<typeof createStore>
    extra?: ReactNode
    educationStatus?: NonNullable<Parameters<typeof renderWithoutPricing>[1]>['educationStatus']
    skipRecoveryVisible?: boolean
    plan?: CloudPlan
    pending?: 'workspace' | 'permissions' | 'features'
  } = {},
) => {
  const queryClient = createConsoleQueryClient()
  const currentConsoleState = mockConsoleState.current ?? consoleState
  mockConsoleState.current = currentConsoleState
  if (options.pending !== 'workspace') {
    queryClient.setQueryData(
      consoleQuery.workspaces.current.summary.get.queryKey(),
      currentConsoleState.currentWorkspace as GetWorkspacesCurrentSummaryResponse,
    )
  }
  queryClient.setQueryData(userProfileQueryOptions().queryKey, {
    profile: {
      ...mainNavUserProfile,
      ...currentConsoleState.userProfile,
    },
    meta: {
      currentVersion: currentConsoleState.profileMeta.currentVersion,
      currentEnv: currentConsoleState.profileMeta.currentEnv,
    },
  })
  const currentVersion = currentConsoleState.profileMeta.currentVersion
  if (currentVersion) {
    queryClient.setQueryData(
      consoleQuery.version.get.queryOptions({
        input: { query: { current_version: currentVersion } },
      }).queryKey,
      currentConsoleState.versionData,
    )
  }
  queryClient.setQueryData(consoleQuery.workspaces.get.queryKey(), { workspaces: mockWorkspaces })
  queryClient.setQueryData(
    consoleQuery.onboarding.stepByStepTour.state.get.queryKey(),
    mockStepByStepTour.state,
  )
  queryClient.setQueryData(['github-star'], { repo: { stars: 1234 } })
  const store = options.store ?? createStore()
  store.set(queryClientAtom, queryClient)
  store.set(stepByStepTourSessionAtom, {})
  if (options.skipRecoveryVisible !== undefined)
    store.set(stepByStepTourSkipRecoveryVisibleAtom, options.skipRecoveryVisible)
  const resolvedSystemFeatures = {
    ...defaultMainNavSystemFeatures,
    ...systemFeatures,
    branding: {
      ...defaultMainNavSystemFeatures.branding,
      ...systemFeatures.branding,
    },
  }
  return render(
    <JotaiProvider store={store}>
      <MainNav />
      {options.extra}
    </JotaiProvider>,
    {
      systemFeatures: resolvedSystemFeatures,
      features:
        options.pending === 'features'
          ? null
          : {
              billing: { subscription: { plan: options.plan ?? 'sandbox' } },
              enable_skill: skillEnabled,
              education: { enabled: educationEnabled },
            },
      educationStatus: options.educationStatus,
      currentWorkspace: options.pending === 'workspace' ? null : undefined,
      workspacePermissionKeys:
        options.pending === 'permissions' ? null : currentConsoleState.workspacePermissionKeys,
      queryClient,
    },
  )
}

function render(...args: Parameters<typeof renderWithoutPricing>) {
  args[0] = <NuqsTestingAdapter onUrlUpdate={onPricingUrlUpdate}>{args[0]}</NuqsTestingAdapter>
  return renderWithoutPricing(...args)
}

const loginConfigFixture = (rate = 8) => ({
  ...createSystemFeaturesFixture(),
  is_custom_auth2: false,
  is_custom_auth2_logout: '',
  ding_talk: false,
  ding_talk_client_id: '',
  ding_talk_corp_id: '',
  rmb_to_usd_rate: rate,
})
const balanceIdentity = { accountId: mainNavUserProfile.id, workspaceId: TEST_WORKSPACE_ID }
const accountMoneyKey = (identity = balanceIdentity) => [
  ...consoleQuery.account.money.get.queryKey(),
  identity,
]

const initialWorkspaceGrant = {
  account_id: mainNavUserProfile.id,
  workspace_id: TEST_WORKSPACE_ID,
  can_manage_system: true,
}

describe('MainNav', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    balanceMocks.money.mockReset().mockResolvedValue({ total_quota: 0, used_quota: 0 })
    balanceMocks.loginConfig.mockReset().mockResolvedValue(loginConfigFixture())
    managementPermission
      .mockReset()
      .mockResolvedValue({ ...initialWorkspaceGrant, can_manage_system: false })
    mockConfig.ENABLE_HITL_IM = true
    mockInstalledAppsRequest.mockReset()
    mockSwitchWorkspace.mockReset()
    localStorage.clear()
    Cookies.remove(DETAIL_SIDEBAR_COOKIE_NAME)
    testNavigation.navigate('/apps')
    mockWorkspaces = [
      {
        id: TEST_WORKSPACE_ID,
        name: 'Solar Studio',
        plan: 'team',
        status: 'normal',
        created_at: 0,
        current: true,
      },
      {
        id: 'workspace-2',
        name: 'Evan Workspace',
        plan: 'sandbox',
        status: 'normal',
        created_at: 0,
        current: false,
      },
    ]
    mockStepByStepTour.reset()
    mockIsAgentV2Enabled.mockReturnValue(true)

    mockConsoleState.current = consoleState
    skillEnabled = true
    educationEnabled = false

    mockInstalledAppsRequest.mockResolvedValue({
      installed_apps: [],
      has_more: false,
      next_cursor: null,
    })
    mockSwitchWorkspace.mockReturnValue(new Promise(() => {}))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    act(() => toast.dismiss())
  })

  it('renders account balance with login_config rate independently of key usage and workspace credits', async () => {
    balanceMocks.money.mockResolvedValue({ total_quota: '100', used_quota: '2.5' })
    const { queryClient } = renderMainNav()
    queryClient.setQueryData(
      consoleQuery.apps.byResourceId.apiKeys.get.queryKey({
        input: { params: { resource_id: 'app-1' } },
      }),
      {
        data: [
          {
            id: 'key-1',
            token: 'test-token',
            type: 'app',
            dataset_ids: [],
            knowledge_space_ids: [],
            day_limit_quota: 100,
            month_limit_quota: 1000,
            month_used_quota: 88,
            description: '',
            accumulated_quota: 99,
            day_used_quota: 70,
          },
        ],
      },
    )
    const balance = await screen.findByRole('status', { name: 'extend.user.credit' })
    expect(within(balance).getByText('¥20.00')).toBeInTheDocument()
    expect(within(balance).getByText('¥800.00')).toBeInTheDocument()
    expect(queryClient.getQueryData(accountMoneyKey())).toEqual({
      total_quota: 100,
      used_quota: 2.5,
    })
    expect(
      queryClient.getQueryData(loginConfigQueryOptions(balanceIdentity).queryKey),
    ).toMatchObject({ rmb_to_usd_rate: 8 })
  })

  it.each(['forbidden', 'malformed'])(
    'hides cached conversion after %s login_config response without using public fallback',
    async (failure) => {
      balanceMocks.money.mockResolvedValue({ total_quota: 100, used_quota: 2.5 })
      const { queryClient } = renderMainNav()
      await screen.findByRole('status', { name: 'extend.user.credit' })
      if (failure === 'forbidden')
        balanceMocks.loginConfig.mockRejectedValue(new Response(null, { status: 403 }))
      else balanceMocks.loginConfig.mockResolvedValue({ rmb_to_usd_rate: 7.26 })
      await act(async () => {
        await queryClient.invalidateQueries({
          queryKey: loginConfigQueryOptions(balanceIdentity).queryKey,
        })
      })
      await waitFor(() =>
        expect(
          screen.queryByRole('status', { name: 'extend.user.credit' }),
        ).not.toBeInTheDocument(),
      )
      expect(
        queryClient.getQueryState(loginConfigQueryOptions(balanceIdentity).queryKey)?.status,
      ).toBe('error')
      expect(screen.queryByText('¥18.15')).not.toBeInTheDocument()
    },
  )

  it.each([0, -1])(
    'does not display conversion for a nonpositive configured rate %s',
    async (rate) => {
      balanceMocks.money.mockResolvedValue({ total_quota: 100, used_quota: 2.5 })
      balanceMocks.loginConfig.mockResolvedValue(loginConfigFixture(rate))
      const { queryClient } = renderMainNav()
      await waitFor(() => {
        expect(queryClient.getQueryState(accountMoneyKey())?.status).toBe('success')
        expect(
          queryClient.getQueryState(loginConfigQueryOptions(balanceIdentity).queryKey)?.status,
        ).toBe('success')
      })
      expect(screen.queryByRole('status', { name: 'extend.user.credit' })).not.toBeInTheDocument()
    },
  )

  it.each(['account', 'workspace'])(
    'isolates cached balance and exchange rate after switching %s',
    async (kind) => {
      const store = createStore()
      balanceMocks.money.mockResolvedValue({ total_quota: 100, used_quota: 2.5 })
      const { queryClient } = renderMainNav(undefined, { store })
      await screen.findByRole('status', { name: 'extend.user.credit' })
      balanceMocks.loginConfig.mockRejectedValue(new Response(null, { status: 403 }))
      balanceMocks.money.mockResolvedValue({ total_quota: 10, used_quota: 1 })
      const nextIdentity =
        kind === 'account'
          ? { ...balanceIdentity, accountId: 'user-2' }
          : { ...balanceIdentity, workspaceId: 'workspace-2' }
      await act(async () => {
        if (kind === 'account') {
          queryClient.setQueryData(userProfileQueryOptions().queryKey, {
            profile: { ...mainNavUserProfile, id: 'user-2' },
            meta: consoleState.profileMeta,
          })
        } else {
          const workspace = createSystemManageConsoleState('owner', 'workspace-2')
          mockConsoleState.current = workspace
          queryClient.setQueryData(
            consoleQuery.workspaces.current.summary.get.queryKey(),
            workspace.currentWorkspace,
          )
        }
      })
      await waitFor(() =>
        expect(
          queryClient.getQueryState(loginConfigQueryOptions(nextIdentity).queryKey)?.status,
        ).toBe('error'),
      )
      expect(screen.queryByRole('status', { name: 'extend.user.credit' })).not.toBeInTheDocument()
      await waitFor(() =>
        expect(queryClient.getQueryData(accountMoneyKey(nextIdentity))).toEqual({
          total_quota: 10,
          used_quota: 1,
        }),
      )
      balanceMocks.loginConfig.mockResolvedValue(loginConfigFixture(9))
      await act(async () => {
        await queryClient.invalidateQueries({
          queryKey: loginConfigQueryOptions(nextIdentity).queryKey,
        })
      })
      const balance = await screen.findByRole('status', { name: 'extend.user.credit' })
      expect(within(balance).getByText('¥9.00')).toBeInTheDocument()
      expect(within(balance).getByText('¥90.00')).toBeInTheDocument()
    },
  )

  it('does not fetch or show a balance without an authenticated account identity', async () => {
    mockConsoleState.current = { ...consoleState, userProfile: { ...mainNavUserProfile, id: '' } }
    renderMainNav()
    await screen.findByRole('navigation', { name: 'common.navigation.primary' })
    expect(balanceMocks.money).not.toHaveBeenCalled()
    expect(balanceMocks.loginConfig).not.toHaveBeenCalled()
    expect(screen.queryByRole('status', { name: 'extend.user.credit' })).not.toBeInTheDocument()
  })

  it('hides an earlier balance if a refresh fails amount validation', async () => {
    balanceMocks.money.mockResolvedValue({ total_quota: 100, used_quota: 2.5 })
    const { queryClient } = renderMainNav()
    await screen.findByRole('status', { name: 'extend.user.credit' })
    balanceMocks.money.mockResolvedValue({ total_quota: 100, used_quota: 'invalid' })
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: accountMoneyKey() })
    })
    await waitFor(() =>
      expect(screen.queryByRole('status', { name: 'extend.user.credit' })).not.toBeInTheDocument(),
    )
    expect(queryClient.getQueryState(accountMoneyKey())?.status).toBe('error')
    expect(queryClient.getQueryData(accountMoneyKey())).toEqual({
      total_quota: 100,
      used_quota: 2.5,
    })
  })

  it.each([
    { total_quota: 'invalid', used_quota: 1 },
    { total_quota: 100, used_quota: null },
    { total_quota: 100, used_quota: '' },
    { total_quota: 100, used_quota: Infinity },
    { used_quota: 1 },
  ])(
    'rejects malformed account balances before writing successful query data: %j',
    async (response) => {
      balanceMocks.money.mockResolvedValue(response)
      const { queryClient } = renderMainNav()
      await waitFor(() =>
        expect(queryClient.getQueryState(accountMoneyKey())?.status).toBe('error'),
      )
      expect(queryClient.getQueryData(accountMoneyKey())).toBeUndefined()
      expect(screen.queryByRole('status', { name: 'extend.user.credit' })).not.toBeInTheDocument()
    },
  )

  // extend: Protect app-center reachability and its route boundary on the real MainNav host.
  it.each(['owner', 'admin', 'editor', 'normal', 'dataset_operator'] as const)(
    'shows the independent app center to %s',
    (role) => {
      mockConsoleState.current = createSystemManageConsoleState(role)
      renderMainNav()

      const navigation = within(
        screen.getByRole('navigation', { name: 'common.navigation.primary' }),
      )
      expect(navigation.getByRole('link', { name: 'extend.sidebar.appCenter' })).toHaveAttribute(
        'href',
        '/explore/apps-center-extend',
      )
      expect(navigation.getByRole('link', { name: 'navigation.mainNav.home' })).toHaveAttribute(
        'href',
        '/',
      )
    },
  )

  it.each([
    { pathname: '/explore/apps-center-extend', appCenterActive: true, homeActive: false },
    { pathname: '/explore/apps-center-extend/', appCenterActive: true, homeActive: false },
    { pathname: '/explore/apps-center-extend/category', appCenterActive: true, homeActive: false },
    { pathname: '/explore/apps-center-extend-other', appCenterActive: false, homeActive: false },
    { pathname: '/explore/apps-center', appCenterActive: false, homeActive: false },
    { pathname: '/explore/installed/app-1', appCenterActive: false, homeActive: false },
    { pathname: '/explore/apps', appCenterActive: false, homeActive: false },
    { pathname: '/explore/apps/category', appCenterActive: false, homeActive: false },
    { pathname: '/apps', appCenterActive: false, homeActive: false },
    { pathname: '/', appCenterActive: false, homeActive: true },
  ])(
    'keeps app center and Home active states distinct on $pathname',
    ({ pathname, appCenterActive, homeActive }) => {
      testNavigation.navigate(pathname)
      renderMainNav()

      const appCenterLink = screen.getByRole('link', { name: 'extend.sidebar.appCenter' })
      const homeLink = screen.getByRole('link', { name: 'navigation.mainNav.home' })
      expect(appCenterLink.getAttribute('aria-current')).toBe(appCenterActive ? 'page' : null)
      expect(homeLink.getAttribute('aria-current')).toBe(homeActive ? 'page' : null)
    },
  )

  it.each(['owner', 'admin'] as const)(
    'shows the authorized %s system management entry and all three destination links',
    async (role) => {
      managementPermission.mockResolvedValue(initialWorkspaceGrant)
      mockConsoleState.current = createSystemManageConsoleState(role)
      renderMainNav(undefined, {
        extra: <SystemManageLayout>System management content</SystemManageLayout>,
      })

      const primaryNavigation = screen.getByRole('navigation', {
        name: 'common.navigation.primary',
      })
      const systemManageLink = await within(primaryNavigation).findByRole('link', {
        name: 'extend.systemManage.title',
      })
      expect(systemManageLink).toHaveAttribute('href', '/system-manage-extend/system-integration')
      expect(systemManageLink).not.toHaveAttribute('aria-current')
      for (const { name, href } of systemManageRoutes) {
        expect(screen.getByRole('link', { name })).toHaveAttribute('href', href)
      }
      expect(screen.getByText('System management content')).toBeInTheDocument()
    },
  )

  it.each(['editor', 'normal', 'dataset_operator'] as const)(
    'hides system management links and direct page content from %s even with extension flags',
    (role) => {
      testNavigation.navigate('/system-manage-extend/system-integration')
      mockConsoleState.current = createSystemManageConsoleState(role)
      renderMainNav(undefined, {
        extra: <SystemManageLayout>System management content</SystemManageLayout>,
      })

      expect(
        screen.queryByRole('link', { name: 'extend.systemManage.title' }),
      ).not.toBeInTheDocument()
      for (const { name } of systemManageRoutes) {
        expect(screen.queryByRole('link', { name })).not.toBeInTheDocument()
      }
      expect(screen.queryByText('System management content')).not.toBeInTheDocument()
      expect(screen.getByText('extend.systemManage.common.noPermission')).toBeInTheDocument()
    },
  )

  it.each(systemManageRoutes)('marks system management active on $href', async ({ href }) => {
    managementPermission.mockResolvedValue(initialWorkspaceGrant)
    testNavigation.navigate(href)
    renderMainNav()

    expect(await screen.findByRole('link', { name: 'extend.systemManage.title' })).toHaveAttribute(
      'aria-current',
      'page',
    )
    expect(screen.getByRole('link', { name: /navigation.menus.apps/ })).not.toHaveAttribute(
      'aria-current',
    )
  })

  it('updates system management access when switching between owner and non-owner workspaces', async () => {
    managementPermission.mockResolvedValue(initialWorkspaceGrant)
    const store = createStore()
    const { queryClient } = renderMainNav(undefined, {
      store,
      extra: <SystemManageLayout>System management content</SystemManageLayout>,
    })
    expect(
      await screen.findByRole('link', { name: 'extend.systemManage.title' }),
    ).toBeInTheDocument()

    async function switchRole(role: 'admin' | 'owner' | 'normal') {
      await act(async () => {
        const workspace = createSystemManageConsoleState(
          role,
          role === 'normal' ? '22222222-2222-4222-8222-222222222222' : TEST_WORKSPACE_ID,
        )
        mockConsoleState.current = workspace
        queryClient.setQueryData(
          consoleQuery.workspaces.current.summary.get.queryKey(),
          workspace.currentWorkspace,
        )
      })
    }
    async function expectManagementVisible() {
      expect(
        await screen.findByRole('link', { name: 'extend.systemManage.title' }),
      ).toBeInTheDocument()
      for (const { name } of systemManageRoutes)
        expect(screen.getByRole('link', { name })).toBeInTheDocument()
      expect(screen.getByText('System management content')).toBeInTheDocument()
    }
    await switchRole('admin')
    await expectManagementVisible()
    await switchRole('normal')
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'extend.systemManage.common.noPermission',
    )
    expect(
      screen.queryByRole('link', { name: 'extend.systemManage.title' }),
    ).not.toBeInTheDocument()
    for (const { name } of systemManageRoutes)
      expect(screen.queryByRole('link', { name })).not.toBeInTheDocument()
    expect(screen.queryByText('System management content')).not.toBeInTheDocument()
    await switchRole('owner')
    await expectManagementVisible()
  })

  it('renders primary navigation with the planned routes', () => {
    renderMainNav()

    expect(screen.getAllByText('team')).toHaveLength(1)
    expect(screen.getByRole('button', { name: accountMenuAccessibleName })).not.toHaveTextContent(
      'team',
    )
    const homeLink = screen.getByRole('link', { name: /navigation.mainNav.home/ })
    expect(homeLink).toHaveAttribute('href', '/')
    const studioLink = screen.getByRole('link', { name: /navigation.menus.apps/ })
    expect(studioLink).toHaveAttribute('href', '/apps')
    const agentsLink = screen.getByRole('link', { name: /^Agents$/ })
    expect(agentsLink).toHaveAttribute('href', '/agents')
    const skillsLink = screen.getByRole('link', { name: /navigation.mainNav.skills/ })
    expect(skillsLink).toHaveAttribute('href', '/skills')
    const knowledgeLink = screen.getByRole('link', { name: /navigation.menus.datasets/ })
    expect(knowledgeLink).toHaveAttribute('href', '/datasets')
    const integrationsLink = screen.getByRole('link', { name: /navigation.mainNav.integrations/ })
    expect(integrationsLink).toHaveAttribute('href', '/integrations/model-provider')
    const marketplaceLink = screen.getByRole('link', { name: /navigation.mainNav.marketplace/ })
    expect(marketplaceLink).toHaveAttribute('href', '/marketplace')
    expect(
      within(screen.getByRole('navigation', { name: 'common.navigation.primary' }))
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual([
      '/',
      '/explore/apps-center-extend',
      '/apps',
      '/agents',
      '/datasets',
      '/contacts',
      '/skills',
      '/integrations/model-provider',
      '/marketplace',
      '/published-apps',
    ])
  })

  it.each([
    ['workspace' as const, ['/', '/explore/apps-center-extend', '/apps', '/agents', '/datasets']],
    ['permissions' as const, ['/', '/explore/apps-center-extend', '/apps', '/agents', '/datasets']],
    [
      'features' as const,
      ['/', '/explore/apps-center-extend', '/apps', '/agents', '/datasets', '/contacts'],
    ],
  ])('holds back the links that would move while the %s are loading', async (pending, hrefs) => {
    const fetchMock = vi.fn(() => new Promise(() => {}))
    vi.stubGlobal('fetch', fetchMock)
    renderMainNav(undefined, { pending })

    const nav = screen.getByRole('navigation', { name: 'common.navigation.primary' })
    const links = within(nav).getAllByRole('link')
    expect(links.map((link) => link.getAttribute('href'))).toEqual(hrefs)
    // The request starts late; the next test must not see it.
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled())
  })

  it('hides Contacts while keeping other navigation available when HITL IM is not released', () => {
    mockConfig.ENABLE_HITL_IM = false

    renderMainNav()

    expect(screen.queryByRole('link', { name: /contacts.directory.title/ })).not.toBeInTheDocument()
    expect(
      within(screen.getByRole('navigation', { name: 'common.navigation.primary' }))
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual([
      '/',
      '/explore/apps-center-extend',
      '/apps',
      '/agents',
      '/datasets',
      '/skills',
      '/integrations/model-provider',
      '/marketplace',
      '/published-apps',
    ])
  })

  it('shows the Contacts link to a directory reader with a custom workspace role', () => {
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: { ...consoleState.currentWorkspace, role: 'normal' },
      isCurrentWorkspaceManager: false,
      isCurrentWorkspaceOwner: false,
      workspacePermissionKeys: ['contact.view'],
    }
    renderMainNav({ ...defaultMainNavSystemFeatures, rbac_enabled: true })
    expect(screen.getByRole('link', { name: /contacts.directory.title/ })).toHaveAttribute(
      'href',
      '/contacts',
    )
  })

  it('hides the roster entry when Agent v2 is disabled', () => {
    mockIsAgentV2Enabled.mockReturnValue(false)

    renderMainNav()

    expect(screen.queryByRole('link', { name: /Agents/ })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.mainNav.skills/ })).toHaveAttribute(
      'href',
      '/skills',
    )
  })

  it('shows the roster entry when the user lacks agent.acl.preview', () => {
    mockConsoleState.current = {
      ...consoleState,
      workspacePermissionKeys: ownerWorkspacePermissionKeys.filter(
        (key) => key !== 'agent.acl.preview',
      ),
    }

    renderMainNav()

    expect(screen.getByRole('link', { name: /Agents/ })).toBeInTheDocument()
  })

  it('hides the marketplace entry when marketplace is disabled', () => {
    renderMainNav({ enable_marketplace: false })

    expect(
      screen.queryByRole('link', { name: /navigation.mainNav.marketplace/ }),
    ).not.toBeInTheDocument()
  })

  it('hides the skills entry when skill is disabled', () => {
    skillEnabled = false

    renderMainNav()

    expect(
      screen.queryByRole('link', { name: /navigation.mainNav.skills/ }),
    ).not.toBeInTheDocument()
  })

  it('hides the skills entry when the user lacks skill.view', () => {
    mockConsoleState.current = {
      ...consoleState,
      workspacePermissionKeys: ownerWorkspacePermissionKeys.filter((key) => key !== 'skill.view'),
    }

    renderMainNav()

    expect(
      screen.queryByRole('link', { name: /navigation.mainNav.skills/ }),
    ).not.toBeInTheDocument()
  })

  it('keeps the global navigation account section expanded on home routes', () => {
    Cookies.set(DETAIL_SIDEBAR_COOKIE_NAME, 'collapse')
    testNavigation.navigate('/')

    renderMainNav()

    const accountButton = screen.getByRole('button', { name: accountMenuAccessibleName })
    expect(accountButton).toHaveTextContent('Evan Z')
  })

  it('shows the user education badge in the account popup without adding the workspace plan there', async () => {
    const user = userEvent.setup()
    educationEnabled = true

    renderMainNav(defaultMainNavSystemFeatures, {
      educationStatus: { is_student: true },
    })

    await user.click(screen.getByRole('button', { name: accountMenuAccessibleName }))

    expect(await screen.findByText('EDU')).toBeInTheDocument()
    expect(screen.getByText('evan@example.com')).toBeInTheDocument()
    expect(screen.getAllByText('team')).toHaveLength(1)
  })

  it('keeps unrestricted main routes and roster visible for dataset operators', () => {
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: {
        ...consoleState.currentWorkspace,
        role: 'dataset_operator',
      },
      isCurrentWorkspaceDatasetOperator: true,
      isCurrentWorkspaceManager: false,
      isCurrentWorkspaceOwner: false,
      workspacePermissionKeys: datasetOperatorWorkspacePermissionKeys,
    }

    renderMainNav()

    expect(screen.getByRole('link', { name: /navigation.mainNav.home/ })).toHaveAttribute(
      'href',
      '/',
    )
    expect(screen.getByRole('link', { name: /navigation.menus.apps/ })).toHaveAttribute(
      'href',
      '/apps',
    )
    expect(screen.getByRole('link', { name: /Agents/ })).toHaveAttribute('href', '/agents')
    expect(
      screen.queryByRole('link', { name: /navigation.mainNav.skills/ }),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.menus.datasets/ })).toHaveAttribute(
      'href',
      '/datasets',
    )
    expect(screen.queryByRole('link', { name: /contacts.directory.title/ })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.mainNav.integrations/ })).toHaveAttribute(
      'href',
      '/integrations/model-provider',
    )
    expect(screen.getByRole('link', { name: /navigation.mainNav.marketplace/ })).toHaveAttribute(
      'href',
      '/marketplace',
    )
    expect(
      screen.queryByRole('link', { name: 'navigation.mainNav.publishedApps' }),
    ).not.toBeInTheDocument()
  })

  it('keeps unrestricted main routes visible without route permission keys', () => {
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: {
        ...consoleState.currentWorkspace,
        role: 'normal',
      },
      isCurrentWorkspaceDatasetOperator: false,
      isCurrentWorkspaceManager: false,
      isCurrentWorkspaceOwner: false,
      workspacePermissionKeys: ['app_library.access', 'tool.manage'],
    }

    renderMainNav({ branding: { enabled: false } })

    expect(screen.getByRole('link', { name: /navigation.mainNav.home/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.menus.apps/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Agents/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.menus.datasets/ })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /contacts.directory.title/ })).not.toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: /navigation.mainNav.integrations/ }),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.mainNav.marketplace/ })).toBeInTheDocument()
  })

  it('marks the matching primary route active', () => {
    testNavigation.navigate('/datasets')

    renderMainNav()

    const datasetsLink = screen.getByRole('link', { name: /navigation.menus.datasets/ })
    expect(datasetsLink).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: /navigation.mainNav.home/ })).not.toHaveAttribute(
      'aria-current',
    )
  })

  it('keeps Studio active on snippets routes', () => {
    testNavigation.navigate('/snippets')

    renderMainNav()

    const studioLink = screen.getByRole('link', { name: /navigation.menus.apps/ })
    expect(studioLink).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: /navigation.mainNav.home/ })).not.toHaveAttribute(
      'aria-current',
    )
  })

  it('keeps Agents active on external agent detail routes', () => {
    testNavigation.navigate('/external-agent/contract-review/overview')

    renderMainNav()

    expect(screen.getByRole('link', { name: /Agents/ })).toHaveAttribute('aria-current', 'page')
  })

  it.each(['/agents/agent-1/configure', '/external-agent/contract-review/overview'])(
    'keeps roster detail navigation hidden on %s when Agent v2 is disabled',
    (pathname) => {
      mockIsAgentV2Enabled.mockReturnValue(false)
      testNavigation.navigate(pathname)

      renderMainNav()

      expect(screen.queryByRole('link', { name: /Agents/ })).not.toBeInTheDocument()
    },
  )

  it('keeps MainNav on primary navigation when it is mounted on a detail route', () => {
    testNavigation.navigate('/app/app-1/overview')

    renderMainNav()

    expect(screen.getByRole('button', { name: workspaceMenuAccessibleName })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /navigation.menus.apps/ })).toHaveAttribute(
      'href',
      '/apps',
    )
  })

  it.each(['/datasets/create', '/datasets/create-from-pipeline', '/datasets/connect'])(
    'keeps global navigation on dataset creation route %s',
    (pathname) => {
      testNavigation.navigate(pathname)

      renderMainNav()

      expect(screen.getByRole('button', { name: workspaceMenuAccessibleName })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: /navigation.menus.datasets/ })).toHaveAttribute(
        'href',
        '/datasets',
      )
    },
  )

  it.each(['/marketplace', '/plugins', '/templates', '/templates/marketing'])(
    'marks marketplace active on route %s',
    (pathname) => {
      testNavigation.navigate(pathname)

      renderMainNav()

      const marketplaceLink = screen.getByRole('link', { name: /navigation.mainNav.marketplace/ })
      expect(marketplaceLink).toHaveAttribute('aria-current', 'page')
    },
  )

  it('marks roster active on roster routes', () => {
    testNavigation.navigate('/agents')

    renderMainNav()

    const rosterLink = screen.getByRole('link', { name: /Agents/ })
    expect(rosterLink).toHaveAttribute('aria-current', 'page')
  })

  it('marks Home active at the root route', () => {
    testNavigation.navigate('/')

    renderMainNav()

    const homeLink = screen.getByRole('link', { name: /navigation.mainNav.home/ })

    expect(homeLink).toHaveAttribute('aria-current', 'page')
  })

  it('opens goto anything from the search button', async () => {
    const user = userEvent.setup()
    renderMainNav(undefined, {
      extra: <GotoAnything />,
    })

    await user.click(screen.getByRole('button', { name: 'app.gotoAnything.searchTitle' }))

    expect(
      await screen.findByRole('dialog', { name: 'app.gotoAnything.searchTitle' }),
    ).toBeInTheDocument()
  })

  it('shows Learn Dify switch in help menu and restores it from localStorage', async () => {
    const user = userEvent.setup()
    localStorage.setItem(LEARN_DIFY_HIDDEN_STORAGE_KEY, 'true')

    renderMainNav({ enable_learn_app: true })

    const helpTrigger = screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' })
    expect(helpTrigger).not.toHaveAttribute('data-popup-open')

    await user.click(helpTrigger)

    expect(helpTrigger).toHaveAttribute('data-popup-open', '')
    const learnDifyItem = await screen.findByRole('menuitemcheckbox', {
      name: 'navigation.mainNav.help.learnDify',
    })
    expect(learnDifyItem).toHaveAttribute('aria-checked', 'false')

    await user.click(learnDifyItem)

    await waitFor(() => {
      expect(localStorage.getItem(LEARN_DIFY_HIDDEN_STORAGE_KEY)).toBe('false')
    })
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(testNavigation.router.push).not.toHaveBeenCalled()
  })

  it('keeps focus in the help menu when it dismisses the recovery prompt', async () => {
    const user = userEvent.setup()
    mockStepByStepTour.setState({ skipped: true })
    renderMainNav(undefined, { skipRecoveryVisible: true })

    expect(
      await screen.findByRole('dialog', { name: 'Step-by-step Tour recovery tip' }),
    ).toBeInTheDocument()

    const helpTrigger = screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' })
    await user.click(helpTrigger)

    expect(
      screen.queryByRole('dialog', { name: 'Step-by-step Tour recovery tip' }),
    ).not.toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByRole('menu')).toHaveFocus()
    })
  })

  it('shows Step-by-step Tour switch in help menu and stores the current workspace disable override', async () => {
    const user = userEvent.setup()
    renderMainNav({ enable_learn_app: true })

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))
    const stepByStepTourItem = await screen.findByRole('menuitemcheckbox', {
      name: 'navigation.mainNav.help.stepByStepTour',
    })
    expect(stepByStepTourItem).toHaveAttribute('aria-checked', 'true')

    await user.click(stepByStepTourItem)

    await waitFor(() => {
      expect(mockStepByStepTour.patchState.mock.calls[0]?.[0]).toEqual({
        body: { action: 'disable_current_workspace' },
      })
    })
    expect(screen.queryByRole('dialog', { name: 'Get to know Dify' })).not.toBeInTheDocument()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(testNavigation.router.push).not.toHaveBeenCalled()
    expect(mockTrackEvent).toHaveBeenCalledWith('step_tour', { action: 'tour_disabled' })
  })

  it('closes the help menu and opens Step-by-step Tour when enabling it', async () => {
    const user = userEvent.setup()
    const store = createStore()
    store.set(stepByStepTourChecklistMinimizedAtom, true)
    mockStepByStepTour.setState({
      first_workspace_id: null,
      manually_enabled_workspace_ids: [],
      manually_disabled_workspace_ids: [],
    })

    renderMainNav({ enable_learn_app: true }, { store })

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))
    const stepByStepTourItem = await screen.findByRole('menuitemcheckbox', {
      name: 'navigation.mainNav.help.stepByStepTour',
    })
    expect(stepByStepTourItem).toHaveAttribute('aria-checked', 'false')

    await user.click(stepByStepTourItem)

    await waitFor(() => {
      expect(mockStepByStepTour.patchState.mock.lastCall?.[0]).toEqual({
        body: { action: 'enable_current_workspace' },
      })
      expect(store.get(stepByStepTourChecklistMinimizedAtom)).toBe(false)
    })
    expect(mockTrackEvent).toHaveBeenCalledWith('step_tour', { action: 'tour_enabled' })
    await waitFor(() => {
      expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    })
    expect(await screen.findByRole('dialog', { name: 'Get to know Dify' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))
    expect(
      await screen.findByRole('menuitemcheckbox', {
        name: 'navigation.mainNav.help.stepByStepTour',
      }),
    ).toHaveAttribute('aria-checked', 'true')
  })

  it('hides Step-by-step Tour switch when the feature is disabled', async () => {
    const user = userEvent.setup()
    renderMainNav({
      enable_learn_app: true,
      enable_step_by_step_tour: false,
    })

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))

    await screen.findByText('navigation.mainNav.help.docs')
    expect(
      screen.queryByRole('menuitemcheckbox', { name: 'navigation.mainNav.help.stepByStepTour' }),
    ).not.toBeInTheDocument()
  })

  it('hides Learn Dify switch in help menu when learn app is disabled', async () => {
    const user = userEvent.setup()
    renderMainNav({ enable_learn_app: false })

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))

    await screen.findByText('navigation.mainNav.help.docs')
    expect(
      screen.queryByRole('menuitemcheckbox', { name: 'navigation.mainNav.help.learnDify' }),
    ).not.toBeInTheDocument()
  })

  it('opens Creator Center from the help menu above GitHub', async () => {
    const user = userEvent.setup()
    renderMainNav()

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))

    const creatorCenter = await screen.findByRole('menuitem', {
      name: 'navigation.mainNav.help.creatorCenter',
    })
    const github = screen.getByRole('menuitem', { name: /common\.userProfile\.github/ })

    expect(creatorCenter).toHaveAttribute('href', 'https://creators.dify.ai/')
    expect(creatorCenter).toHaveAttribute('target', '_blank')
    expect(creatorCenter).toHaveAttribute('rel', 'noopener noreferrer')
    expect(creatorCenter.compareDocumentPosition(github)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('opens About from its real Help menu owner and restores focus when closed', async () => {
    const user = userEvent.setup()
    mockConsoleState.current = {
      ...consoleState,
      versionData: {
        version: '1.1.0',
        release_notes: 'https://github.com/langgenius/dify/releases/tag/1.1.0',
      },
    }
    renderMainNav()

    const helpButton = screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' })
    await user.click(helpButton)
    await user.click(await screen.findByRole('menuitem', { name: /common\.userProfile\.about/ }))

    expect(
      await screen.findByRole('dialog', { name: 'common.userProfile.about' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'common.operation.close' })).toHaveFocus()
    expect(screen.getByRole('link', { name: 'Privacy Policy' })).toHaveAttribute(
      'href',
      'https://dify.ai/privacy',
    )
    expect(screen.getByRole('link', { name: 'common.about.changeLog' })).toHaveAttribute(
      'href',
      'https://github.com/langgenius/dify/releases',
    )
    expect(screen.getByRole('link', { name: 'common.about.updateNow' })).toHaveAttribute(
      'href',
      'https://github.com/langgenius/dify/releases/tag/1.1.0',
    )
    expect(screen.queryByRole('button', { name: 'common.about.changeLog' })).not.toBeInTheDocument()

    await user.keyboard('{Escape}')

    await waitFor(() => {
      expect(
        screen.queryByRole('dialog', { name: 'common.userProfile.about' }),
      ).not.toBeInTheDocument()
      expect(helpButton).toHaveFocus()
    })
  })

  it('shows the open-source license in About for non-Cloud editions', async () => {
    const user = userEvent.setup()
    renderMainNav({ deployment_edition: 'COMMUNITY' })

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))
    await user.click(await screen.findByRole('menuitem', { name: /common\.userProfile\.about/ }))

    expect(await screen.findByRole('link', { name: 'Open Source License' })).toHaveAttribute(
      'href',
      'https://github.com/langgenius/dify/blob/main/LICENSE',
    )
    expect(screen.queryByRole('link', { name: 'Privacy Policy' })).not.toBeInTheDocument()
  })

  it('closes the help menu from the support upgrade action', async () => {
    const user = userEvent.setup()
    renderMainNav()
    expect(screen.queryByRole('link', { name: 'common.userProfile.contactSupport' })).toBeNull()

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))
    const contactSupportItem = await screen.findByRole('menuitem', {
      name: 'common.userProfile.contactSupport billing.upgradeBtn.encourageShort',
    })
    expect(
      screen.queryByRole('button', { name: 'billing.upgradeBtn.encourageShort' }),
    ).not.toBeInTheDocument()

    await user.click(contactSupportItem)

    await waitFor(() => {
      expect(screen.queryByText('common.userProfile.discord')).not.toBeInTheDocument()
    })
    await waitFor(() =>
      expect(onPricingUrlUpdate.mock.lastCall?.[0].searchParams.get('pricing')).toBe('open'),
    )
  })

  it('places paid contact support above the account and removes it from Help', async () => {
    const user = userEvent.setup()
    renderMainNav(defaultMainNavSystemFeatures, { plan: 'professional' })

    const contact = screen.getByRole('button', { name: 'common.userProfile.contactSupport' })
    const account = screen.getByRole('button', { name: accountMenuAccessibleName })
    expect(contact.compareDocumentPosition(account)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)

    await user.click(screen.getByRole('button', { name: 'navigation.mainNav.help.openMenu' }))
    expect(
      screen.queryByRole('menuitem', { name: 'common.userProfile.contactSupport' }),
    ).not.toBeInTheDocument()
  })

  it('hides the help menu when branding is enabled', () => {
    renderMainNav(
      { branding: { enabled: true } },
      { skipRecoveryVisible: true, plan: 'professional' },
    )

    expect(
      screen.queryByRole('button', { name: 'navigation.mainNav.help.openMenu' }),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'common.userProfile.contactSupport' })).toBeNull()
    expect(
      screen.queryByRole('dialog', { name: 'Step-by-step Tour recovery tip' }),
    ).not.toBeInTheDocument()
  })

  it('opens workspace settings, members, plan, and workspace switching actions', async () => {
    const user = userEvent.setup()
    renderMainNav()

    expect(
      screen.getByRole('link', { name: /navigation\.mainNav\.workspace\.credits|7,500 credits/ }),
    ).toHaveAttribute('href', '/integrations/model-provider')
    expect(
      onPricingUrlUpdate.mock.calls.some(
        ([event]) => event.searchParams.get('settings') === 'provider',
      ),
    ).toBe(false)

    await user.click(screen.getByText('billing.upgradeBtn.plain'))
    await waitFor(() =>
      expect(onPricingUrlUpdate.mock.lastCall?.[0].searchParams.get('pricing')).toBe('open'),
    )

    await user.click(screen.getByRole('button', { name: workspaceMenuAccessibleName }))
    await user.click(await screen.findByText('navigation.mainNav.workspace.settings'))
    await waitFor(() =>
      expect(onPricingUrlUpdate.mock.lastCall?.[0].searchParams.get('settings')).toBe(
        ACCOUNT_SETTING_TAB.BILLING,
      ),
    )

    await user.click(screen.getByRole('button', { name: workspaceMenuAccessibleName }))
    await user.click(await screen.findByText('navigation.mainNav.workspace.inviteMembers'))
    await waitFor(() =>
      expect(onPricingUrlUpdate.mock.lastCall?.[0].searchParams.get('settings')).toBe(
        ACCOUNT_SETTING_TAB.MEMBERS,
      ),
    )

    await user.click(screen.getByRole('button', { name: workspaceMenuAccessibleName }))
    await user.click(await screen.findByText('Evan Workspace'))
    await waitFor(() => {
      expect(mockSwitchWorkspace).toHaveBeenCalledWith({ body: { tenant_id: 'workspace-2' } })
    })
  })

  it('shows the upgrade shortcut for sandbox workspaces', () => {
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: {
        ...consoleState.currentWorkspace,
        plan: 'sandbox',
      },
    }

    renderMainNav()

    expect(screen.getByText('billing.upgradeBtn.encourageShort')).toBeInTheDocument()
    expect(screen.queryByText('billing.upgradeBtn.plain')).not.toBeInTheDocument()
  })

  it('shows the view plan shortcut for paid workspaces', async () => {
    const user = userEvent.setup()
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: {
        ...consoleState.currentWorkspace,
        plan: 'professional',
      },
    }

    renderMainNav()

    expect(screen.queryByText('billing.upgradeBtn.encourageShort')).not.toBeInTheDocument()
    await user.click(screen.getByText('billing.upgradeBtn.plain'))
    await waitFor(() =>
      expect(onPricingUrlUpdate.mock.lastCall?.[0].searchParams.get('pricing')).toBe('open'),
    )
    expect(
      onPricingUrlUpdate.mock.calls.some(
        ([event]) => event.searchParams.get('settings') === ACCOUNT_SETTING_TAB.BILLING,
      ),
    ).toBe(false)
  })

  it('limits invite members by member management permission', async () => {
    const user = userEvent.setup()
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: {
        ...consoleState.currentWorkspace,
        role: 'normal',
      },
      isCurrentWorkspaceManager: false,
      isCurrentWorkspaceOwner: false,
      workspacePermissionKeys: ownerWorkspacePermissionKeys.filter(
        (key) => key !== 'workspace.member.manage',
      ),
    }

    renderMainNav()

    await user.click(screen.getByRole('button', { name: workspaceMenuAccessibleName }))

    expect(await screen.findByText('navigation.mainNav.workspace.settings')).toBeInTheDocument()
    expect(screen.queryByText('navigation.mainNav.workspace.inviteMembers')).not.toBeInTheDocument()
  })

  it('keeps workspace settings visible and hides invite members without member management permission', async () => {
    const user = userEvent.setup()
    mockConsoleState.current = {
      ...consoleState,
      currentWorkspace: {
        ...consoleState.currentWorkspace,
        role: 'dataset_operator',
      },
      isCurrentWorkspaceDatasetOperator: true,
      isCurrentWorkspaceManager: false,
      isCurrentWorkspaceOwner: false,
      workspacePermissionKeys: datasetOperatorWorkspacePermissionKeys,
    }

    renderMainNav()

    await user.click(screen.getByRole('button', { name: workspaceMenuAccessibleName }))

    expect(screen.getByText('navigation.mainNav.workspace.settings')).toBeInTheDocument()
    expect(screen.queryByText('navigation.mainNav.workspace.inviteMembers')).not.toBeInTheDocument()
  })

  it('links to Published apps without loading its application list in the sidebar', async () => {
    renderMainNav()

    expect(
      await screen.findByRole('link', { name: 'navigation.mainNav.publishedApps' }),
    ).toHaveAttribute('href', '/published-apps')
    expect(
      screen.queryByRole('dialog', { name: 'navigation.mainNav.publishedApps' }),
    ).not.toBeInTheDocument()
    expect(mockInstalledAppsRequest).not.toHaveBeenCalled()
  })

  it('hides Published apps without app library access', () => {
    mockConsoleState.current = {
      ...consoleState,
      workspacePermissionKeys: ownerWorkspacePermissionKeys.filter(
        (key) => key !== 'app_library.access',
      ),
    }
    renderMainNav()

    expect(
      screen.queryByRole('link', { name: 'navigation.mainNav.publishedApps' }),
    ).not.toBeInTheDocument()
    expect(mockInstalledAppsRequest).not.toHaveBeenCalled()
  })
})
