import type {
  PolicyTemplate,
  ResourcePolicyBindingInput,
  ResourcePolicyChangeResponse,
  ResourcePolicyDetailResponse,
  ResourcePolicyPreviewInput,
} from '@dify/contracts/api/console/resource-access-extend/types.gen'
import { Checkbox } from '@langgenius/dify-ui/checkbox'
import { CheckboxGroup } from '@langgenius/dify-ui/checkbox-group'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Pagination,
  PaginationContent,
  PaginationNavigation,
  PaginationNext,
  PaginationPageJump,
  PaginationPageList,
  PaginationPrevious,
} from '@/app/components/base/pagination'
import { SearchInput } from '@/app/components/base/search-input'
import WorkspaceRole from '@/app/routes/standalone/account/account-page/personal-access-tokens/workspace-role'
import { MemberPermissions } from './permissions'
import { PolicySelect } from './policy-select'
import { displayNames } from './read'
import { useAccessLabels } from './use-access-labels'

const pageSize = 10

type MembersProps = {
  policy: ResourcePolicyDetailResponse
  draft: ResourcePolicyPreviewInput
  changes?: ResourcePolicyChangeResponse[]
  busy: boolean
  dirty: boolean
  onBindings: (items: ResourcePolicyBindingInput[]) => void
}

export function Members({ policy, draft, changes, busy, dirty, onBindings }: MembersProps) {
  const { t } = useTranslation(['permission', 'navigation', 'common'])
  const { templates } = useAccessLabels()
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<string[]>([])
  const editable = !changes && draft.mode !== 'inherit'
  const options = {
    unselected:
      draft.mode === 'selected'
        ? `${t(($) => $['plus.unselected'])} · ${templates.deny}`
        : `${t(($) => $['plus.all'])} · ${templates.inherit}`,
    ...templates,
  }
  const names = displayNames(policy.members.map((member) => [member.account_id, member.name]))
  const keyword = search.trim().toLocaleLowerCase()
  const filtered = policy.members.filter((member) =>
    (names[member.account_id] ?? member.name).toLocaleLowerCase().includes(keyword),
  )
  const rows = filtered.slice((page - 1) * pageSize, page * pageSize)
  const bindings = new Map(draft.bindings.map((binding) => [binding.account_id, binding.template]))
  const results = new Map(changes?.map((item) => [item.account_id, item]))

  function showPage(value: number) {
    setSelected([])
    setPage(value)
  }

  function assign(ids: string[], template: PolicyTemplate | 'unselected') {
    const remaining = draft.bindings.filter((binding) => !ids.includes(binding.account_id))
    onBindings(
      template === 'unselected'
        ? remaining
        : [...remaining, ...ids.map((account_id) => ({ account_id, template }))],
    )
    setSelected([])
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="system-sm-semibold text-text-primary">
          {t(($) => $['role.columns.members'])} ({filtered.length})
          {!changes && dirty && (
            <span className="ms-2 system-xs-medium text-text-warning">
              {t(($) => $['plus.draft'])}
            </span>
          )}
        </span>
        <SearchInput
          value={search}
          size="sm"
          className="max-w-60"
          onValueChange={(value) => {
            setSearch(value)
            showPage(1)
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter') event.preventDefault()
          }}
        />
      </div>
      <CheckboxGroup
        value={selected}
        onValueChange={setSelected}
        allValues={rows.map((member) => member.account_id)}
        disabled={busy || !editable}
        className="rounded-xl border border-components-panel-border bg-components-panel-bg"
      >
        {editable && rows.length > 0 && (
          <div className="flex min-h-12 flex-wrap items-center gap-3 border-b border-divider-subtle px-3 py-2">
            <Checkbox parent aria-label={t(($) => $['operation.selectAll'], { ns: 'common' })} />
            <span className="flex-1 system-xs-medium text-text-secondary">
              {t(($) => $['operation.selectCount'], { ns: 'common', count: selected.length })}
            </span>
            {selected.length > 0 && (
              <div className="w-44">
                <PolicySelect<PolicyTemplate | 'unselected'>
                  label={t(($) => $['settings.permissionSet'], { ns: 'navigation' })}
                  value={null}
                  options={options}
                  disabled={busy}
                  onChange={(value) => assign(selected, value)}
                />
              </div>
            )}
          </div>
        )}
        <ul className="divide-y divide-divider-subtle">
          {rows.map((member) => {
            const id = member.account_id
            const name = names[id] ?? member.name
            const change = results.get(id)
            const template =
              draft.mode === 'inherit' ? 'inherit' : (bindings.get(id) ?? 'unselected')
            const original = policy.templates.find((item) => item.template === member.template)
            const blocked =
              original && original.template !== 'inherit'
                ? original.actions.filter((action) => !member.ceiling.includes(action))
                : []
            return (
              <li key={id} className="flex flex-wrap items-center gap-x-3 gap-y-2 p-3">
                {editable && <Checkbox aria-label={name} value={id} />}
                <div className="min-w-24 flex-1">
                  <p className="system-sm-medium wrap-anywhere text-text-primary">{name}</p>
                  <p className="system-xs-regular text-text-tertiary">
                    <WorkspaceRole role={member.role} />
                  </p>
                </div>
                {editable ? (
                  <div className="w-44 max-w-full">
                    <PolicySelect
                      label={t(($) => $['accessRule.exceptionPermissionFor'], { name })}
                      value={template}
                      options={options}
                      disabled={busy}
                      onChange={(value) => assign([id], value)}
                    />
                  </div>
                ) : (
                  !draft.target_revision && (
                    <span className="system-xs-medium text-text-secondary">
                      {options[template]}
                    </span>
                  )
                )}
                <div className="min-w-0 basis-full lg:basis-2/5">
                  {template === 'publisher' && (
                    <p className="system-xs-regular text-text-tertiary">
                      {t(($) => $['plus.publisherHint'])}
                    </p>
                  )}
                  <MemberPermissions
                    ceiling={member.ceiling}
                    before={change?.before}
                    actions={change?.after ?? member.actions}
                    blocked={change?.blocked ?? blocked}
                    pending={dirty && !changes}
                  />
                </div>
              </li>
            )
          })}
        </ul>
        {!rows.length && (
          <p className="p-4 system-sm-regular text-text-tertiary">
            {t(($) => $.noData, { ns: 'common' })}
          </p>
        )}
      </CheckboxGroup>
      {filtered.length > pageSize && (
        <Pagination
          page={page}
          totalPages={Math.ceil(filtered.length / pageSize)}
          onPageChange={showPage}
        >
          <PaginationContent>
            <PaginationNavigation>
              <PaginationPrevious />
              <PaginationPageJump />
              <PaginationNext />
            </PaginationNavigation>
            <PaginationPageList />
          </PaginationContent>
        </Pagination>
      )}
    </div>
  )
}
