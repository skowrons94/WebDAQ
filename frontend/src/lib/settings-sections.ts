/**
 * The sections of the Settings page: their names, groups, and what a change
 * in each one reaches — this experiment, every experiment of the
 * installation, this browser, or the signed-in account. The page (app/
 * settings/page.tsx) puts a component to each id.
 *
 * The ids are what ?view= carries: links between sections, the command
 * palette and the help map (help-map.json) use them, so a section that is
 * renamed keeps its id.
 */

export type SettingsScope = 'experiment' | 'installation' | 'browser' | 'account'
/** Who may change a section: everyone signed in, an operator, an administrator of the experiment or of the installation. */
export type SettingsEditor = 'anyone' | 'operator' | 'experiment-admin' | 'installation-admin'

export interface SettingsSection {
  id: string
  group: string
  label: string
  /** A few words on what is set there, for the list on a phone and under the heading. */
  summary: string
  scope: SettingsScope
  editBy: SettingsEditor
  /** Listed, and reachable by its link, only for an administrator of the installation. */
  adminOnly?: boolean
  /** Listed only where the laboratory uses that module (Settings → Installation). */
  module?: string
}

export const SETTINGS_SECTIONS: SettingsSection[] = [
  { id: 'run-parameters', group: 'Experiment', label: 'Run types and parameters',
    summary: 'Kinds of run, recorded values', scope: 'experiment', editBy: 'operator' },
  { id: 'logbook-entries', group: 'Experiment', label: 'Entry types',
    summary: 'Kinds of logbook entry, attachment size', scope: 'experiment', editBy: 'experiment-admin' },
  { id: 'experiment-description', group: 'Experiment', label: 'Experiment description',
    summary: 'Creators, licence, DOI', scope: 'experiment', editBy: 'operator' },
  { id: 'access', group: 'Experiment', label: 'Access',
    summary: 'Experiment members and roles', scope: 'experiment', editBy: 'experiment-admin' },
  { id: 'demo', group: 'Experiment', label: 'Demo mode',
    summary: 'Simulated board and beam', scope: 'experiment', editBy: 'experiment-admin' },
  { id: 'current', group: 'Hardware', label: 'Current module',
    summary: 'Beam current and charge', scope: 'experiment', editBy: 'operator' },
  { id: 'drivers', group: 'Hardware', label: 'Digitizer drivers',
    summary: 'Installed drivers, plug-ins', scope: 'installation', editBy: 'installation-admin', adminOnly: true },
  { id: 'monitoring', group: 'Services', label: 'Monitoring',
    summary: 'Trend store, Grafana', scope: 'experiment', editBy: 'operator', module: 'monitoring' },
  { id: 'elog', group: 'Services', label: 'External logbook (ELOG)',
    summary: 'ELOG server and account', scope: 'experiment', editBy: 'operator', module: 'elog' },
  { id: 'repository', group: 'Services', label: 'Data repository',
    summary: 'Deposits with a DOI, export retention', scope: 'experiment', editBy: 'experiment-admin' },
  { id: 'notifications', group: 'Alerts', label: 'Notifications',
    summary: 'Destinations and alert rules', scope: 'experiment', editBy: 'experiment-admin' },
  { id: 'appearance', group: 'Interface', label: 'Appearance',
    summary: 'Theme, dashboard views', scope: 'browser', editBy: 'anyone' },
  { id: 'account', group: 'Accounts', label: 'My account',
    summary: 'Password and API tokens', scope: 'account', editBy: 'anyone' },
  { id: 'users', group: 'Accounts', label: 'Users',
    summary: 'Accounts and their roles', scope: 'installation', editBy: 'installation-admin', adminOnly: true },
  { id: 'installation', group: 'Installation', label: 'Installation',
    summary: 'Name, modules, defaults, maintenance', scope: 'installation', editBy: 'installation-admin', adminOnly: true },
  { id: 'experiments', group: 'Installation', label: 'Experiments',
    summary: 'New, open, archive', scope: 'installation', editBy: 'installation-admin', adminOnly: true },
  { id: 'backups', group: 'Installation', label: 'Backups',
    summary: 'Archives of this experiment, restore', scope: 'experiment', editBy: 'installation-admin', adminOnly: true },
]

/** Sections that were merged into another; old links and bookmarks land there. */
export const RENAMED_SECTIONS: Record<string, string> = { graphite: 'monitoring', grafana: 'monitoring' }

/** The sections this person sees: role and the installation's modules. */
export function visibleSections(
  all: SettingsSection[], who: { isInstallationAdmin: boolean; hasModule: (module: string) => boolean },
): SettingsSection[] {
  return all.filter((s) => (!s.adminOnly || who.isInstallationAdmin) && (!s.module || who.hasModule(s.module)))
}

/** The groups, in the order their first section comes. */
export function sectionGroups(sections: SettingsSection[]): { group: string; sections: SettingsSection[] }[] {
  const groups: { group: string; sections: SettingsSection[] }[] = []
  for (const section of sections) {
    const found = groups.find((g) => g.group === section.group)
    if (found) found.sections.push(section)
    else groups.push({ group: section.group, sections: [section] })
  }
  return groups
}

/** The section ?view= asks for, after renames; null when it is not one this person sees. */
export function sectionFromView(view: string | null, sections: SettingsSection[]): string | null {
  if (!view) return null
  const id = RENAMED_SECTIONS[view] ?? view
  return sections.some((s) => s.id === id) ? id : null
}

/** What a change here reaches, named for the person reading it. */
export function scopeText(scope: SettingsScope, names: { experiment?: string; username?: string }): string {
  switch (scope) {
    case 'experiment':
      return names.experiment ? `This experiment only: ${names.experiment}` : 'This experiment only'
    case 'installation':
      return 'The whole installation: every experiment and account'
    case 'browser':
      return 'This browser only'
    case 'account':
      return names.username ? `Your account: ${names.username}` : 'Your account'
  }
}

/**
 * Who may change it, said only to someone who may not; null when this person
 * may (or while the role is not known yet, so nothing flickers).
 */
export function editNote(
  editBy: SettingsEditor,
  who: { role?: string; isInstallationAdmin: boolean },
): string | null {
  if (who.role === undefined) return null
  const canOperate = who.role === 'operator' || who.role === 'admin'
  switch (editBy) {
    case 'anyone':
      return null
    case 'operator':
      return canOperate ? null : 'You can look; an operator or administrator of this experiment can change it.'
    case 'experiment-admin':
      return who.role === 'admin' ? null : 'You can look; an administrator of this experiment can change it.'
    case 'installation-admin':
      return who.isInstallationAdmin ? null : 'Only an administrator of the installation can change it.'
  }
}
