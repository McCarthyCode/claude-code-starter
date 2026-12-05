# claude-code-starter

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
