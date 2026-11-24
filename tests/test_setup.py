"""`emh setup`, `emh self-update`, doctor's install rows, and scripts/bootstrap.sh.

The embedding server is faked at urllib.request.urlopen; subprocesses are faked
through setup.Env. The bootstrap tests run the real script with stub executables
(uv, emh, claude, curl, ollama, brew, open, git) first on PATH, so no test installs
anything, reaches the network or touches the real home.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from em_harness import cli, doctor, home as homemod, setup as setupmod
from em_harness.config.schema import Search

REPO = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO / "scripts" / "bootstrap.sh"


# ---------------------------------------------------------------------- fakes


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOllama:
    """Answers /api/tags, /api/pull and /api/embed like a local Ollama would."""

    def __init__(self, models=(), up=True):
        self.models = set(models)
        self.up = up
        self.pulls: list[dict] = []

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        if not self.up:
            raise urllib.error.URLError("connection refused")
        path = urllib.parse.urlsplit(url).path
        if path == "/api/tags":
            body = {"models": [{"name": f"{m}:latest"} for m in sorted(self.models)]}
        elif path == "/api/pull":
            payload = json.loads(req.data)
            self.pulls.append(payload)
            self.models.add(payload["model"])
            body = {"status": "success"}
        elif path == "/api/embed":
            payload = json.loads(req.data)
            if payload["model"] not in self.models:
                raise urllib.error.HTTPError(url, 404, "model not found", {}, None)
            body = {"embeddings": [[0.1, 0.2, 0.3] for _ in payload["input"]]}
        else:
            raise AssertionError(f"unexpected request {url}")
        return _Resp(json.dumps(body).encode())


@pytest.fixture
def ollama(monkeypatch):
    fake = FakeOllama(models={"nomic-embed-text"})
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return fake


class FakeRun:
    """Records argv; answers from a list of (prefix, returncode, stdout, stderr)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        for prefix, rc, out, err in self.answers:
            if list(argv[:len(prefix)]) == list(prefix):
                return subprocess.CompletedProcess(argv, rc, out, err)
        return subprocess.CompletedProcess(argv, 0, "", "")


def env(which=None, run=None, prefix="/opt/emh"):
    table = which or {}
    return setupmod.Env(which=lambda name: table.get(name), run=run or FakeRun(), prefix=Path(prefix))


def _by_name(checks):
    return {c.name: c for c in checks}


# --------------------------------------------------------------------- ensure


