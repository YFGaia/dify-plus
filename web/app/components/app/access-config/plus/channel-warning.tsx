import { useTranslation } from 'react-i18next'

export function ChannelWarning({ blockers }: { blockers: string[] }) {
  const { t } = useTranslation(['permission', 'navigation', 'app', 'explore'])
  if (!blockers.length) return null
  const names: Record<string, string> = {
    anonymous: t(($) => $['plus.anonymous']),
    api_key: t(($) => $['endUser.apiKey'], { ns: 'app' }),
    resource_token: t(($) => $['settings.accessToken'], { ns: 'navigation' }),
    cross_workspace: t(($) => $['plus.crossWorkspace']),
    trigger: t(($) => $['settings.trigger'], { ns: 'navigation' }),
    mcp: 'MCP',
    workflow_tool: t(($) => $['plus.workflowTool']),
    agent: t(($) => $['group.agent']),
    template: t(($) => $['apps.title'], { ns: 'explore' }),
    file: t(($) => $.importFromFile, { ns: 'app' }),
    tool: t(($) => $['menus.tools'], { ns: 'navigation' }),
  }
  return (
    <p
      role="alert"
      className="rounded-lg bg-state-warning-hover px-3 py-2 system-sm-regular text-text-warning"
    >
      {t(($) => $['plus.channels'])} · {blockers.map((key) => names[key] ?? key).join(' · ')}
    </p>
  )
}
