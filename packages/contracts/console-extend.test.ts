import { describe, expect, it } from 'vite-plus/test'
import {
  zAppDetailWithSite,
  zGetAppsByAppIdPath,
  zGetAppsByResourceIdApiKeysPath,
  zPostAppsByResourceIdApiKeysPath,
  zPutAppsByResourceIdApiKeysPath,
} from './generated/api/console/apps/zod.gen.ts'
import { consoleRoutes } from './generated/api/console/routes.gen.ts'
import {
  zDeleteSystemManageExtendCodeExecutionControlByRecordIdPath,
  zPostSystemManageExtendCodeExecutionControlResponse,
} from './generated/api/console/system-manage-extend/zod.gen.ts'

describe('generated Console extension contracts', () => {
  it('uses only the owning resource ID for app detail and key management', () => {
    expect(Object.keys(zGetAppsByAppIdPath.shape)).toEqual(['app_id'])
    for (const schema of [
      zGetAppsByResourceIdApiKeysPath,
      zPostAppsByResourceIdApiKeysPath,
      zPutAppsByResourceIdApiKeysPath,
    ]) {
      expect(Object.keys(schema.shape)).toEqual(['resource_id'])
    }
    const loginRequired = zAppDetailWithSite.shape.webapp_auth_enabled_extend
    expect(loginRequired.parse(false)).toBe(false)
    expect(loginRequired.safeParse(undefined).success).toBe(false)
  })

  it('preserves a committed email when cache synchronization fails and deletes by record ID', () => {
    expect(consoleRoutes).toHaveProperty(
      'systemManageExtend.codeExecutionControl.byRecordId.delete',
      'DELETE /system-manage-extend/code-execution-control/{record_id}',
    )
    const item = { id: 'record', email: 'owner@example.test', created_by: null, created_at: null }
    const response = { result: 'success', cache_synced: false, item }
    expect(zPostSystemManageExtendCodeExecutionControlResponse.parse(response)).toEqual(response)
    expect(
      zDeleteSystemManageExtendCodeExecutionControlByRecordIdPath.safeParse({ id: item.id })
        .success,
    ).toBe(false)
  })
})
