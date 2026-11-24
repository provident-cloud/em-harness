"""Install checks and fixes behind `emh setup`, `emh self-update` and the install rows
of `emh doctor`.

`scripts/bootstrap.sh` does what needs a shell (uv, Ollama, the Claude Code plugin);
this module does the rest without privileges: the instance home, the store, the
search model pull, and a check of every piece. PATH lookups and subprocesses go
through `Env`, and the embedding server is plain HTTP, so tests run with fakes.

Never prompts for or writes a credential value.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from . import config as configmod
from .config.loader import HARNESS_FILE
from .config.schema import Search
from . import home as homemod
from .doctor import Check

PLUGIN_ID = "em-harness@em-harness"
MARKETPLACE = "em-harness"
PULL_TIMEOUT = 1800.0
ONLY = ("core", "search", "plugin")


@dataclass
class Env:
    which: Callable[[str], str | None] = shutil.which
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run
    prefix: Path = field(default_factory=lambda: Path(sys.prefix))


def search_config(home: homemod.Home) -> Search:
    """The configured search section, or the defaults when the config does not load yet."""
    try:
        return configmod.load(home.config).harness.search
    except Exception:
        return Search()


# ------------------------------------------------------------------------ checks


def check_emh_path(env: Env) -> Check:
    found = env.which("emh")
    mine = Path(env.prefix).resolve() / "bin"
    if not found:
        return Check("emh on PATH", "fail", f"not found; add {mine} to PATH or run `uv tool update-shell`")
    target = Path(found).resolve()
    if target.parent == mine:
        return Check("emh on PATH", "ok", found)
    return Check("emh on PATH", "warn", f"{found} is a different install than this one ({mine})")


def check_duckdb() -> Check:
    try:
        import duckdb
    except Exception as e:  # a broken wheel raises more than ImportError
        return Check("duckdb", "fail", f"cannot import: {e}")
    return Check("duckdb", "ok", duckdb.__version__)


def check_home(home: homemod.Home) -> list[Check]:
    from .storage import db

    out: list[Check] = []
    repo = homemod.enclosing_git_repo(home.root)
    if repo is not None:
        return [Check("instance home", "fail", f"{home.root} is inside the git work tree {repo}; choose another --home")]
    if not home.root.exists():
        return [Check("instance home", "fail", f"missing at {home.root}; run `emh setup`")]
    hit = homemod.synced_folder(home.root)
    if hit:
        out.append(Check("instance home", "warn", f"{home.root} looks cloud-synced ({hit}); team data would leave this machine"))
    else:
        out.append(Check("instance home", "ok", str(home.root)))
    if not home.db_path.exists():
        out.append(Check("store", "fail", f"missing; run `emh setup` ({home.db_path})"))
        return out
    try:
        conn = db.connect(home.db_path, read_only=True)
    except Exception as e:
        out.append(Check("store", "fail", f"cannot open: {e}"))
        return out
    try:
        version = db.schema_version(conn)
    finally:
        conn.close()
    if version is None or version < db.SCHEMA_VERSION:
        out.append(Check("store", "fail", f"schema {version} is behind {db.SCHEMA_VERSION}; run `emh db migrate`"))
    else:
        out.append(Check("store", "ok", f"schema {version}"))
    return out


def check_chroma(store: str) -> Check:
    if store == "file":
        return Check("chromadb", "skip", "search.store is file")
    if importlib.util.find_spec("chromadb") is not None:
        try:
            from importlib.metadata import version
            return Check("chromadb", "ok", version("chromadb"))
        except Exception:
            return Check("chromadb", "ok", "importable")
    if store == "chroma":
        return Check("chromadb", "fail", "search.store is chroma but the search extra is not installed; re-run bootstrap.sh")
    return Check("chromadb", "warn", "not installed; search uses the file store")


def check_search(cfg: Any) -> list[Check]:
    from .search.backends import BackendError, OllamaEmbedder

    emb = OllamaEmbedder(cfg.url, cfg.model, timeout=60)
    ok, detail = emb.health()
    if not ok and detail.startswith("unreachable"):
        return [Check("ollama server", "fail", f"{detail}; start Ollama or re-run bootstrap.sh"),
                Check("embedding model", "skip", "server unreachable")]
    if not ok:
        return [Check("ollama server", "ok", cfg.url),
                Check("embedding model", "fail", f"{detail}; run `emh setup --pull-model`")]
    checks = [Check("ollama server", "ok", cfg.url)]
    try:
        [vec] = emb.embed(["em-harness setup check"])
        checks.append(Check("embedding model", "ok", f"{cfg.model}, {len(vec)} dims"))
    except (BackendError, ValueError) as e:
        checks.append(Check("embedding model", "fail", f"test embed failed: {e}"))
    return checks


def plugin_installed(env: Env) -> tuple[bool | None, str]:
    """(True/False, detail), or (None, why) when it cannot be told."""
    claude = env.which("claude")
    if not claude:
        return None, "Claude Code CLI not found"
    try:
        r = env.run([claude, "plugin", "list", "--json"], capture_output=True, text=True, timeout=60)
        plugins = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return None, f"`claude plugin list` failed: {e}"
    if not isinstance(plugins, list):
        return None, "`claude plugin list --json` gave no list"
    for p in plugins:
        if isinstance(p, dict) and p.get("id") == PLUGIN_ID:
            return True, "enabled" if p.get("enabled", True) else "installed but disabled"
    return False, "not installed"


def check_plugin(env: Env) -> Check:
    found, detail = plugin_installed(env)
    hint = f"in Claude Code: /plugin install {PLUGIN_ID}"
    if found is None:
        return Check("claude plugin", "skip", f"{detail}; {hint}")
    if found and detail == "enabled":
        return Check("claude plugin", "ok", PLUGIN_ID)
    return Check("claude plugin", "warn", f"{detail}; run bootstrap.sh or {hint}" if not found
                 else f"{detail}; /plugin enable {PLUGIN_ID}")


def install_checks(home: homemod.Home, *, only: str | None = None, strict_search: bool = False,
                   env: Env | None = None) -> list[Check]:
    """Every install check, or one group. Search checks fail only under strict_search;
    otherwise they are warnings, because search is optional."""
    env = env or Env()
    checks: list[Check] = []
    if only in (None, "core"):
        checks += [check_emh_path(env), check_duckdb(), *check_home(home)]
    if only in (None, "search"):
        cfg = search_config(home)
        search = [check_chroma(cfg.store), *check_search(cfg)]
        checks += search if strict_search else soften(search)
    if only in (None, "plugin"):
        checks.append(check_plugin(env))
    return checks


def doctor_rows(home: homemod.Home, skill: str | None, env: Env | None = None) -> list[Check]:
    """Install rows for `emh doctor`: warnings only, except the search rows under --for search.
    The plugin and search rows run only for a full doctor or --for search, so a skill's
    preflight stays fast."""
    env = env or Env()
    rows = soften([check_emh_path(env), check_duckdb()])
    repo = homemod.enclosing_git_repo(home.root)
    hit = homemod.synced_folder(home.root)
    if repo is not None:
        rows.append(Check("instance home", "warn", f"inside the git work tree {repo}"))
    elif hit:
        rows.append(Check("instance home", "warn", f"looks cloud-synced ({hit}); team data would leave this machine"))
    if skill in (None, "search"):
        cfg = search_config(home)
        search = [check_chroma(cfg.store), *check_search(cfg)]
        rows += search if skill == "search" else soften(search)
    if skill is None:
        rows.append(check_plugin(env))
    return rows


def soften(checks: list[Check]) -> list[Check]:
    return [Check(c.name, "warn", c.detail) if c.status == "fail" else c for c in checks]


# ------------------------------------------------------------------------- fixes


@dataclass
class Step:
    status: str      # ok | skip | warn | fail
    message: str


def ensure(home: homemod.Home, *, explicit: bool) -> list[Step]:
    """Create what is missing: the home, example config (only when harness.yaml is
    missing), the store. Records a non-default --home in the pointer file. Idempotent."""
    from .storage import db

    steps: list[Step] = []
    try:
        created = homemod.init(home)
    except homemod.HomeInsideRepo as e:
        return [Step("fail", str(e))]
    steps.append(Step("ok", f"instance home {home.root}" + (" (created)" if created else "")))
    hit = homemod.synced_folder(home.root)
    if hit:
        steps.append(Step("warn", f"{home.root} looks cloud-synced ({hit}); team data and 1:1 notes would leave this machine"))

    if (home.config / HARNESS_FILE).exists():
        steps.append(Step("skip", f"config exists ({home.config}); left as is"))
    else:
        src = resources.files("em_harness") / "examples" / "config"
        for name in configmod.FILES:
            dest = home.config / name
            if not dest.exists():
                dest.write_text((src / name).read_text())
        steps.append(Step("ok", f"example config written to {home.config}"))

    if explicit:
        if home.root == homemod.default_home().resolve():
            if homemod.clear_pointer():
                steps.append(Step("ok", "default home; removed the old home pointer"))
        else:
            p = homemod.write_pointer(home.root)
            steps.append(Step("ok", f"home remembered in {p}"))

    try:
        conn = db.connect(home.db_path)
        try:
            version = db.migrate(conn)
        finally:
            conn.close()
    except Exception as e:
        steps.append(Step("fail", f"store at {home.db_path}: {e}"))
        return steps
    steps.append(Step("ok", f"store {home.db_path} (schema {version})"))
    return steps


def pull_model(cfg: Any) -> Step:
    """Pull the embedding model over Ollama's HTTP API. A no-op when it is present."""
    from .search.backends import OllamaEmbedder

    emb = OllamaEmbedder(cfg.url, cfg.model)
    ok, detail = emb.health()
    if ok:
        return Step("skip", detail)
    if detail.startswith("unreachable"):
        return Step("fail", detail)
    req = urllib.request.Request(f"{cfg.url.rstrip('/')}/api/pull",
                                 data=json.dumps({"model": cfg.model, "stream": False}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=PULL_TIMEOUT) as resp:
            out = json.loads(resp.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return Step("fail", f"pull of '{cfg.model}' from {cfg.url} failed: {e}")
    if isinstance(out, dict) and out.get("error"):
        return Step("fail", f"pull of '{cfg.model}' failed: {out['error']}")
    ok, detail = emb.health()
    return Step("ok" if ok else "fail", f"pulled '{cfg.model}'" if ok else detail)


def is_local_url(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1")


# ------------------------------------------------------------------- self-update


def repo_root() -> Path | None:
    """The clone this package runs from (an editable install), if it is one."""
    root = Path(__file__).resolve().parents[2]
    if (root / "scripts" / "bootstrap.sh").is_file() and (root / ".git").exists():
        return root
    return None


def self_update(env: Env | None = None, root: Path | None = None,
                out: Callable[[str], None] = print) -> int:
    env = env or Env()
    root = root or repo_root()
    if root is None:
        out("ERROR: emh is not an editable install from a git clone; re-run scripts/bootstrap.sh from your clone")
        return 1

    def git(*args: str) -> subprocess.CompletedProcess:
        return env.run(["git", "-C", str(root), *args], capture_output=True, text=True)

    status = git("status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:
        out(f"ERROR: git status failed in {root}: {status.stderr.strip()}")
        return 1
    if status.stdout.strip():
        out(f"ERROR: {root} has uncommitted changes; commit or stash them, then run `emh self-update` again")
        return 1
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    head = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    default = head.stdout.strip().split("/", 1)[-1] if head.returncode == 0 and head.stdout.strip() else "main"
    if branch != default:
        out(f"ERROR: {root} is on branch '{branch}', not '{default}'; switch back to update")
        return 1
    pull = git("pull", "--ff-only")
    if pull.returncode != 0:
        out(f"ERROR: git pull --ff-only failed: {(pull.stderr or pull.stdout).strip()}")
        return 1
    out(pull.stdout.strip() or "pulled")
    cmd = ["bash", str(root / "scripts" / "bootstrap.sh"), "--update", "--yes"]
    if importlib.util.find_spec("chromadb") is None:
        cmd.append("--no-search")
    return env.run(cmd).returncode
