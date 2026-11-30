/**
 * Settings read from the environment under a WEBDAQ_ name, and under the name
 * they had when the program belonged to one laboratory.
 *
 * WEBDAQ_CONDA_ENV is what an installation is told to set. LUNA_CONDA_ENV (or
 * LUNADAQ_… for the launcher script's own settings) is what existing ones have
 * in their shell profiles, so it is still read, silently; where both are set
 * the WEBDAQ_ one wins.
 */

const OLD_PREFIXES = ['LUNA_', 'LUNADAQ_']

type Env = Record<string, string | undefined>

/** The value of WEBDAQ_<name>, else of its older name, else undefined. */
export function siteEnv(name: string, env: Env = process.env): string | undefined {
  for (const prefix of ['WEBDAQ_', ...OLD_PREFIXES]) {
    const value = env[prefix + name]
    // Set but empty is not a choice: fall through to the next name.
    if (value !== undefined && value !== '') return value
  }
  return undefined
}

/**
 * What a child process is given so that it finds a value under either name:
 * a backend from before the WEBDAQ_ names reads the old one.
 */
export function bothNames(name: string, value: string): Record<string, string> {
  return { [`WEBDAQ_${name}`]: value, [`LUNA_${name}`]: value }
}
