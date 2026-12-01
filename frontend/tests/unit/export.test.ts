import { describe, expect, it } from 'vitest'
import {
  NO_RUN_FILTER, chosenBytes, chosenFiles, cleanDepositForm, defaultContents, depositActions, depositFormProblems,
  depositPercent, depositStateLabel, downloadCommand, exportOutputText, exportProblem, exportStateLabel,
  filterSelection, fitsOnDisk, formatSize, orcidProblem, percent, publishWarning, repositoryChoice, repositoryName,
  runListText,
  type DepositForm, type ExportEstimate,
} from '@/lib/export'

const estimate: ExportEstimate = {
  runs: [41, 42], n_runs: 2, skipped: [], description: 'runs 41, 42', left_out: 0, log_entries: 1,
  by_content: {
    raw: { files: 2, bytes: 5 * 1024 ** 3 }, converted: { files: 0, bytes: 0 },
    metadata: { files: 4, bytes: 24000 }, monitoring: { files: 4, bytes: 1000 },
  },
  total_bytes: 0, total_files: 0, free_bytes: 7 * 1024 ** 3, needed_bytes: 0, reserve_bytes: 1024 ** 3, fits: true,
}

const form: DepositForm = {
  title: 'Alpha capture on 14N', description: 'Runs.', creators: [{ name: 'Maria Rossi', orcid: '0000-0002-1825-0097' }],
  keywords: ['a'], license: 'CC-BY-4.0', funding: [], publication_date: '2026-04-01', version: '', publisher: '',
  related: [], collected_from: '2026-03-14', collected_to: '2026-03-15',
}

describe('sizes and run lists', () => {
  it('a size is said in the unit a person reads', () => {
    expect(formatSize(0)).toBe('0 B')
    expect(formatSize(1023)).toBe('1023 B')
    expect(formatSize(1536)).toBe('1.5 kB')
    expect(formatSize(300 * 1024 * 1024)).toBe('300 MB')
    expect(formatSize(5 * 1024 ** 3)).toBe('5.0 GB')
    expect(formatSize(3000 * 1024 ** 4)).toBe('3000 TB')
    expect(formatSize(null)).toBe('')
    expect(formatSize(-1)).toBe('')
  })
  it('run numbers are written as ranges', () => {
    expect(runListText([43, 41, 42, 50])).toBe('41–43, 50')
    expect(runListText([1, 2])).toBe('1, 2')
    expect(runListText([7, 7])).toBe('7')
    expect(runListText([])).toBe('')
    expect(runListText([1, 3, 5, 7, 9], 3)).toBe('1, 3, 5, … (5 runs)')
  })
  it('progress stays between nothing and everything', () => {
    expect(percent(50, 200)).toBe(25)
    expect(percent(300, 200)).toBe(100)
    expect(percent(5, 0)).toBe(0)
    expect(percent(null, 10)).toBe(0)
  })
})

