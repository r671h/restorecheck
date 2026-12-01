# Security policy

`restorecheck` runs next to production databases and handles their backups and credentials, so security
reports are taken seriously.

## Supported versions

During the 0.x series only the latest release receives security fixes.

| Version | Supported |
|---|---|
| latest 0.x release | yes |
| older releases | no |

## Reporting a vulnerability

**Do not open a public issue, discussion or pull request for a vulnerability.**

Report it privately through GitHub:
[Report a vulnerability](https://github.com/r671h/restorecheck/security/advisories/new)
(repository **Security** tab → **Report a vulnerability**).

Please include:

- the affected version (`restorecheck version`) and how it is deployed (pipx, container image, Helm chart);
- a description of the issue and its impact;
- steps to reproduce, ideally with a minimal configuration (replace real secrets and hostnames);
- any suggested fix or mitigation.

## What to expect

- An acknowledgement within 7 days.
- An assessment and, if confirmed, a plan for a fix. Progress is shared in the private advisory.
- A fixed release and a published GitHub security advisory. Reporters are credited unless they prefer
  otherwise.

This is a volunteer-maintained project, so timelines are best effort.

## Scope

Examples of issues that are in scope:

- secrets (passwords, tokens, credentials in URLs) or restored row contents appearing in logs, reports,
  metrics or notifications;
- any write, move or delete on a backup source;
- a restore into a database the tool did not create, or the `external` engine safety checks being bypassed;
- throwaway containers that publish ports, run without resource limits or are left behind;
- temporary files readable by other users or not removed after a run;
- vulnerabilities in the container image or the Helm chart defaults.

Vulnerabilities in third-party dependencies should be reported upstream; a report here is still welcome if
`restorecheck` is affected in a way that needs a change in this project.
