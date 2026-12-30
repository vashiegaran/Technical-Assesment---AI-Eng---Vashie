// Runs after `npm install`: web dependencies, Python virtual environment, and a default .env.
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const isWindows = process.platform === 'win32';
const venvPython = join(root, 'api', '.venv', isWindows ? 'Scripts/python.exe' : 'bin/python');

function run(command, args, options = {}) {
  return spawnSync(command, args, { cwd: root, stdio: 'inherit', ...options });
}

function findPython() {
  const candidates = isWindows
    ? [['py', ['-3.12']], ['py', ['-3.11']], ['python', []]]
    : [['python3.12', []], ['python3.11', []], ['python3', []], ['python', []]];
  for (const [command, prefix] of candidates) {
    const probe = spawnSync(command, [...prefix, '-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'], { stdio: 'ignore' });
    if (probe.status === 0) return [command, prefix];
  }
  return null;
}

function fail(message) {
  console.error(`\n${message}`);
  process.exit(1);
}

if (!existsSync(join(root, '.env')) && existsSync(join(root, '.env.example'))) {
  copyFileSync(join(root, '.env.example'), join(root, '.env'));
  console.log('Created .env from .env.example (no provider keys: the app runs in mock mode).');
}

console.log('Installing web dependencies...');
if (spawnSync('npm install --prefix web', { cwd: root, stdio: 'inherit', shell: true }).status !== 0) fail('Web dependency install failed.');

if (process.env.SKIP_API_SETUP === '1') process.exit(0);

if (!existsSync(venvPython)) {
  const python = findPython();
  if (!python) fail('Python 3.11 or newer was not found. Install Python 3.12, then run `npm install` again.');
  console.log('Creating api/.venv...');
  if (run(python[0], [...python[1], '-m', 'venv', 'api/.venv']).status !== 0) fail('Could not create api/.venv.');
}

console.log('Installing API dependencies (first run downloads several hundred MB)...');
if (spawnSync(venvPython, ['-m', 'pip', '--version'], { stdio: 'ignore' }).status !== 0) {
  run(venvPython, ['-m', 'ensurepip', '--upgrade']);
}
if (run(venvPython, ['-m', 'pip', 'install', '-r', 'api/requirements.txt']).status !== 0) fail('API dependency install failed.');

if (run(venvPython, ['scripts/seed.py', 'restore', '--if-empty']).status !== 0) fail('Seed restore failed.');
