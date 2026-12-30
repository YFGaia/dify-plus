import { useTranslation } from 'react-i18next'

export function useAccessLabels() {
  const { t } = useTranslation(['permission'])
  return {
    templates: {
      inherit: t(($) => $['accessRule.defaultPermission']),
      user: t(($) => $['plus.user']),
      reviewer: t(($) => $['plus.reviewer']),
      developer: t(($) => $['plus.developer']),
      publisher: t(($) => $['plus.publisher']),
      operator: t(($) => $['plus.operator']),
      deny: t(($) => $['level.none']),
    },
    modes: {
      inherit: t(($) => $['accessRule.defaultPermission']),
      all: t(($) => $['plus.all']),
      selected: t(($) => $['plus.selected']),
    },
    states: {
      shadow: t(($) => $['plus.shadow']),
      active: t(($) => $['plus.active']),
      frozen: t(($) => $['plus.frozen']),
    },
  }
}
