import type { AppApiKeyResponse } from '@dify/contracts/api/console/apps/types.gen'
import { page } from 'vite-plus/test/browser'
import { render } from 'vitest-browser-react'
import { ApiSecretKeyButton } from '@/app/components/app/access-point/built-in-access-points/api-secret-key-button'
import { TEST_APP_ID } from '@/test/console/ids'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { setupFakeApi } from '@/test/fake-api'
import { maskApiKey } from '../mask-api-key'

const quotaKey = {
  id: 'layout-key',
  type: 'app',
  token: 'app-layout-fixture-abcdefghijklmnopqrst',
  description: 'Support assistant',
  accumulated_quota: 42.5,
  day_used_quota: 2.5,
  day_limit_quota: 10,
  month_used_quota: 12.5,
  month_limit_quota: 100,
  created_at: 1704067200,
  last_used_at: 1704153600,
  dataset_ids: [],
  knowledge_space_ids: [],
} satisfies AppApiKeyResponse

setupFakeApi(() => ({
  console: {
    apps: { byResourceId: { apiKeys: { get: () => ({ data: [quotaKey] }) } } },
  },
}))

vi.mock('react-i18next', async () => {
  const { createReactI18nextMock } = await import('@/test/i18n-mock')
  const { default: appApi } = await import('@/i18n/locales/en-US/app-api.json')
  const { default: common } = await import('@/i18n/locales/en-US/common.json')
  const { default: extend } = await import('@/i18n/locales/en-US/extend.json')
  const { default: time } = await import('@/i18n/locales/en-US/time.json')
  return createReactI18nextMock({ ...appApi, ...common, ...extend, ...time })
})

function tableScrollContainer(table: Element, dialog: Element): HTMLElement {
  let element = table.parentElement
  while (element && element !== dialog) {
    if (['auto', 'scroll'].includes(getComputedStyle(element).overflowX)) return element
    element = element.parentElement
  }
  throw new Error('API key table has no horizontal scroll container inside its dialog')
}

describe('App API key quota modal layout', () => {
  afterEach(async () => {
    await page.viewport(1280, 720)
  })

  it.each([
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ])('contains quota table scrolling at $width × $height', async ({ width, height }) => {
    // Browser Mode is required for responsive CSS, native table scrolling and hit testing.
    await page.viewport(width, height)
    const { wrapper: Wrapper } = createConsoleQueryWrapper()
    await render(
      <Wrapper>
        <ApiSecretKeyButton appId={TEST_APP_ID} canManage />
      </Wrapper>,
    )

    await page.getByRole('button', { name: /API Key/ }).click()
    const dialog = page.getByRole('dialog', { name: 'API Key', exact: true })
    const table = dialog.getByRole('table')
    await expect.element(table.getByRole('cell', { name: 'Support assistant' })).toBeVisible()
    await expect.element(table.getByRole('cell', { name: '42.5', exact: true })).toBeVisible()
    await expect.element(table.getByRole('cell', { name: '2.5 / 10', exact: true })).toBeVisible()
    await expect.element(table.getByRole('cell', { name: '12.5 / 100', exact: true })).toBeVisible()

    const dialogElement = dialog.element()
    const scrollContainer = tableScrollContainer(table.element(), dialogElement)
    const dialogRect = dialogElement.getBoundingClientRect()
    const scrollRect = scrollContainer.getBoundingClientRect()
    expect(dialogRect.left).toBeGreaterThanOrEqual(0)
    expect(dialogRect.right).toBeLessThanOrEqual(width)
    expect(dialogRect.top).toBeGreaterThanOrEqual(0)
    expect(dialogRect.bottom).toBeLessThanOrEqual(height)
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width)
    expect(document.body.scrollWidth).toBeLessThanOrEqual(width)
    expect(dialogElement.scrollWidth).toBeLessThanOrEqual(dialogElement.clientWidth)
    expect(scrollRect.left).toBeGreaterThanOrEqual(dialogRect.left)
    expect(scrollRect.right).toBeLessThanOrEqual(dialogRect.right)

    const deleteButton = table.getByRole('button', { name: `Delete ${maskApiKey(quotaKey.token)}` })
    const overflow = scrollContainer.scrollWidth - scrollContainer.clientWidth
    expect(overflow).toBeGreaterThanOrEqual(width === 390 ? 1 : 0)
    scrollContainer.scrollTo({ left: scrollContainer.scrollWidth })
    await expect.poll(() => scrollContainer.scrollLeft).toBeCloseTo(overflow, 0)
    const actionRect = deleteButton.element().getBoundingClientRect()
    expect(actionRect.left).toBeGreaterThanOrEqual(scrollRect.left)
    expect(actionRect.right).toBeLessThanOrEqual(scrollRect.right)
    expect(actionRect.top).toBeGreaterThanOrEqual(scrollRect.top)
    expect(actionRect.bottom).toBeLessThanOrEqual(scrollRect.bottom)
    expect(dialogElement.scrollLeft).toBe(0)
    expect(document.documentElement.scrollLeft).toBe(0)

    // A real click proves the revealed action is not clipped or covered by the modal.
    await deleteButton.click()
    await expect.element(page.getByRole('alertdialog')).toBeVisible()
  })
})
