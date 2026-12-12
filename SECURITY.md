# Security policy

## Reporting a vulnerability

Do not open a public issue. Report privately through GitHub security advisories:
https://github.com/VictorBraz/mountly/security/advisories/new

Include affected version, steps to reproduce and impact. Redact any tokens or client secrets.

## Scope

In scope:

- Token and credential handling: OAuth tokens and client secrets must stay in the login keyring and reach rclone only through its environment, never the command line, config files or logs.
- Local file safety: anything that could lose, corrupt or expose files in the mount or the cache (for example pending uploads in the cache, or unsafe path handling).

Out of scope: vulnerabilities in rclone, Google services, or your distribution's packages; report those upstream.

## Supported versions

Only the latest release receives fixes.
