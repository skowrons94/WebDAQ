import { describe, expect, it } from 'vitest'
import { bothNames, siteEnv } from '@/lib/env-alias'

describe('environment variables under their WEBDAQ_ and older names', () => {
  it('the WEBDAQ_ name is read', () => {
    expect(siteEnv('CONDA_ENV', { WEBDAQ_CONDA_ENV: 'daq' })).toBe('daq')
  })
  it('the older name keeps working', () => {
    expect(siteEnv('CONDA_ENV', { LUNA_CONDA_ENV: 'luna2' })).toBe('luna2')
    expect(siteEnv('ENV_PREFIX', { LUNA_ENV_PREFIX: '/opt/env' })).toBe('/opt/env')
    expect(siteEnv('FRONTEND_PORT', { LUNADAQ_FRONTEND_PORT: '3001' })).toBe('3001')
  })
  it('where both are set the WEBDAQ_ one wins', () => {
    expect(siteEnv('CONDA_ENV', { LUNA_CONDA_ENV: 'old', WEBDAQ_CONDA_ENV: 'new' })).toBe('new')
  })
  it('a variable set to nothing is not a choice', () => {
    expect(siteEnv('CONDA_ENV', { WEBDAQ_CONDA_ENV: '', LUNA_CONDA_ENV: 'old' })).toBe('old')
    expect(siteEnv('CONDA_ENV', { WEBDAQ_CONDA_ENV: '' })).toBe(undefined)
    expect(siteEnv('CONDA_ENV', {})).toBe(undefined)
  })
  it('a child process is told under both names, so an older backend still finds it', () => {
    expect(bothNames('LAUNCHER_PID', '4242')).toEqual({ WEBDAQ_LAUNCHER_PID: '4242', LUNA_LAUNCHER_PID: '4242' })
  })
})
