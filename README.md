# halalify

## Secret scanning

Commits are scanned for API keys and other hardcoded secrets with
[gitleaks](https://github.com/gitleaks/gitleaks). Run this once after cloning:

```bash
brew install gitleaks
git config core.hooksPath .githooks
```
