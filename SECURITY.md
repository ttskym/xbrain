# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in xBrain (such as credential leakage, path traversal, OAuth bypass, or unsafe deserialization), please **do not open a public issue**.

Instead, report it privately via GitHub Security Advisories on this repository so we can investigate and patch it before public disclosure.

## Design Boundaries

- Never commit real `.env` files, API keys, or database passwords.
- Public `/mcp-external` endpoints automatically strip client-local filesystem `locator` paths and enforce workspace privacy rules (`work` / `private`).
