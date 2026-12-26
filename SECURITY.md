# Security policy

## Report a vulnerability

Please do not open a public issue for a suspected vulnerability.

Use **Report a vulnerability** on this repository's [Security tab](https://github.com/Conscendo-Consulting/azure-healthcare-interop/security) to send a private report. If that option is unavailable, [contact conscendo](https://conscendoconsulting.com/connect/) to arrange a private channel before sharing details.

Include the affected commit or release, steps to reproduce and the impact you expect. Use synthetic data only. Never send patient information, credentials or tokens.

## Scope

This repository is a reference architecture with a sample implementation that uses synthetic data. Fixes are made on `main`. Earlier releases are not patched.

Review the [threat model](docs/threat-model.md) for the implemented controls and the operator's responsibilities. Vulnerabilities in Azure services or third-party dependencies should also be reported to their maintainers.
