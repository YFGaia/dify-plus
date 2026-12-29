// @vitest-environment node

import { fillMissingMessages, i18nLocaleBundlesPlugin } from '../i18n-locale-bundles'

describe('fillMissingMessages', () => {
  it('keeps translations and fills untranslated messages with English', () => {
    expect(
      fillMissingMessages(
        { save: '保存', hint: '' },
        { save: 'Save', hint: 'Hint', new: 'New' },
        'zh-Hans',
      ),
    ).toEqual({ save: '保存', hint: '', new: 'New' })
  })

  it('fills every plural form the locale selects, not only the English ones', () => {
    const filled = fillMissingMessages(
      { files_one: 'файл' },
      { files_one: '{{count}} file', files_other: '{{count}} files' },
      'ru-RU',
    )

    expect(filled).toMatchObject({
      files_one: 'файл',
      files_few: '{{count}} files',
      files_many: '{{count}} files',
      files_other: '{{count}} files',
    })
  })
})

it('keeps locale names inside the generated loader script', async () => {
  const { load } = i18nLocaleBundlesPlugin({
    localesDir: '.',
    defaultLocale: 'en-US',
    locales: ['en-US', 'x-</script>'],
  })
  if (typeof load !== 'function') throw new TypeError('Expected locale loader')
  const code = await Reflect.apply(load, {}, ['\0virtual:i18n-locale-bundles'])
  expect(code).toContain('virtual:i18n-locale-bundle/en-US')
  expect(code).not.toContain('</script>')
})
