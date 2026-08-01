# Security Policy

## Supported versions

The project is still in alpha. Only the latest version of the `main` branch
receives security fixes.

## Reporting a vulnerability

Do not open a public issue for an unpatched vulnerability. Use the repository's
private **Security → Report a vulnerability** form on GitHub. If that form is
not available, contact the maintainers privately before publishing exploitable
details.

Please include, when possible:

- the affected version or commit;
- prerequisites and reproduction steps;
- the estimated impact;
- a proposed fix, if you have one.

Do not attach real secrets, videos of people, or production data. An
acknowledgement and remediation timeline will be provided through the private
channel used for the report.

## Deployment model

Running the dashboard without `PEUPLC_ADMIN_PASSWORD` is a development
mode and must not be exposed to the Internet. In production, place services
behind a firewall or TLS reverse proxy, use random secrets, and expose MediaMTX
ports only to networks that require them.
