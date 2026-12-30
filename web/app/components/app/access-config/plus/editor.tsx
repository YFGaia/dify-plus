import type {
  PolicyRestoreReason,
  ResourcePolicyDetailResponse,
  ResourcePolicyHistoryResponse,
  ResourcePolicyPreviewInput,
} from '@dify/contracts/api/console/resource-access-extend/types.gen'
import type { Ref } from 'react'
import { zResourcePolicyPreviewResponse } from '@dify/contracts/api/console/resource-access-extend/zod.gen'
import { Button } from '@langgenius/dify-ui/button'
import { useMutation } from '@tanstack/react-query'
import { useImperativeHandle, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { v4 as uuid4 } from 'uuid'
import { consoleQuery } from '@/service/console'
import { getHttpErrorStatus } from '@/service/http-error'
import { ChannelWarning } from './channel-warning'
import { Members } from './members'
import { PolicySelect } from './policy-select'
import { useAccessLabels } from './use-access-labels'

export type DraftStatus = { isDirty: boolean; isSaving: boolean }

type EditorProps = {
  draftRef?: Ref<DraftStatus>
  policy: ResourcePolicyDetailResponse
  workspaceName: string
  refreshing: boolean
  onReload: () => void
}

function currentDraft(policy: ResourcePolicyDetailResponse): ResourcePolicyPreviewInput {
  return {
    scope_hash: policy.scope_hash,
    base_revision: policy.revision,
    state: policy.state,
    mode: policy.mode,
    bindings: policy.members.flatMap(({ account_id, template }) =>
      template ? [{ account_id, template }] : [],
    ),
  }
}

export function PolicyEditor(props: EditorProps) {
  const { policy, workspaceName, onReload, refreshing } = props
  const { t } = useTranslation(['permission', 'common', 'accountSettings'])
  const { modes, states } = useAccessLabels()
  const [receipt, setReceipt] = useState<{ requestId: string; revision: number }>()
  const verified =
    receipt && receipt.revision === policy.revision && receipt.requestId === policy.last_request_id
  return (
    <div className="space-y-4">
      <div>
        <h3 className="system-md-semibold wrap-anywhere text-text-primary">
          {workspaceName} / {policy.name}
        </h3>
        <p className="mt-1 system-sm-regular text-text-secondary">
          {t(($) => $['about.version'], { ns: 'common', version: policy.revision })} ·{' '}
          {modes[policy.mode]} · {states[policy.state]}
        </p>
        {verified && (
          <p role="status" className="mt-1 system-sm-medium text-text-success">
            {t(($) => $['api.saved'], { ns: 'common' })}
          </p>
        )}
      </div>
      {receipt && !verified ? (
        <div
          role="alert"
          className="flex items-center gap-2 system-sm-regular text-text-destructive"
        >
          {t(($) => $['plus.conflict'])}
          <Button onClick={onReload} loading={refreshing}>
            {t(($) => $['personalAccessToken.reload'], { ns: 'accountSettings' })}
          </Button>
        </div>
      ) : (
        <DraftForm
          key={receipt?.requestId}
          {...props}
          onSaved={(requestId, revision) => setReceipt({ requestId, revision })}
        />
      )}
    </div>
  )
}

function DraftForm({
  draftRef,
  policy,
  refreshing,
  onReload,
  onSaved,
}: EditorProps & {
  onSaved: (requestId: string, revision: number) => void
}) {
  const { t } = useTranslation(['permission', 'common', 'accountSettings'])
  const { modes, states } = useAccessLabels()
  const [draft, setDraft] = useState(() => currentDraft(policy))
  const [reason, setReason] = useState<PolicyRestoreReason>('rollback')
  const [requestId, setRequestId] = useState('')
  const api = consoleQuery.resourceAccessExtend.apps.byAppId
  const preview = useMutation(api.preview.post.mutationOptions({ meta: { errorToast: false } }))
  const save = useMutation(api.put.mutationOptions({ meta: { errorToast: false } }))
  const restore = useMutation(api.restore.post.mutationOptions({ meta: { errorToast: false } }))
  const active = t(($) => $['plus.enable'])
  const params = { app_id: policy.app_id }
  const busy = preview.isPending || refreshing || restore.isPending || save.isPending
  const error = preview.error ?? save.error ?? restore.error
  const changed = draft.base_revision !== policy.revision || draft.scope_hash !== policy.scope_hash
  const status = getHttpErrorStatus(error)
  const revoked = status === 401 || status === 403 || status === 404
  const conflict = changed || status === 409
  const parsed = zResourcePolicyPreviewResponse.safeParse(preview.data)
  const result = parsed.data
  const candidate = result && preview.variables ? preview.variables.body : draft
  const restoring = !!candidate.target_revision
  const blocked =
    !!result?.blockers.length && candidate.state === 'active' && candidate.mode !== 'inherit'
  const ids = new Set(result?.changes.map((change) => change.account_id))
  const invalid =
    preview.isSuccess &&
    (!result ||
      ids.size !== policy.members.length ||
      result.changes.length !== ids.size ||
      policy.members.some((member) => !ids.has(member.account_id)))
  const assignments = new Map(draft.bindings.map((item) => [item.account_id, item.template]))
  const dirty =
    draft.mode !== policy.mode ||
    draft.state !== policy.state ||
    policy.members.some(
      (member) => (assignments.get(member.account_id) ?? null) !== member.template,
    )
  const isSaving = save.isPending || restore.isPending
  useImperativeHandle(draftRef, () => ({ isDirty: dirty || restoring, isSaving }), [
    dirty,
    restoring,
    isSaving,
  ])
  const history = policy.history.filter(
    (entry) =>
      entry.revision < policy.revision && (entry.state !== 'shadow' || policy.state === 'shadow'),
  )
  const affected =
    result?.changes.filter(
      (change) =>
        change.before.length !== change.after.length ||
        change.before.some((action) => !change.after.includes(action)),
    ).length ?? 0

  function review(entry?: ResourcePolicyHistoryResponse) {
    if (busy || conflict) return
    setRequestId(uuid4())
    const body = entry
      ? {
          base_revision: policy.revision,
          scope_hash: draft.scope_hash,
          target_revision: entry.revision,
          mode: entry.mode,
          state: entry.state,
          bindings: [],
        }
      : { ...draft, bindings: draft.mode === 'inherit' ? [] : draft.bindings }
    preview.mutate({ params, body })
  }

  function confirm() {
    if (busy || conflict || blocked || invalid || !result || !requestId) return
    const common = {
      base_revision: candidate.base_revision,
      preview_hash: result.preview_hash,
      request_id: requestId,
    }
    const onSuccess = ({ revision }: { revision: number }) => onSaved(requestId, revision)
    if (candidate.target_revision)
      restore.mutate(
        { params, body: { ...common, target_revision: candidate.target_revision, reason } },
        { onSuccess },
      )
    else
      save.mutate(
        {
          params,
          body: {
            ...common,
            mode: candidate.mode,
            state: candidate.state,
            bindings: candidate.bindings,
          },
        },
        { onSuccess },
      )
  }

  if (revoked || conflict || invalid)
    return (
      <div role="alert" className="flex items-center gap-3 system-sm-regular text-text-destructive">
        {revoked ? t(($) => $.loadFailed) : t(($) => $['plus.conflict'])}
        <Button onClick={onReload} loading={refreshing}>
          {t(($) => $['personalAccessToken.reload'], { ns: 'accountSettings' })}
        </Button>
      </div>
    )

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault()
        if (result) confirm()
        else review()
      }}
    >
      {result ? (
        <div
          role="status"
          className="space-y-2 rounded-xl bg-background-section-burn p-3 system-sm-medium text-text-primary"
        >
          <p>
            {restoring ? t(($) => $['plus.restore']) : t(($) => $['level.preview'])}
            {restoring && (
              <>
                {' '}
                ·{' '}
                {t(($) => $['about.version'], {
                  ns: 'common',
                  version: String(candidate.target_revision),
                })}
              </>
            )}
            {' · '}
            {modes[candidate.mode]} ·{' '}
            {candidate.state === 'active' ? t(($) => $['plus.onSave']) : states[candidate.state]}
          </p>
          <p>{t(($) => $['changes.affectedMembers'], { count: affected })}</p>
          {restoring && (
            <div className="max-w-64">
              <span>{t(($) => $['plus.reason'])}</span>
              <PolicySelect
                label={t(($) => $['plus.reason'])}
                value={reason}
                disabled={busy || !!restore.error}
                options={{
                  rollback: t(($) => $['plus.rollback']),
                  security: t(($) => $['plus.security']),
                  correction: t(($) => $['plus.correction']),
                }}
                onChange={setReason}
              />
            </div>
          )}
        </div>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5 system-sm-medium text-text-secondary">
              <span>{t(($) => $['accessRule.allowedMembers'])}</span>
              <PolicySelect
                label={t(($) => $['accessRule.allowedMembers'])}
                value={draft.mode}
                disabled={busy}
                options={modes}
                onChange={(mode) => setDraft({ ...draft, mode })}
              />
            </div>
            <div className="space-y-1.5 system-sm-medium text-text-secondary">
              <span>{t(($) => $['personalAccessToken.status'], { ns: 'accountSettings' })}</span>
              <PolicySelect
                label={t(($) => $['personalAccessToken.status'], { ns: 'accountSettings' })}
                value={draft.state}
                disabled={busy}
                options={
                  policy.state === 'shadow'
                    ? { ...states, active }
                    : { active, frozen: states.frozen }
                }
                onChange={(state) => setDraft({ ...draft, state })}
              />
            </div>
          </div>
          {draft.mode === 'all' && (
            <p className="system-xs-regular text-text-tertiary">
              {t(($) => $['accessRule.automaticallyIncludeWorkspaceMembersDescription'])}
            </p>
          )}
        </>
      )}
      <ChannelWarning blockers={result?.blockers ?? policy.blockers} />
      <Members
        key={result ? 'preview' : draft.mode}
        policy={policy}
        draft={candidate}
        changes={result?.changes}
        busy={busy}
        dirty={dirty}
        onBindings={(bindings) => setDraft({ ...draft, bindings })}
      />
      {error && (
        <p role="alert" className="system-sm-regular text-text-destructive">
          {t(($) => $['api.actionFailed'], { ns: 'common' })}
        </p>
      )}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {result && (
          <Button
            type="button"
            disabled={busy}
            onClick={() => {
              save.reset()
              restore.reset()
              preview.reset()
            }}
          >
            {t(($) => $['discard.keepEditing'])}
          </Button>
        )}
        <Button
          type="submit"
          variant="primary"
          disabled={busy || blocked}
          loading={preview.isPending || save.isPending || restore.isPending}
        >
          {result ? (
            <>
              {t(($) => $['operation.confirm'], { ns: 'common' })} ·{' '}
              {t(($) => $['operation.save'], { ns: 'common' })}
            </>
          ) : (
            t(($) => $['level.preview'])
          )}
        </Button>
      </div>
      {!result && history.length > 0 && (
        <details className="border-t border-divider-subtle pt-3 system-sm-regular text-text-secondary">
          <summary className="cursor-pointer system-sm-medium">
            {t(($) => $['plus.restore'])}
          </summary>
          {history.map((entry) => (
            <div key={entry.revision} className="flex items-center justify-between gap-2 py-2">
              <span>
                {t(($) => $['about.version'], { ns: 'common', version: entry.revision })} ·{' '}
                {modes[entry.mode]} · {states[entry.state]} ·{' '}
                {new Date(entry.created_at).toLocaleString()}
              </span>
              <Button type="button" size="sm" disabled={busy} onClick={() => review(entry)}>
                {t(($) => $['level.preview'])}
              </Button>
            </div>
          ))}
        </details>
      )}
    </form>
  )
}
