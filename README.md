# Claude Code Starter

[![CI](https://img.shields.io/github/actions/workflow/status/McCarthyCode/claude-code-starter/ci.yml?branch=main&label=CI)](https://github.com/McCarthyCode/claude-code-starter/actions/workflows/ci.yml)
[![Release status](https://img.shields.io/github/actions/workflow/status/McCarthyCode/claude-code-starter/release.yml?branch=main&label=release%20status)](https://github.com/McCarthyCode/claude-code-starter/actions/workflows/release.yml)
[![Latest release](https://img.shields.io/github/v/release/McCarthyCode/claude-code-starter?sort=semver&label=latest%20release)](https://github.com/McCarthyCode/claude-code-starter/releases/latest)
[![License](https://img.shields.io/github/license/McCarthyCode/claude-code-starter)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.13-blue?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20WSL-lightgrey)](#supported-platforms)

> **Status: work in progress.** The pieces below are landing one release at a
> time. Until the quickstart is finished, treat this repo as a preview.

A drop-in [Claude Code](https://claude.com/claude-code) setup for your
repository. Clone it, run one command, and your agent works inside safe limits:

- **Guardrail hooks** that block risky commands before they run: force-pushing
  to the default branch, deleting outside the repo, reading secret files, piping
  downloads into a shell, and more. You can tune every pattern.
- **A bot identity you bring yourself.** Commits and pull requests the agent
  makes go out under your own GitHub App, not your personal account, and never
  get merged by the agent.
- **Slash commands and skills** for opening a PR, writing its runbook and
  reviewing a change.
- **A `CLAUDE.md` template** that tells the agent how your project works.

## Install

```sh
git clone https://github.com/McCarthyCode/claude-code-starter.git
./claude-code-starter/install.sh /path/to/your/repo
```

Today `install.sh` copies the files under `template/` into your repo. It
won't overwrite a file you already have unless you pass `--force`. A full
quickstart, with settings merging and a walkthrough, comes in a later release.

## Supported platforms

- **Linux** and **macOS** are supported. CI tests every change on Ubuntu and
  macOS.
- **Windows via [WSL](https://learn.microsoft.com/windows/wsl/)** is
  supported: run Claude Code and the installer inside your WSL distribution.
- **Native Windows isn't supported.** There, Claude Code runs hooks through Git
  Bash, with different Python launchers, paths and line endings, which the hooks
  don't handle yet. Native support may come in a later release if there's
  demand.

## Layout

```
template/            what install.sh copies into your repo
  CLAUDE.md          instructions for the agent, filled in for your project
  .claude/           settings, hooks, commands and skills
install.sh           ./install.sh [--force] /path/to/repo
tests/               pytest suite, including an end-to-end install test
docs/                guides for using and maintaining the starter
.github/workflows/   CI and release automation
```

Planned, and not here yet: the guardrail hooks, the bot identity setup guide,
the slash commands and skills, and the walkthrough.

## Contributing

See [CLAUDE.md](CLAUDE.md) for how this repo is worked on, and
[docs/maintaining.md](docs/maintaining.md) for CI and releases.

## License

[MIT](LICENSE)
