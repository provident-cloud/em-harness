# Install

One command clones the engine and runs the installer:

```sh
gh repo clone provident-cloud/em-harness ~/src/em-harness && ~/src/em-harness/scripts/bootstrap.sh
```

`gh` clones over SSH when its `git_protocol` setting is `ssh`. Without `gh`, `git clone` the repository's SSH or HTTPS URL into `~/src/em-harness` and run `scripts/bootstrap.sh` from there.

macOS and Linux. On Windows, use WSL. Do not run it as root or with sudo; it installs into your own home directory. It is safe to re-run: every step checks first and changes only what is missing.

## What it does

Each step prints `[ok]`, `[skip]`, `[warn]` or `[fail]`. Steps 1 to 3 must succeed; the others warn and carry on, and the summary at the end lists what is degraded. Detail goes to a log in `$TMPDIR`.

| step | what happens |
| --- | --- |
| 1. prerequisites | needs `git`. Installs [uv](https://docs.astral.sh/uv/) if it is missing (Homebrew, or the official installer into `~/.local/bin`, no sudo), after asking. No system Python is needed: uv fetches Python 3.12. |
| 2. `emh` | `uv tool install --editable` from your clone, with the `search` extra (chromadb). If that extra will not install, `emh` is installed without it and search uses the pure-Python file store. Puts uv's tool directory on your PATH (`uv tool update-shell`, after asking). |
| 3. home and store | `emh setup`: creates the instance home (refused inside a git repo, warned when it looks cloud-synced), writes the example config only if `harness.yaml` is missing, creates or migrates the store. |
| 4. search | reads `search.url` and `search.model` from your config. A remote server is only checked. Locally: reuses a running Ollama or an installed binary, otherwise installs it (Homebrew on macOS; the official script on Linux, which uses sudo) after asking, starts it, waits up to 30 seconds, pulls the model over Ollama's HTTP API, and runs one test embedding. Skip with `--no-search`. |
| 5. plugin | adds this clone as a Claude Code plugin marketplace and installs `em-harness@em-harness` for your user. Without the `claude` command it prints the two `/plugin` commands to run inside Claude Code. Restart open sessions afterwards. Skip with `--no-plugin`. |
| 6. dev (`--dev`) | enables the git hooks (leak check), creates `.venv` in the clone with the `dev` and `search` extras, and offers to run the tests. |
| 7. check | `emh setup --check --only core` must pass. `emh doctor` runs once your config is no longer the example. |

Search adds a few hundred MB of packages and a ~270 MB model; without `--yes` the installer asks before setting it up.

The installer never asks for a credential and never writes one. Credentials in config are references (`env:`, `cmd:`, `keychain:` and the like) that you add yourself.

## Options

| flag | meaning |
| --- | --- |
| `--yes` | answer yes to every prompt (never to the purge prompt) |
| `--no-search` | skip the search extra, Ollama and the model |
| `--no-plugin` | skip the Claude Code plugin |
| `--dev` | also set up the clone for development |
| `--home PATH` | use this instance home; `emh` remembers it in `~/.config/em-harness/home` (under `$XDG_CONFIG_HOME` when set), so later commands find it without `--home` |
| `--python VER` | Python for the tool environment (default 3.12) |
| `--update` | reinstall the tool, migrate the store and update the plugin; leaves the search server alone |
| `--uninstall` | remove the plugin, the marketplace, the `emh` tool and the home pointer |
| `--purge-home` | with `--uninstall`: also delete the instance home, after you type its full path |

The instance home resolves in this order: `--home`, then `$EMH_HOME`, then the remembered pointer, then `~/.local/share/em-harness` (under `$XDG_DATA_HOME` when set).

## After installing

1. Edit `<home>/config/harness.yaml` (`emh paths` prints where it is).
2. `emh config validate` until it is clean.
3. `emh collect`.
4. In Claude Code, say "doctor".

## Checking an install

```sh
emh setup --check                  # emh on PATH, duckdb, home, store, chromadb, Ollama and the model, the plugin
emh setup --check --only search    # search problems fail here; elsewhere they are warnings
emh setup --pull-model             # pull the configured embedding model (no-op when present)
emh doctor                         # the same install rows first, then config, credentials, store, freshness
emh doctor --for search            # makes the Ollama and model rows failures
```

## Updating

```sh
emh self-update
```

It refuses when the clone has uncommitted changes or is not on its default branch, runs `git pull --ff-only`, then `scripts/bootstrap.sh --update --yes` (with `--no-search` when chromadb is not installed).

## Uninstalling

```sh
~/src/em-harness/scripts/bootstrap.sh --uninstall
```

Your instance home, the clone, Ollama and the model stay. To delete the home too, add `--purge-home`; take a backup first (`emh backup --to <folder>`). To remove the model, `ollama rm nomic-embed-text`.

## Troubleshooting

- **`emh: command not found` in a new terminal.** Open a new terminal after the first install, or add `$(uv tool dir --bin)` to your PATH.
- **The search extra failed.** Usually no chromadb wheel for your platform. Search still works with the file store; `emh setup --check --only search` shows the rest.
- **Ollama did not start.** Start it yourself (the app, `brew services start ollama`, `systemctl start ollama` or `ollama serve`), then `emh setup --pull-model`.
- **Git hooks fail on a missing module.** The hooks use the clone's `.venv`, then the Python behind `emh`, then `python3`; `bootstrap.sh --dev` creates the `.venv`.
