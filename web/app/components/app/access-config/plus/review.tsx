import type { ResourcePolicyAppsResponse } from '@dify/contracts/api/console/resource-access-extend/types.gen'
import { zResourcePolicyReviewResponse } from '@dify/contracts/api/console/resource-access-extend/zod.gen'
import { Button } from '@langgenius/dify-ui/button'
import { Checkbox } from '@langgenius/dify-ui/checkbox'
import { skipToken, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { LoadingPlaceholder } from '@/app/components/base/loading-placeholder'
import { SearchInput } from '@/app/components/base/search-input'
import { consoleQuery } from '@/service/console'
import { Actions } from './permissions'
import { PolicySelect } from './policy-select'
import { accessReadOptions, displayNames } from './read'
import { ReadError } from './read-error'

type ReviewProps = {
  reloadDirectory: () => void
  directory: ResourcePolicyAppsResponse
  accountId: string
  onOpen: (appId: string) => void
}

export function MemberReview({ directory, accountId, onOpen, reloadDirectory }: ReviewProps) {
  const { t } = useTranslation(['permission', 'common'])
  const [selected, setSelected] = useState('')
  const [sensitive, setSensitive] = useState(false)
  const [search, setSearch] = useState('')
  const members = displayNames(directory.members.map((m) => [m.account_id, m.name]))
  const subject = members[selected] ? selected : ''
  const review = consoleQuery.resourceAccessExtend.review.get
  const query = useQuery(
    review.queryOptions({
      ...accessReadOptions(
        [...review.key(), { subject }],
        directory.workspace_id,
        subject ? accountId : undefined,
      ),
      input: subject ? { query: { account_id: subject } } : skipToken,
      select: (data) => zResourcePolicyReviewResponse.parse(data),
    }),
  )
  const names = displayNames(directory.items.map((app) => [app.app_id, app.name]))
  const data = query.data
  const keyword = search.trim().toLocaleLowerCase()
  const rows = data?.items.filter(
    ({ app_id, actions }) =>
      names[app_id]?.toLocaleLowerCase().includes(keyword) &&
      (!sensitive || actions.some((action) => ['manage', 'publish', 'export'].includes(action))),
  )
  const invalid =
    query.isError ||
    query.isPlaceholderData ||
    !data ||
    data.workspace_id !== directory.workspace_id ||
    data.account_id !== subject ||
    data.items.length !== directory.items.length ||
    data.items.some(({ app_id }) => !names[app_id])

  return (
    <div className="space-y-3">
      <p className="system-sm-regular text-text-secondary">{t(($) => $['plus.reviewHint'])}</p>
      <PolicySelect
        label={t(($) => $['role.columns.members'])}
        options={members}
        value={subject || null}
        onChange={setSelected}
      />
      {subject && (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <SearchInput size="sm" className="max-w-60" value={search} onValueChange={setSearch} />
            <label className="flex items-center gap-2 system-sm-medium text-text-secondary">
              <Checkbox checked={sensitive} onCheckedChange={setSensitive} />
              {t(($) => $['plus.sensitive'])}
            </label>
          </div>
          {query.isPending || !query.isFetchedAfterMount ? (
            <LoadingPlaceholder className="py-10" />
          ) : invalid ? (
            <ReadError
              retry={() => {
                reloadDirectory()
                void query.refetch()
              }}
            />
          ) : rows?.length ? (
            <ul className="divide-y divide-divider-subtle">
              {rows.map(({ app_id, actions }) => (
                <li key={app_id} className="flex items-center justify-between gap-3 py-3">
                  <div className="min-w-0 wrap-anywhere">
                    <div className="system-sm-semibold text-text-primary">{names[app_id]}</div>
                    <div className="system-xs-regular text-text-secondary">
                      <Actions actions={actions} />
                    </div>
                  </div>
                  <Button size="sm" onClick={() => onOpen(app_id)}>
                    {t(($) => $['group.app_acl'])}
                  </Button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="system-sm-regular text-text-tertiary">
              {t(($) => $.noData, { ns: 'common' })}
            </p>
          )}
        </>
      )}
    </div>
  )
}
