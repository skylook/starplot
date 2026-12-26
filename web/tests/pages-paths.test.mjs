import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
  copyFileSync, existsSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

function build(t, charts, prepare = () => {}) {
  const cwd = mkdtempSync(join(tmpdir(), 'starplot-pages-'));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  mkdirSync(join(cwd, 'tools'));
  for (const file of ['Makefile', 'tools/package_pages.mjs']) {
    copyFileSync(new URL('../../' + file, import.meta.url), join(cwd, file));
  }
  mkdirSync(join(cwd, 'site exports'));
  prepare(cwd);
  mkdirSync(join(cwd, 'site', 'exports'), { recursive: true });
  symlinkSync('site/exports', join(cwd, 'alias'));
  symlinkSync('../site exports', join(cwd, 'site', 'alias'));
  // Stop at the clean-build boundary without letting Zensical remove any input.
  writeFileSync(join(cwd, 'zensical'), '#!/bin/sh\ntouch started\nexit 42\n', { mode: 0o755 });
  const result = spawnSync('make', ['docs-pages', 'CHARTS=' + charts], {
    cwd, encoding: 'utf8', env: { ...process.env, PATH: cwd + ':' + process.env.PATH },
  });
  assert.ifError(result.error);
  return { ...result, started: existsSync(join(cwd, 'started')) };
}

for (const path of ['site', 'site/exports', 'site exports/../site/exports', 'alias', 'site/alias']) {
  test('docs-pages rejects before cleaning: ' + path, t => {
    const result = build(t, path);
    assert.equal(result.started, false);
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /CHARTS.*outside.*site/);
  });
}

test('docs-pages refuses a symlinked output directory', t => {
  const result = build(t, 'site exports', cwd => {
    mkdirSync(join(cwd, 'other'));
    symlinkSync('other', join(cwd, 'site'));
  });
  assert.equal(result.started, false);
  assert.match(result.stderr, /symlinked site/);
});

test('docs-pages rejects a linked export before deleting its target', t => {
  const result = build(t, 'site exports', cwd => {
    mkdirSync(join(cwd, 'site'));
    writeFileSync(join(cwd, 'site', 'gem.html'), 'only copy');
    symlinkSync('../site/gem.html', join(cwd, 'site exports', 'gem.html'));
  });
  assert.equal(result.started, false);
  assert.match(result.stderr, /gem.html/);
});

test('docs-pages detects an existing Site on case-insensitive volumes', t => {
  let insensitive;
  const result = build(t, 'Site', cwd => {
    mkdirSync(join(cwd, 'Site'));
    insensitive = existsSync(join(cwd, 'site'));
  });
  assert.equal(result.started, !insensitive);
});

test('docs-pages checks the physical parent of a symlink before joining filenames', t => {
  const result = build(t, 'nested/..', cwd => {
    mkdirSync(join(cwd, 'site exports', 'child'));
    symlinkSync('site exports/child', join(cwd, 'nested'));
    symlinkSync('../site/gem.html', join(cwd, 'site exports', 'gem.html'));
  });
  assert.equal(result.started, false);
  assert.match(result.stderr, /gem.html/);
});

test('docs-pages accepts a similarly named sibling with spaces', t => {
  assert.equal(build(t, 'site exports').started, true);
});
