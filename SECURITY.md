# Security policy

## Supported versions

Pinax is at an early `0.1.x` stage. Security fixes are applied to the current
`main` branch.

## Reporting a vulnerability

Please do **not** open a public issue for a security problem. Use GitHub's
private vulnerability reporting on this repository:

<https://github.com/RegeneratusLabs/pinax/security/advisories/new>

Include the affected version or commit, a minimal reproduction, the expected
impact, and whether any real user data or API key was involved. Do not include
real API keys, private case data, or unrelated personal information in the
report.

## Scope and current security model

- Pinax has **no user accounts, RBAC, or built-in authentication**. It binds
  loopback by default and is intended to be exposed only through a trusted
  tailnet or an authenticated reverse proxy. Exposing it directly to the
  public internet is a deployment misconfiguration.
- Remote provider calls are opt-in: `PINAX_REMOTE_ROLES` must name the role
  and the provider's API-key environment variable must be set. A remote
  provider manifest does not bypass that gate; overrides fail closed.
- API keys are read from the environment at call time and must never be
  committed. Job logs, API responses, and evaluation records are designed not
  to echo key values.
- Case data, uploads, and evaluation private fixtures stay local by default.
  When a remote role is enabled, evidence packets (and candidate blocks for
  evaluation) are sent to that provider; raw case photos and uploaded files
  are not included.
- Uploaded non-preview case files are served as attachments with
  `X-Content-Type-Options: nosniff`; only JPEG/PNG/WebP preview images are
  served inline.
- Model installs are explicit; checksum verification is enforced when a
  manifest declares hashes. Prestaged vLLM weights are staged by an operator.
- `PINAX_TRUSTED_HOSTS` is an exact Host allowlist for loopback-bound
  deployments behind a proxy. It does not disable the same-origin `Origin`
  check.

Please report suspected bypasses of these controls through the advisory link
above.
