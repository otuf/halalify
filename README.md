# halalify

## Secret scanning

Commits are scanned for API keys and other hardcoded secrets with
[gitleaks](https://github.com/gitleaks/gitleaks). Run this once after cloning:

```bash
brew install gitleaks
git config core.hooksPath .githooks
```

## Shipping to main

`main` only accepts commits that have passed CI. Run this once after cloning (it needs the
[GitHub CLI](https://cli.github.com), logged in with `gh auth login`):

```bash
git config alias.ship '!scripts/ship.sh'
```

Then, after committing on `main`:

```bash
git ship
```

It runs CI on a temporary branch and moves `main` only if everything passes.
