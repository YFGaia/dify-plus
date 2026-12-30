import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vite-plus/test'
import { MemberPermissions, PermissionSets } from '../permissions'
import { accessReadOptions, matchesResource } from '../read'

describe('Application permissions', () => {
  it('distinguishes inherited permissions from denial and keeps templates read-only', () => {
    render(<PermissionSets sets={{ inherit: [], deny: [], developer: ['debug', 'edit'] }} />)
    expect(screen.getByText('permission.plus.ceiling')).toBeInTheDocument()
    expect(screen.getAllByText('permission.level.none')).toHaveLength(2)
    expect(
      screen.getByText(/appDebug.operation.debugConfig.*common.operation.edit/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('distinguishes effective, added, removed and role-blocked actions', () => {
    render(
      <MemberPermissions
        ceiling={['view', 'edit']}
        before={['view']}
        actions={['edit']}
        blocked={['publish']}
      />,
    )
    expect(screen.getByText(/permission.plus.after/)).toHaveTextContent('common.operation.edit')
    expect(screen.getByText(/permission.changes.added/)).toHaveTextContent('common.operation.edit')
    expect(screen.getByText(/permission.changes.removed/)).toHaveTextContent(
      'permission.level.view',
    )
    expect(screen.getByText(/permission.plus.blocked/)).toHaveTextContent(
      'appDebug.operation.applyConfig',
    )
  })

  it('separates query keys by caller and resource and suppresses unscoped reads', () => {
    const current = accessReadOptions([], 'w', 'u', 'a')
    expect(current.enabled).toBe(true)
    expect(current.gcTime).toBe(0)
    expect(accessReadOptions([], 'w', 'u2', 'a').queryKey).not.toEqual(current.queryKey)
    expect(accessReadOptions([], 'w2', 'u', 'a').queryKey).not.toEqual(current.queryKey)
    expect(accessReadOptions([], 'w', 'u', 'a2').queryKey).not.toEqual(current.queryKey)
    expect(accessReadOptions([], 'w').enabled).toBe(false)
    expect(accessReadOptions([], '', 'u').enabled).toBe(false)
    expect(accessReadOptions([], 'w', 'u', '').enabled).toBe(false)
    expect(matchesResource('w', 'w')).toBe(true)
    expect(matchesResource('w', 'w2')).toBe(false)
    expect(matchesResource('w', 'w', 'a', 'a2')).toBe(false)
  })
})