def test_ensure_creates_home_config_store_and_pointer(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    h = homemod.resolve(tmp_path / "inst")
    steps = setupmod.ensure(h, explicit=True)
    assert [s.status for s in steps] == ["ok", "ok", "ok", "ok"]
    assert (h.config / "harness.yaml").exists() and (h.config / "groups.yaml").exists()
    assert h.db_path.exists()
    assert homemod.read_pointer() == h.root
    # Re-run: nothing rewritten, config kept, same pointer.
    (h.config / "harness.yaml").write_text("# mine\n")
    again = setupmod.ensure(h, explicit=False)
    assert [s.status for s in again] == ["ok", "skip", "ok"]
    assert (h.config / "harness.yaml").read_text() == "# mine\n"


def test_ensure_writes_no_examples_when_harness_exists(tmp_path):
    h = homemod.resolve(tmp_path / "inst")
    h.config.mkdir(parents=True)
    (h.config / "harness.yaml").write_text("# mine\n")
    setupmod.ensure(h, explicit=False)
    assert not (h.config / "groups.yaml").exists()


def test_ensure_default_home_clears_pointer(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    homemod.write_pointer(tmp_path / "old")
    h = homemod.resolve(homemod.default_home())
    steps = setupmod.ensure(h, explicit=True)
    assert homemod.read_pointer() is None
    assert any("removed the old home pointer" in s.message for s in steps)


def test_ensure_refuses_home_inside_git(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    [step] = setupmod.ensure(homemod.resolve(tmp_path / "repo" / "h"), explicit=True)
    assert step.status == "fail" and "inside the git work tree" in step.message
    assert homemod.read_pointer() is None


def test_ensure_warns_for_cloud_synced_home(tmp_path):
    h = homemod.resolve(tmp_path / "Dropbox" / "h")
    steps = setupmod.ensure(h, explicit=False)
    assert any(s.status == "warn" and "cloud-synced" in s.message for s in steps)


# --------------------------------------------------------------------- checks


def test_emh_path_check(tmp_path):
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    exe = tmp_path / "venv" / "bin" / "emh"
    exe.write_text("")
    link = tmp_path / "emh"
    link.symlink_to(exe)
    assert setupmod.check_emh_path(env({"emh": str(link)}, prefix=tmp_path / "venv")).status == "ok"
    assert setupmod.check_emh_path(env({"emh": str(link)}, prefix=tmp_path / "other")).status == "warn"
    missing = setupmod.check_emh_path(env({}, prefix=tmp_path / "venv"))
    assert missing.status == "fail" and "uv tool update-shell" in missing.detail


def test_home_check(tmp_path):
    h = homemod.resolve(tmp_path / "inst")
    assert _by_name(setupmod.check_home(h))["instance home"].status == "fail"
    setupmod.ensure(h, explicit=False)
    checks = _by_name(setupmod.check_home(h))
    assert checks["instance home"].status == "ok" and checks["store"].detail.startswith("schema")
    h.db_path.unlink()
    assert _by_name(setupmod.check_home(h))["store"].status == "fail"


def test_search_checks(ollama):
    cfg = Search()
    checks = _by_name(setupmod.check_search(cfg))
    assert checks["ollama server"].status == "ok"
    assert checks["embedding model"].status == "ok" and "3 dims" in checks["embedding model"].detail

    ollama.models.clear()
    checks = _by_name(setupmod.check_search(cfg))
    assert checks["embedding model"].status == "fail" and "--pull-model" in checks["embedding model"].detail

    ollama.up = False
    checks = _by_name(setupmod.check_search(cfg))
    assert checks["ollama server"].status == "fail" and checks["embedding model"].status == "skip"


def test_pull_model(ollama):
    cfg = Search()
    assert setupmod.pull_model(cfg).status == "skip" and ollama.pulls == []
    ollama.models.clear()
    step = setupmod.pull_model(cfg)
    assert step.status == "ok" and ollama.pulls == [{"model": "nomic-embed-text", "stream": False}]
    ollama.up = False
    assert setupmod.pull_model(cfg).status == "fail"


def test_search_fails_only_when_strict(tmp_path, ollama):
    h = homemod.resolve(tmp_path / "inst")
    setupmod.ensure(h, explicit=False)
    ollama.up = False
    loose = _by_name(setupmod.install_checks(h, only="search", env=env()))
    strict = _by_name(setupmod.install_checks(h, only="search", strict_search=True, env=env()))
    assert loose["ollama server"].status == "warn"
    assert strict["ollama server"].status == "fail"
    assert set(loose) == {"chromadb", "ollama server", "embedding model"}


def test_chroma_check():
    assert setupmod.check_chroma("file").status == "skip"
    auto = setupmod.check_chroma("auto")
    assert auto.status in ("ok", "warn")
    if auto.status == "warn":
        assert setupmod.check_chroma("chroma").status == "fail"


@pytest.mark.parametrize("stdout,rc,status,detail", [
    (json.dumps([{"id": "em-harness@em-harness", "enabled": True}]), 0, "ok", "em-harness@em-harness"),
    (json.dumps([{"id": "em-harness@em-harness", "enabled": False}]), 0, "warn", "disabled"),
    (json.dumps([{"id": "other@market", "enabled": True}]), 0, "warn", "not installed"),
    ("not json", 0, "skip", "failed"),
    ("", 1, "skip", "no list"),
])
def test_plugin_check(stdout, rc, status, detail):
    run = FakeRun((["/bin/claude", "plugin", "list", "--json"], rc, stdout, ""))
    check = setupmod.check_plugin(env({"claude": "/bin/claude"}, run))
    assert check.status == status and detail in check.detail
    assert run.calls == [["/bin/claude", "plugin", "list", "--json"]]


def test_plugin_check_without_claude():
    check = setupmod.check_plugin(env({}))
    assert check.status == "skip" and "/plugin install em-harness@em-harness" in check.detail


def test_doctor_rows_scope(tmp_path, ollama):
    h = homemod.resolve(tmp_path / "inst")
    setupmod.ensure(h, explicit=False)
    e = env({}, FakeRun())
    radar = [c.name for c in setupmod.doctor_rows(h, "radar", e)]
    assert radar == ["emh on PATH", "duckdb"]
    assert _by_name(setupmod.doctor_rows(h, "radar", e))["emh on PATH"].status == "warn"  # softened
    full = [c.name for c in setupmod.doctor_rows(h, None, e)]
    assert "ollama server" in full and full[-1] == "claude plugin"
    ollama.up = False
    assert _by_name(setupmod.doctor_rows(h, None, e))["ollama server"].status == "warn"
    assert _by_name(setupmod.doctor_rows(h, "search", e))["ollama server"].status == "fail"


# ------------------------------------------------------------------------ CLI


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0 and capsys.readouterr().out.startswith("emh ")


def test_cli_setup_and_check(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setupmod, "check_emh_path", lambda e: doctor.Check("emh on PATH", "ok", "x"))
    inst = tmp_path / "inst"
    assert cli.main(["setup", "--home", str(inst)]) == 0
    assert homemod.read_pointer() == inst.resolve()
    out = capsys.readouterr().out
    assert "[ok]   instance home" in out and "home remembered" in out
    # The pointer makes a bare `emh` use the chosen home.
    assert cli.main(["setup", "--check", "--only", "core", "--json"]) == 0
    rows = {r["name"]: r["status"] for r in json.loads(capsys.readouterr().out)}
    assert rows == {"emh on PATH": "ok", "duckdb": "ok", "instance home": "ok", "store": "ok"}


def test_cli_setup_check_fails_without_home(tmp_path, monkeypatch):
    monkeypatch.setattr(setupmod, "check_emh_path", lambda e: doctor.Check("emh on PATH", "ok", "x"))
    assert cli.main(["--home", str(tmp_path / "none"), "setup", "--check", "--only", "core"]) == 1


# ---------------------------------------------------------------- self-update


class _GitRun(FakeRun):
    def __init__(self, status, branch, origin, pull_rc):
        super().__init__()
        self.status, self.branch, self.origin, self.pull_rc = status, branch, origin, pull_rc

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        sub = argv[3] if argv[0] == "git" else None
        if sub == "status":
            return subprocess.CompletedProcess(argv, 0, self.status, "")
        if sub == "rev-parse":
            return subprocess.CompletedProcess(argv, 0, self.branch + "\n", "")
        if sub == "symbolic-ref":
            return subprocess.CompletedProcess(argv, 0 if self.origin else 1, self.origin + "\n", "")
        if sub == "pull":
            return subprocess.CompletedProcess(argv, self.pull_rc, "Already up to date.\n", "conflict")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _clone(tmp_path):
    root = tmp_path / "clone"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "bootstrap.sh").write_text("")
    (root / ".git").mkdir()
    return root


def test_self_update_happy_path(tmp_path):
    root = _clone(tmp_path)
    run = _GitRun("", "main", "origin/main", 0)
    msgs = []
    assert setupmod.self_update(env(run=run), root=root, out=msgs.append) == 0
    subs = [c[3] if c[0] == "git" else c[0] for c in run.calls]
    assert subs == ["status", "rev-parse", "symbolic-ref", "pull", "bash"]
    assert run.calls[-1][:4] == ["bash", str(root / "scripts" / "bootstrap.sh"), "--update", "--yes"]


@pytest.mark.parametrize("kw,needle", [
    ({"status": " M src/x.py\n"}, "uncommitted changes"),
    ({"branch": "feature"}, "not 'main'"),
    ({"pull_rc": 1}, "pull --ff-only failed"),
])
def test_self_update_refuses(tmp_path, kw, needle):
    args = {"status": "", "branch": "main", "origin": "origin/main", "pull_rc": 0} | kw
    run = _GitRun(**args)
    msgs = []
    assert setupmod.self_update(env(run=run), root=_clone(tmp_path), out=msgs.append) == 1
    assert needle in msgs[-1]
    assert not any(c[0] == "bash" for c in run.calls)


def test_self_update_default_branch_falls_back_to_main(tmp_path):
    run = _GitRun("", "main", "", 0)
    assert setupmod.self_update(env(run=run), root=_clone(tmp_path), out=lambda m: None) == 0


def test_self_update_outside_a_clone(monkeypatch):
    monkeypatch.setattr(setupmod, "repo_root", lambda: None)
    run = FakeRun()
    msgs = []
    assert setupmod.self_update(env(run=run), out=msgs.append) == 1
    assert "not an editable install" in msgs[0] and run.calls == []


# ---------------------------------------------------------------------- hooks


def test_hook_python_order(tmp_path):
    finder = REPO / "tools" / "hooks" / "find-python"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    base = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path)}

    def pick():
        return subprocess.run(["sh", str(finder), str(tmp_path)], env=base, capture_output=True,
                              text=True, check=True).stdout.strip()

    assert pick() == "python3"
    interp = tmp_path / "toolenv" / "python"
    interp.parent.mkdir()
    interp.write_text("")
    interp.chmod(0o755)
    (bin_ / "emh").write_text(f"#!{interp}\nimport sys\n")
    (bin_ / "emh").chmod(0o755)
    assert pick() == str(interp)
    venv = tmp_path / ".venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.write_text("")
    venv.chmod(0o755)
    assert pick() == str(venv)


