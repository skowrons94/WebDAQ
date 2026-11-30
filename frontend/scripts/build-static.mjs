// Build the pages as plain files (out/) for the DAQ server to serve itself.
// A script rather than "VAR=1 next build" so that it runs the same in a
// Windows shell.
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(import.meta.url)

const result = spawnSync(process.execPath, [require.resolve('next/dist/bin/next'), 'build'], {
  cwd: frontend,
  stdio: 'inherit',
  env: {
    ...process.env,
    WEBDAQ_STATIC: '1',
    // Served by the DAQ server itself: its address is the page's own.
    NEXT_PUBLIC_API_URL: '',
  },
})
if (result.status !== 0) process.exit(result.status ?? 1)

console.log('\nStatic pages written to frontend/out/. Start the DAQ server and open it in a browser.')
