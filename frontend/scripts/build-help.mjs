// Put the documentation where the pages can read it: doc/*.md and doc/imgs/
// are copied to public/help-files/, with a list of the chapters in the order
// of doc/index.rst. Both builds then carry the manual with them (next build
// serves public/, the static export copies it into out/), so the Help page
// works on a computer that has never seen the internet. Nothing is rendered
// here: the pages show the Markdown themselves (src/components/help).
//
// Run before every build and before `npm run dev` (package.json).
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const frontend = join(dirname(fileURLToPath(import.meta.url)), '..')
const doc = process.env.WEBDAQ_DOC_DIR || join(frontend, '..', 'doc')
const out = join(frontend, 'public', 'help-files')

/** The chapters of index.rst: [{ id, group }], in reading order. */
export function chapters(indexRst) {
  const found = []
  let group = ''
  let inToctree = false
  for (const line of indexRst.split(/\r?\n/)) {
    if (/^\.\. toctree::/.test(line)) { inToctree = true; group = ''; continue }
    if (!inToctree) continue
    const caption = /^\s+:caption:\s*(.+)$/.exec(line)
    if (caption) { group = caption[1].trim(); continue }
    const entry = /^\s+([A-Za-z0-9_-]+)\.md\s*$/.exec(line)
    if (entry) { found.push({ id: entry[1], group }); continue }
    if (line.trim() && !/^\s/.test(line)) inToctree = false
  }
  return found
}

function title(markdown, fallback) {
  const found = /^#\s+(.+?)\s*$/m.exec(markdown)
  return found ? found[1].replace(/[`*]/g, '') : fallback
}

function main() {
  if (!existsSync(join(doc, 'index.rst'))) {
    // A build from the frontend alone (no doc/ beside it): keep what an
    // earlier build put there, or say that there is no manual.
    if (!existsSync(join(out, 'manifest.json'))) {
      mkdirSync(out, { recursive: true })
      writeFileSync(join(out, 'manifest.json'), JSON.stringify({ docs: [] }) + '\n')
      console.warn(`build-help: no documentation at ${doc}; the Help page will say so.`)
    }
    return
  }
  rmSync(out, { recursive: true, force: true })
  mkdirSync(out, { recursive: true })
  const docs = []
  for (const { id, group } of chapters(readFileSync(join(doc, 'index.rst'), 'utf8'))) {
    const source = join(doc, `${id}.md`)
    if (!existsSync(source)) continue
    const markdown = readFileSync(source, 'utf8')
    writeFileSync(join(out, `${id}.md`), markdown)
    docs.push({ id, group, title: title(markdown, id) })
  }
  if (existsSync(join(doc, 'imgs'))) {
    cpSync(join(doc, 'imgs'), join(out, 'imgs'), { recursive: true })
  }
  writeFileSync(join(out, 'manifest.json'), JSON.stringify({ docs }, null, 1) + '\n')
  const pictures = existsSync(join(out, 'imgs')) ? readdirSync(join(out, 'imgs')).length : 0
  console.log(`build-help: ${docs.length} chapters and ${pictures} pictures in public/help-files/`)
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) main()
