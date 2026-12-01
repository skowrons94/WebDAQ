/**
 * Two ways to build the pages.
 *
 *   npm run build:static   plain files in out/, served by the DAQ server
 *                          itself — one process, one port, no Node.js at run
 *                          time (server/app/routes/ui.py). What an
 *                          installation runs.
 *   npm run build          the Next.js server (npm run dev / npm run start),
 *                          for development: it serves the pages and talks to
 *                          a DAQ server at NEXT_PUBLIC_API_URL. It neither
 *                          starts nor stops that server (scripts/lunadaq
 *                          starts both).
 *
 * What only the Next.js server can do — the routes that write files — is in
 * files named *.server.ts(x). The static build leaves them out by not listing
 * that extension; the DAQ server answers the same addresses itself.
 *
 * @type {import('next').NextConfig}
 */
const staticBuild = process.env.WEBDAQ_STATIC === '1'

const nextConfig = {
  pageExtensions: staticBuild
    ? ['tsx', 'ts', 'jsx', 'js']
    : ['server.tsx', 'server.ts', 'tsx', 'ts', 'jsx', 'js'],
  // An export is written to distDir: out/, so the two builds do not overwrite each other.
  ...(staticBuild ? { output: 'export', distDir: 'out', images: { unoptimized: true } } : {}),
}

export default nextConfig
