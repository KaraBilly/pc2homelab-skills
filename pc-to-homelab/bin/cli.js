#!/usr/bin/env node
/**
 * bin/cli.js — npm/npx entry point for the PC-to-Homelab skill.
 *
 * The skill is a directory (SKILL.md + scripts + playbooks + templates) that
 * runtimes load. Installing it is a directory copy, which `install.sh` already
 * implements for every supported runtime. This wrapper only locates the
 * installed package and delegates, so `npx pc-to-homelab ...` and
 * `./install.sh ...` cannot drift apart.
 */

'use strict';

const { spawnSync } = require('node:child_process');
const { existsSync } = require('node:fs');
const path = require('node:path');

const pkgRoot = path.resolve(__dirname, '..');
const installSh = path.join(pkgRoot, 'install.sh');
const pkg = require(path.join(pkgRoot, 'package.json'));

function usage() {
  const lines = [
    'pc-to-homelab ' + pkg.version + ' — install the PC-to-Homelab agent skill',
    '',
    'Usage:',
    '  npx pc-to-homelab                       dry run: list detected targets',
    '  npx pc-to-homelab --target claude --copy',
    '  npx pc-to-homelab --target all --copy',
    '  npx pc-to-homelab --target claude --verify',
    '  npx pc-to-homelab --target claude --uninstall',
    '',
    'Options (passed through to install.sh):',
    '  --target <list>   claude|workbuddy|codebuddy|agents|codex|all (comma-separated)',
    '  --copy            snapshot the skill into the runtime skills directory',
    '  --link            symlink the skill (only for a real checkout, not npx)',
    '  --dry-run         print what would happen (default)',
    '  --verify          check an existing install',
    '  --uninstall       remove the installed skill',
    '  -h, --help        show this help',
    '  -v, --version     print the package version',
    '',
    'After installing, let Ansible collections resolve once:',
    '  ansible-galaxy collection install -r <skills-dir>/pc-to-homelab/requirements.yml',
  ];
  process.stdout.write(lines.join('\n') + '\n');
}

const args = process.argv.slice(2);

if (args.includes('-h') || args.includes('--help')) {
  usage();
  process.exit(0);
}

if (args.includes('-v') || args.includes('--version')) {
  process.stdout.write(pkg.version + '\n');
  process.exit(0);
}

if (!existsSync(installSh)) {
  process.stderr.write(
    'error: install.sh is missing from the package at ' + pkgRoot + '\n' +
    'This usually means the package was packed with a wrong "files" list.\n'
  );
  process.exit(1);
}

// `npx` runs from an ephemeral cache that npm deletes. A symlink into it would
// dangle the moment the command returns, so refuse --link there instead of
// leaving the user with a broken install.
const fromNpxCache = /[\\/]_npx[\\/]/.test(pkgRoot);
if (fromNpxCache && args.includes('--link')) {
  process.stderr.write(
    'error: --link is not usable under npx: the package lives in an ephemeral\n' +
    'cache that npm removes. Use --copy, or clone the repository and run\n' +
    './install.sh --link from the checkout.\n'
  );
  process.exit(2);
}

if (!process.platform.startsWith('win')) {
  const result = spawnSync('bash', [installSh, ...args], {
    cwd: pkgRoot,
    stdio: 'inherit',
  });

  if (result.error) {
    process.stderr.write('error: could not run install.sh: ' + result.error.message + '\n');
    process.exit(1);
  }
  process.exit(result.status === null ? 1 : result.status);
} else {
  process.stderr.write(
    'error: PC-to-Homelab targets Linux hosts and its installer is bash-only.\n' +
    'Run it on the machine you are turning into the HomeLab, or inside WSL.\n'
  );
  process.exit(1);
}