describe('the export dialog', () => {
  it('starts with what the server marks as usual', () => {
    expect(defaultContents([
      { key: 'raw', label: '', description: '', default: true },
      { key: 'converted', label: '', description: '', default: false },
    ])).toEqual(['raw'])
  })
  it('the size follows the boxes without asking again', () => {
    expect(chosenBytes(estimate, ['metadata', 'monitoring'])).toBe(25000)
    expect(chosenFiles(estimate, ['raw', 'metadata'])).toBe(6)
    expect(chosenBytes(estimate, ['unknown'])).toBe(0)
    expect(chosenBytes(null, ['raw'])).toBe(0)
  })
  it('room is kept free for data taking', () => {
    expect(fitsOnDisk(5 * 1024 ** 3, estimate)).toBe(true)
    expect(fitsOnDisk(6 * 1024 ** 3 + 1, estimate)).toBe(false)
    expect(fitsOnDisk(10 ** 15, { free_bytes: null, reserve_bytes: 1 })).toBe(true)
    expect(fitsOnDisk(1, null)).toBe(true)
  })
  it('says why an export cannot start', () => {
    expect(exportProblem(null, ['raw'])).toBe('Working out the size…')
    expect(exportProblem(estimate, [])).toBe('Choose at least one thing to put in.')
    expect(exportProblem({ ...estimate, n_runs: 0 }, ['raw'])).toBe('No run to export.')
    expect(exportProblem({ ...estimate, free_bytes: 2 * 1024 ** 3 }, ['raw'])).toContain('Not enough room on the disk: 5.0 GB to write, 2.0 GB free')
    expect(exportProblem({ ...estimate, free_bytes: 2 * 1024 ** 3 }, ['metadata'])).toBe('')
    expect(exportProblem(estimate, ['raw', 'metadata'])).toBe('')
  })
  it('a filter with nothing in it is every run, and a backwards range is said', () => {
    expect(filterSelection(NO_RUN_FILTER)).toEqual({ all: true })
    expect(filterSelection({ ...NO_RUN_FILTER, from: '2026-03-14', flags: ['good'] }))
      .toEqual({ filter: { from: '2026-03-14', to: null, run_types: [], flags: ['good'] } })
    expect(filterSelection({ ...NO_RUN_FILTER, from: '2026-03-15', to: '2026-03-14' })).toBe('The range ends before it starts.')
  })
  it('states and outputs are said in words', () => {
    expect(exportStateLabel({ status: 'building' })).toBe('Being written')
    expect(exportStateLabel({ status: 'done', verifying: { started: '', done_bytes: 0, total_bytes: 1 } })).toBe('Being checked')
    expect(exportStateLabel({ status: 'interrupted' })).toBe('Interrupted')
    expect(exportOutputText({ outputs: [{ name: 'a.zip', bytes: 2048 }], format: 'zip', bytes: 2048 })).toBe('one zip file, 2.0 kB')
    expect(exportOutputText({ outputs: [{ name: 'a', bytes: 1 }, { name: 'b', bytes: 1 }], format: 'split', bytes: 2 })).toBe('2 zip files, 2 B')
    expect(exportOutputText({ outputs: [{ name: 'a', bytes: 1 }], format: 'directory', bytes: 1 })).toBe('a directory, 1 B')
    expect(exportOutputText({ outputs: [], format: 'zip', bytes: null })).toBe('')
  })
  it('the command for a script names the part and never holds a token', () => {
    const one = downloadCommand('http://daq:5001', { id: 'X', outputs: [{ name: 'a.zip', bytes: 1 }] })
    expect(one).toBe('curl -C - -H "Authorization: Bearer $WEBDAQ_TOKEN" -o "a.zip" "http://daq:5001/exports/X/download"')
    const part = downloadCommand('http://daq:5001', { id: 'X', outputs: [{ name: 'a.zip', bytes: 1 }, { name: 'b c.zip', bytes: 1 }] }, 'b c.zip')
    expect(part).toContain('/exports/X/download?part=b%20c.zip')
  })
})

