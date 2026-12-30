// Starts the API (port 8000) and the dashboard (port 3000) together; Ctrl+C stops both.
import { spawn, spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const web = join(root, 'web');
const isWindows = process.platform === 'win32';
const python = join(root, 'api', '.venv', isWindows ? 'Scripts/python.exe' : 'bin/python');
const next = join(web, 'node_modules', 'next', 'dist', 'bin', 'next');
const frontendPort = process.env.FRONTEND_PORT || '3000';

if (!existsSync(python) || !existsSync(next)) {
  console.error('Dependencies are missing. Run `npm install` from the repository root first.');
  process.exit(1);
}

const apiArgs = ['-m', 'uvicorn', 'api.main:app', '--host', '127.0.0.1', '--port', '8000'];
if (existsSync(join(root, '.env'))) apiArgs.push('--env-file', '.env');

const children = [
  { name: 'api', process: spawn(python, apiArgs, { cwd: root, stdio: 'inherit' }) },
  {
    name: 'web',
    process: spawn(process.execPath, [next, 'dev', '--port', frontendPort], {
      cwd: web,
      stdio: 'inherit',
      env: { ...process.env, NEXT_PUBLIC_API_URL: process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000' },
    }),
  },
];

let stopping = false;
function stop(code) {
  if (stopping) return;
  stopping = true;
  for (const { process: child } of children) {
    if (child.exitCode !== null || child.pid === undefined) continue;
    if (isWindows) spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' });
    else child.kill('SIGTERM');
  }
  process.exit(code);
}

for (const { name, process: child } of children) {
  child.on('error', (error) => { console.error(`${name} failed to start: ${error.message}`); stop(1); });
  child.on('exit', (code) => { if (!stopping) { console.error(`${name} exited with code ${code}.`); stop(code ?? 1); } });
}
process.on('SIGINT', () => stop(0));
process.on('SIGTERM', () => stop(0));

console.log(`API: http://localhost:8000 | Dashboard: http://localhost:${frontendPort}`);
console.log('The first start downloads embedding models; wait for GET /api/health to report ingestion.ready: true before asking questions.');
