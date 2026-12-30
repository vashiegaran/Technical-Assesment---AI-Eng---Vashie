import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const webRoot = dirname(fileURLToPath(import.meta.url));

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Without this Turbopack picks the repo root (api/.venv, data/) and hangs compiling.
  turbopack: { root: webRoot },
};

export default nextConfig;
