import type { PermissionContext, PermissionResource } from '@/utils/permission'
import { getAppACLCapabilities, hasPermission } from '@/utils/permission'

export function getAppEditorPermissions(
  app: PermissionResource | undefined,
  context: PermissionContext,
) {
  const capabilities = getAppACLCapabilities(app, context)
  const restricted = hasPermission(app?.permission_keys, 'plus.restricted')
  // Publishing from either editor writes configuration or synchronizes a draft first.
  // A publish-only member uses the separate saved-workflow action.
  const canPublish = capabilities.canReleaseAndVersion && (!restricted || capabilities.canEdit)
  return {
    ...capabilities,
    canReleaseAndVersion: canPublish,
    showPublisher: !restricted || canPublish,
    canUseTriggers: !restricted,
    canReadLogs: !restricted || capabilities.canAccessLogAndAnnotation,
  }
}