# ------------------------------------------------------------------ bootstrap

STUBS = {
    # uv: installs the emh stub into UV_TOOL_BIN_DIR; FAIL_SEARCH makes the [search] extra fail.
    "uv": r'''
echo "uv $*" >> "$STATE/calls"
case "$1 $2" in
  "--version ") echo "uv 0.0.0" ;;
  "tool install")
    case "$*" in *"[search]"*) [ -n "${FAIL_SEARCH:-}" ] && exit 1 ;; esac
    mkdir -p "$UV_TOOL_BIN_DIR"; cp "$STUBDIR/emh.stub" "$UV_TOOL_BIN_DIR/emh"; chmod +x "$UV_TOOL_BIN_DIR/emh" ;;
  "tool dir") echo "$UV_TOOL_BIN_DIR" ;;
  "tool list") [ -x "$UV_TOOL_BIN_DIR/emh" ] && echo "em-harness v0.1.0" && echo "- emh" ;;
  "tool uninstall") rm -f "$UV_TOOL_BIN_DIR/emh" ;;
esac
exit 0''',
    "emh.stub": r'''
echo "emh $*" >> "$STATE/calls"
[ "$1" = "--home" ] && shift 2
case "$*" in
  "--version") echo "emh 0.0.0" ;;
  "paths") echo "home      $STUB_HOME" ;;
  "config get search.url") echo "${STUB_SEARCH_URL:-http://localhost:11434}" ;;
  "setup") mkdir -p "$STUB_HOME/config"; echo "[ok]   instance home $STUB_HOME" ;;
  "setup --pull-model") echo "[ok]   pulled 'nomic-embed-text'" ;;
  setup\ --check*) exit "${STUB_CHECK_RC:-0}" ;;
esac
exit 0''',
    "claude": r'''
echo "claude $*" >> "$STATE/calls"
case "$*" in
  "plugin list --json") cat "$STATE/plugins.json" 2>/dev/null || echo "[]" ;;
  "plugin marketplace list --json") cat "$STATE/markets.json" 2>/dev/null || echo "[]" ;;
  "plugin marketplace add"*) printf '[\n  {\n    "name": "em-harness"\n  }\n]\n' > "$STATE/markets.json" ;;
  "plugin install"*) printf '[\n  {\n    "id": "em-harness@em-harness",\n    "enabled": true\n  }\n]\n' > "$STATE/plugins.json" ;;
  "plugin uninstall"*) rm -f "$STATE/plugins.json" ;;
  "plugin marketplace remove"*) rm -f "$STATE/markets.json" ;;
esac
exit 0''',
    "curl": r'''
echo "curl $*" >> "$STATE/calls"
case "$*" in *"/api/tags"*) [ -f "$STATE/ollama_up" ] && exit 0; exit 7 ;; esac
exit 1''',
    "ollama": r'''
echo "ollama $*" >> "$STATE/calls"
[ "$1" = "serve" ] && touch "$STATE/ollama_up"
exit 0''',
    "open": r'''
echo "open $*" >> "$STATE/calls"; touch "$STATE/ollama_up"; exit 0''',
    "brew": r'''
echo "brew $*" >> "$STATE/calls"
case "$*" in
  "list --formula ollama") exit 1 ;;
  "services start ollama") touch "$STATE/ollama_up" ;;
esac
exit 0''',
    "sleep": "exit 0",
    "uname": 'echo "${STUB_UNAME:-Darwin}"',
}