describe('deposits', () => {
  it('an ORCID iD is checked by its last digit', () => {
    expect(orcidProblem('')).toBe('')
    expect(orcidProblem('0000-0002-1825-0097')).toBe('')
    expect(orcidProblem('https://orcid.org/0000-0002-1694-233X')).toBe('')
    expect(orcidProblem('0000-0002-1825-0098')).toContain('mistyped')
    expect(orcidProblem('1234')).toContain('sixteen digits')
  })
  it('a form that can be a deposit has no problems', () => {
    expect(depositFormProblems(form)).toEqual([])
  })
  it('what is missing or wrong is said, each thing once', () => {
    expect(depositFormProblems({ ...form, title: ' ' })).toEqual(['Give the deposit a title.'])
    expect(depositFormProblems({ ...form, creators: [{ name: ' ' }] })).toEqual(['Name at least one creator.'])
    expect(depositFormProblems({ ...form, creators: [...form.creators, { name: '', affiliation: 'INFN' }] }))
      .toEqual(['A creator has an ORCID iD or an affiliation but no name.'])
    expect(depositFormProblems({ ...form, creators: [{ name: 'Luca', orcid: '0000-0002-1825-0098' }] })[0]).toMatch(/^Luca: One digit/)
    expect(depositFormProblems({ ...form, publication_date: '' })).toEqual(['Give the publication date.'])
    expect(depositFormProblems({ ...form, collected_from: '2026-03-16' })).toEqual(['The data taking ends before it starts.'])
    expect(depositFormProblems({ ...form, related: [{ identifier: 'my thesis', relation: 'ispartof' }] }))
      .toEqual(['"my thesis" is not a DOI or a web address.'])
    expect(depositFormProblems({ ...form, related: [{ identifier: '10.1103/PhysRevC.1.1', relation: 'cites' },
                                                    { identifier: ' ', relation: 'cites' }] })).toEqual([])
  })
  it('the form is sent without its empty rows', () => {
    const sent = cleanDepositForm({
      ...form, title: '  T  ', keywords: ['a', ' ', ' b'], funding: [''],
      creators: [{ name: ' Maria Rossi ', orcid: ' ', affiliation: ' INFN ', ror: '02s8k0k61' }, { name: '' }, { name: 'L', ror: 'x' }],
      related: [{ identifier: ' ', relation: 'cites' }, { identifier: ' 10.1/x ', relation: 'cites' }],
    })
    expect(sent.title).toBe('T')
    expect(sent.keywords).toEqual(['a', 'b'])
    expect(sent.funding).toEqual([])
    expect(sent.creators).toEqual([{ name: 'Maria Rossi', affiliation: 'INFN', ror: '02s8k0k61' }, { name: 'L' }])
    expect(sent.related).toEqual([{ identifier: '10.1/x', relation: 'cites' }])
  })
  it('only an administrator acts, and each state allows what makes sense', () => {
    const none = depositActions({ status: 'draft', test: false }, false)
    expect(Object.values(none).some(Boolean)).toBe(false)
    expect(depositActions({ status: 'uploading', test: true }, true)).toMatchObject({ stop: true, publish: false, discard: false })
    expect(depositActions({ status: 'interrupted', test: true }, true)).toMatchObject({ resume: true, discard: true, publish: false })
    expect(depositActions({ status: 'draft', test: false }, true)).toMatchObject({ publish: true, discard: true, refresh: true, remove: false })
    // What is published with a real DOI stays; a test one can be taken off again.
    expect(depositActions({ status: 'published', test: false }, true)).toMatchObject({ remove: false, discard: false, publish: false, newVersion: true })
    expect(depositActions({ status: 'published', test: true }, true).remove).toBe(true)
    expect(depositActions({ status: 'discarded', test: false }, true)).toMatchObject({ remove: true, resume: false })
    expect(depositActions({ status: 'submitted', test: false }, true)).toMatchObject({ refresh: true, publish: false, discard: false })
  })
  it('progress is of the dataset first, then of the files', () => {
    expect(depositPercent({ status: 'building', done_bytes: 0, total_bytes: 0, build: { done_bytes: 1, total_bytes: 4, status: 'building' } })).toBe(25)
    expect(depositPercent({ status: 'uploading', done_bytes: 30, total_bytes: 60 })).toBe(50)
    expect(depositPercent({ status: 'draft', done_bytes: 0, total_bytes: 0 })).toBe(100)
    expect(depositStateLabel('draft')).toBe('Draft, not public')
  })
  it('the repository is named, and which of the three it is', () => {
    const three = { sandbox: 'https://sandbox.zenodo.org', production: 'https://zenodo.org' }
    expect(repositoryChoice({ ...three, base_url: 'https://sandbox.zenodo.org' })).toBe('sandbox')
    expect(repositoryChoice({ ...three, base_url: 'https://zenodo.org' })).toBe('production')
    expect(repositoryChoice({ ...three, base_url: 'https://data.example.org' })).toBe('other')
    expect(repositoryName('https://zenodo.org')).toBe('Zenodo')
    expect(repositoryName('https://sandbox.zenodo.org')).toBe('the Zenodo sandbox')
    expect(repositoryName('https://data.example.org/x')).toBe('data.example.org')
    expect(repositoryName('not an address')).toBe('not an address')
  })
  it('publishing is explained before it is confirmed', () => {
    const real = publishWarning({ test: false, base_url: 'https://zenodo.org', community: '', runs: [41, 42] })
    expect(real[0]).toContain('public on Zenodo')
    expect(real[0]).toContain('This cannot be undone.')
    expect(real[1]).toContain('2 runs')
    expect(real).toHaveLength(2)
    const test = publishWarning({ test: true, base_url: 'https://sandbox.zenodo.org', community: 'luna', runs: [41] })
    expect(test[0]).toContain('curators of the community "luna"')
    expect(test[test.length - 1]).toContain('not a real one')
  })
})
