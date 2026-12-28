# Security policy

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting
(Security → Report a vulnerability). You will get an answer within 3 business days.

## What is enforced on every commit

| Control | Tool | Gate |
|---------|------|------|
| Secrets in code or history | gitleaks (full history) | any finding fails |
| SAST | Semgrep (project rules, OWASP Top 10, python, secrets, dockerfile), Bandit, ruff `S` rules | ERROR / HIGH fails |
| Vulnerable dependencies | pip-audit, hash-locked requirements | any known vuln fails |
| Container image | Trivy vuln + secret scan | HIGH / CRITICAL fails |
| IaC misconfiguration | Trivy config, hadolint | HIGH / CRITICAL, hadolint warning fails |
| Running service (DAST) | OWASP ZAP API scan (authenticated) | FAIL-level rules fail |
| Security regressions | pytest `tests/test_security.py` | any failure fails |

## Suppression policy

A finding may only be suppressed with a written justification next to it:

- Trivy: `.trivyignore.yaml`, each entry needs a `statement` and an `expired_at` date
- ZAP: `.zap/rules.tsv`
- gitleaks: `.gitleaks.toml` allow-list
- Code: inline `# nosec <ID>` / `# noqa: <ID>` with a comment explaining why
- hadolint: inline `# hadolint ignore=<ID>` with a comment explaining why

Every suppression is listed in the README triage table, and changes to these
files are reviewed like code.
