/**
 * What to type on the DAQ computer when the DAQ server does not answer.
 *
 * The same texts as server/app/utils/platform_hints.py (service_command,
 * service_install_command, service_shell). They are written here a second
 * time because this is shown exactly when the server cannot be asked; a
 * server test (tests/test_service_only.py) keeps the two in step.
 */

export type DaqSystem = 'linux' | 'windows' | 'container'

export type ServiceHelp = {
  system: DaqSystem
  label: string
  /** Where the commands are typed. */
  where: string
  steps: { what: string; command: string }[]
}

export const SERVICE_HELP: ServiceHelp[] = [
  {
    system: 'linux',
    label: 'Linux',
    where: 'In a terminal on the DAQ computer, in the WebDAQ folder',
    steps: [
      { what: 'See whether the service is installed and running', command: 'python scripts/standalone.py service status' },
      { what: 'Start it', command: 'python scripts/standalone.py service start' },
      { what: 'Read why it stopped', command: 'python scripts/standalone.py service logs' },
      { what: 'If it says "not installed", install it once', command: 'python scripts/standalone.py service install <working directory>' },
    ],
  },
  {
    system: 'windows',
    label: 'Windows',
    where: 'In a Command Prompt opened with "Run as administrator", in the WebDAQ folder',
    steps: [
      { what: 'See whether the service is installed and running', command: 'webdaq service status' },
      { what: 'Start it', command: 'webdaq service start' },
      { what: 'Read why it stopped', command: 'webdaq service logs' },
      { what: 'If it says "not installed", install it once', command: 'webdaq service install <working directory>' },
    ],
  },
  {
    system: 'container',
    label: 'Docker',
    where: 'In a terminal on the computer that runs the container, in the WebDAQ folder',
    steps: [
      { what: 'See whether the container is running', command: 'docker compose ps' },
      { what: 'Start it', command: 'docker compose up -d' },
      { what: 'Read why it stopped', command: 'docker compose logs --tail 50 webdaq' },
    ],
  },
]
