// @vitest-environment node

import { execFileSync } from 'node:child_process'
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { expect, it } from 'vite-plus/test'

it('compares a namespace containing spaces and parentheses as a single Git path', async () => {
  const cwd = await mkdtemp(path.join(tmpdir(), 'dify-i18n-diff-'))
  try {
    const git = (...args: string[]) => execFileSync('git', args, { cwd })
    const base = path.join(cwd, 'i18n/locales/en-US', 'release notes (UK)')
    await mkdir(path.dirname(base), { recursive: true })
    await mkdir(path.join(cwd, 'scripts'))
    await copyFile(
      new URL('../analyze-i18n-diff.ts', import.meta.url),
      path.join(cwd, 'scripts/analyze-i18n-diff.ts'),
    )
    await writeFile(
      `${base}.ts`,
      "const translation = { title: 'Old' }\nexport default translation",
    )
    git('init', '-q', '-b', 'main')
    git('add', 'i18n')
    git(
      '-c',
      'user.name=Test',
      '-c',
      'user.email=test@example.invalid',
      'commit',
      '-qm',
      'baseline',
    )
    await rm(`${base}.ts`)
    await writeFile(`${base}.json`, JSON.stringify({ title: 'New' }))

    execFileSync(process.execPath, ['scripts/analyze-i18n-diff.ts'], { cwd })

    const report = JSON.parse(await readFile(path.join(cwd, 'i18n-analysis-report.json'), 'utf8'))
    expect(report.summary).toMatchObject({ changedValues: 1, newKeys: 0 })
  } finally {
    await rm(cwd, { recursive: true, force: true })
  }
})
