#!/usr/bin/env node
/**
 * bin/check-package.js — prepack guard for the published tarball.
 *
 * Publishing is irreversible in practice (a version number cannot be reused,
 * and unpublishing is only possible for 72h), and the package is
 * worldwide-readable. So the checks here run *before* npm builds the tarball,
 * against the real `npm pack --dry-run` manifest rather than a guess at what
 * the "files" whitelist covers.
 *
 * Exits non-zero to abort `npm pack` / `npm publish`.
 */

'use strict';

const { readFileSync, existsSync, statSync } = require('node:fs');
const { spawnSync } = require('node:child_process');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const problems = [];
const fail = (message) => problems.push(message);

// Anything here missing means `npx pc-to-homelab` cannot do its job: either
// install.sh's verify_install() fails, or the skill scripts are incomplete.
const required = [
  'LICENSE',
  'SKILL.md',
  'README.md',
  'install.sh',
  'requirements.yml',
  'bin/cli.js',
  'bin/check-package.js',
  'scripts/collect_system_info.py',
  'scripts/confirm_targets.py',
  'scripts/lib/planhash.py',
  'configs/services.yaml',
  'configs/risk_levels.yaml',
  'references/storage_safety.md',
  'references/schemas/deployment_plan.schema.json',
  'playbooks/configure_storage.yml',
  'templates/docker-compose/immich.yml',
];

for (const rel of required) {
  if (!existsSync(path.join(root, rel))) fail('missing required file: ' + rel);
}

// The repo keeps its README at the root and the package carries a copy, because
// npm drops a symlink that points outside the package (verified: the tarball ends
// up with no README at all). Two copies can drift, so compare them here.
const repoReadme = path.resolve(root, '..', 'README.md');
if (existsSync(repoReadme) && existsSync(path.join(root, 'README.md'))) {
  const rootText = readFileSync(repoReadme, 'utf8');
  const pkgText = readFileSync(path.join(root, 'README.md'), 'utf8');
  if (rootText !== pkgText) {
    fail(
      'pc-to-homelab/README.md differs from the repo-root README.md. ' +
      'The root copy is the source of truth; run `cp README.md pc-to-homelab/README.md`.'
    );
  }
}

// 1. Ask npm what it would actually ship.
const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
const pack = spawnSync(
  npm,
  ['pack', '--dry-run', '--json', '--ignore-scripts'],
  { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }
);

if (pack.error || pack.status !== 0) {
  process.stderr.write('package check failed: `npm pack --dry-run` did not run\n');
  if (pack.error) process.stderr.write(pack.error.message + '\n');
  if (pack.stderr) process.stderr.write(pack.stderr + '\n');
  process.exit(1);
}

let manifest;
try {
  const parsed = JSON.parse(pack.stdout);
  manifest = Array.isArray(parsed) ? parsed[0] : Object.values(parsed)[0];
} catch (error) {
  process.stderr.write('package check failed: could not parse npm pack output\n');
  process.stderr.write(String(error.message) + '\n');
  process.exit(1);
}

const shipped = (manifest.files || []).map((entry) => entry.path).sort();
const shippedSet = new Set(shipped);

for (const rel of required) {
  if (!shippedSet.has(rel)) {
    fail(rel + ' exists in the repo but is missing from the tarball (check "files")');
  }
}

// 2. Runtime state, caches and bytecode must never be published.
for (const rel of shipped) {
  if (rel.split('/').includes('__pycache__')) fail('__pycache__ would be published: ' + rel);
  else if (rel.endsWith('.pyc')) fail('.pyc bytecode would be published: ' + rel);
  else if (rel.startsWith('state/') && rel !== 'state/.gitignore') {
    fail('runtime state would be published: ' + rel);
  } else if (rel.endsWith('.tgz')) {
    fail('a packed tarball would be published: ' + rel);
  } else if (rel.includes('.bak-')) {
    fail('an installer backup would be published: ' + rel);
  }
}

// 3. SKILL.md is what makes this an Agent Skill. Malformed frontmatter means
//    every runtime silently ignores the package.
const skillPath = path.join(root, 'SKILL.md');
if (existsSync(skillPath)) {
  const text = readFileSync(skillPath, 'utf8');
  if (!text.startsWith('---\n')) {
    fail('SKILL.md frontmatter must be the first line');
  } else {
    const end = text.indexOf('\n---', 4);
    const front = '\n' + (end === -1 ? '' : text.slice(4, end));
    for (const needle of ['\nname: pc-to-homelab\n', '\ndescription:', '\nagent_created: true\n']) {
      if (!front.includes(needle)) fail('SKILL.md frontmatter is missing ' + needle.trim());
    }
  }
  // Every path SKILL.md tells the agent to run must ship as well.
  for (const hit of text.match(/`((?:scripts|configs|references|playbooks|templates)\/[^`*\s]+)`/g) || []) {
    const rel = hit.slice(1, -1);
    if (rel.endsWith('/')) continue;
    if (!shippedSet.has(rel)) fail('SKILL.md references a path that will not ship: ' + rel);
  }
}

// 4. Catch an obvious credential leak in the files that will be public.
const secrets = [
  [/-----BEGIN [A-Z ]*PRIVATE KEY-----/, 'private key material'],
  [/\bgh[pousr]_[A-Za-z0-9]{20,}/, 'GitHub token'],
  [/\bnpm_[A-Za-z0-9]{30,}/, 'npm token'],
  [/\bsk-[A-Za-z0-9]{20,}/, 'API key'],
];
const textFile = /\.(md|sh|py|js|json|ya?ml|j2|conf|txt|schema)$/i;

for (const rel of shipped) {
  if (!textFile.test(rel)) continue;
  const full = path.join(root, rel);
  if (!existsSync(full) || statSync(full).size > 2_000_000) continue;
  const text = readFileSync(full, 'utf8');
  for (const [pattern, label] of secrets) {
    if (pattern.test(text)) fail(`possible ${label} would be published in ${rel}`);
  }
}

if (problems.length) {
  process.stderr.write('package check failed:\n');
  for (const problem of problems) process.stderr.write('  - ' + problem + '\n');
  process.exit(1);
}

const bytes = shipped.reduce((sum, rel) => {
  const entry = (manifest.files || []).find((candidate) => candidate.path === rel);
  return sum + (entry ? entry.size : 0);
}, 0);

process.stdout.write(
  'package check ok: ' + shipped.length + ' files, ' +
  (bytes / 1024).toFixed(0) + ' KiB unpacked, no state, cache or secrets\n'
);