@pytest.fixture
def boot(tmp_path):
    """Runs scripts/bootstrap.sh against stub executables in a throwaway HOME."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    for name, body in STUBS.items():
        p = stubs / name
        p.write_text("#!/bin/sh\n" + body.lstrip("\n") + "\n")
        p.chmod(0o755)
    bindir = tmp_path / "toolbin"
    base = {
        "HOME": str(tmp_path / "userhome"), "TMPDIR": str(tmp_path), "STATE": str(state),
        "STUBDIR": str(stubs), "UV_TOOL_BIN_DIR": str(bindir), "UV_TOOL_DIR": str(tmp_path / "tools"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"), "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        "STUB_HOME": str(tmp_path / "inst"), "PATH": f"{stubs}:{bindir}:/usr/bin:/bin",
    }
    (tmp_path / "userhome").mkdir()

    def run(*args, without=(), **extra):
        for name in without:
            (stubs / name).unlink(missing_ok=True)
        env_ = base | {k: str(v) for k, v in extra.items()}
        r = subprocess.run(["bash", str(BOOTSTRAP), *args], env=env_, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        calls = (state / "calls").read_text().splitlines() if (state / "calls").exists() else []
        (state / "calls").unlink(missing_ok=True)
        return r.returncode, r.stdout + r.stderr, calls

    run.state, run.home, run.bindir = state, tmp_path / "inst", bindir
    return run


def _bad_lines(out):
    return [l for l in out.splitlines() if l.startswith(("[warn]", "[fail]"))]


def test_bootstrap_core_is_idempotent(boot):
    for _ in range(2):
        rc, out, calls = boot("--yes", "--no-search", "--no-plugin", "--home", boot.home)
        assert rc == 0, out
        assert _bad_lines(out) == [], out
        install = next(c for c in calls if c.startswith("uv tool install"))
        assert install == f"uv tool install --force --editable --python 3.12 {REPO}"
        assert f"emh --home {boot.home} setup" in calls
        assert f"emh --home {boot.home} setup --check --only core" in calls
        assert "Installed." in out and "Next:" in out
        assert not any(c.startswith(("claude", "curl", "ollama", "brew")) for c in calls)


def test_bootstrap_adds_bin_dir_to_path(boot):
    rc, out, calls = boot("--yes", "--no-search", "--no-plugin", PATH=f"{boot.state.parent / 'stubs'}:/usr/bin:/bin")
    assert rc == 0, out
    assert "uv tool update-shell" in calls


def test_bootstrap_falls_back_when_search_extra_fails(boot):
    (boot.state / "ollama_up").touch()
    rc, out, calls = boot("--yes", "--no-plugin", FAIL_SEARCH=1)
    assert rc == 0, out
    installs = [c for c in calls if c.startswith("uv tool install")]
    assert installs[0].endswith(f"{REPO}[search]") and installs[1].endswith(str(REPO))
    assert "search uses the file store" in out
    assert "Installed, with warnings" in out


def test_bootstrap_starts_ollama_and_pulls_the_model(boot):
    rc, out, calls = boot("--yes", "--no-plugin")
    assert rc == 0, out
    assert any(c.startswith(("open -a Ollama", "ollama serve", "brew services start")) for c in calls)
    assert "emh setup --pull-model" in calls and "emh setup --check --only search" in calls
    assert "semantic search works" in out


def test_bootstrap_running_ollama_is_reused(boot):
    (boot.state / "ollama_up").touch()
    rc, out, calls = boot("--yes", "--no-plugin")
    assert rc == 0 and _bad_lines(out) == [], out
    assert not any(c.startswith(("open", "ollama", "brew")) for c in calls)


def test_bootstrap_remote_embedding_server_is_only_checked(boot):
    rc, out, calls = boot("--yes", "--no-plugin", STUB_SEARCH_URL="http://embed.example.com:11434")
    assert rc == 0, out
    assert "emh setup --check --only search" in calls
    assert not any(c.startswith(("curl", "ollama", "open", "brew")) for c in calls)
    assert "emh setup --pull-model" not in calls


def test_bootstrap_search_failure_is_a_warning(boot):
    rc, out, calls = boot("--yes", "--no-plugin", without=("ollama", "open", "brew"))
    assert rc == 0, out
    assert any("Ollama" in l for l in _bad_lines(out))


def test_bootstrap_installs_the_plugin_once(boot):
    rc, out, calls = boot("--yes", "--no-search")
    assert rc == 0 and _bad_lines(out) == [], out
    assert f"claude plugin marketplace add {REPO} --scope user" in calls
    assert "claude plugin install em-harness@em-harness --scope user" in calls
    rc, out, calls = boot("--yes", "--no-search")
    assert rc == 0 and "already installed" in out
    assert not any(c.startswith(("claude plugin install", "claude plugin marketplace add")) for c in calls)


def test_bootstrap_without_claude_prints_the_manual_steps(boot):
    rc, out, _ = boot("--yes", "--no-search", without=("claude",))
    assert rc == 0, out
    assert f"/plugin marketplace add {REPO}" in out and "/plugin install em-harness@em-harness" in out


def test_bootstrap_update(boot):
    boot("--yes", "--no-search")
    rc, out, calls = boot("--update", "--yes", "--no-search")
    assert rc == 0, out
    assert f"uv tool install --force --reinstall --editable --python 3.12 {REPO}" in calls
    assert "claude plugin marketplace update em-harness" in calls
    assert "claude plugin update em-harness@em-harness --scope user" in calls
    assert "Next:" not in out


def test_uninstall_keeps_the_home(boot):
    boot("--yes", "--no-search")
    pointer = Path(boot.state.parent / "xdg-config" / "em-harness" / "home")
    pointer.parent.mkdir(parents=True)
    pointer.write_text(f"{boot.home}\n")
    rc, out, calls = boot("--uninstall", "--yes")
    assert rc == 0, out
    assert "claude plugin uninstall em-harness@em-harness --scope user" in calls
    assert "claude plugin marketplace remove em-harness" in calls
    assert "uv tool uninstall em-harness" in calls
    assert not pointer.exists() and boot.home.is_dir()
    assert "kept your instance home" in out


def test_purge_home_needs_a_typed_path(boot):
    boot("--yes", "--no-search", "--no-plugin")
    rc, out, calls = boot("--uninstall", "--purge-home", "--yes")
    assert rc == 1 and "needs a terminal" in out
    assert not any(c.startswith("uv tool uninstall") for c in calls)
    assert boot.home.is_dir()


@pytest.mark.parametrize("args,extra,rc,needle", [
    (("--bogus",), {}, 2, "unknown option"),
    (("--purge-home",), {}, 2, "only goes with --uninstall"),
    (("--yes",), {"STUB_UNAME": "MINGW64_NT"}, 1, "use WSL"),
])
def test_bootstrap_guards(boot, args, extra, rc, needle):
    code, out, calls = boot(*args, **extra)
    assert code == rc and needle in out
    assert calls == []
