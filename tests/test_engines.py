from accounts import Account
from claude_step import run_step as run_claude_step
from codex_step import run_step as run_codex_step
from engines import CLAUDE, CODEX, GEMINI, STANDINS, Registry
import gemini_step
from gemini_step import run_step as run_gemini_step


def test_each_built_in_cli_is_run_as_itself_with_the_command_it_was_given():
    registry = Registry(claude_bin="claude", codex_bin="codex", gemini_bin="agy")

    assert registry.engine(CLAUDE).run is run_claude_step and registry.engine(CLAUDE).command == "claude"
    assert registry.engine(CODEX).run is run_codex_step and registry.engine(CODEX).command == "codex"
    assert registry.engine(GEMINI).run is run_gemini_step and registry.engine(GEMINI).command == "agy"


def test_only_claude_sessions_can_be_forked_and_only_codex_reads_its_context_after():
    registry = Registry()

    assert [registry.engine(name).can_fork for name in (CLAUDE, CODEX, GEMINI)] == [True, False, False]
    assert [registry.engine(name).reads_context_after for name in (CLAUDE, CODEX, GEMINI)] == [False, True, False]


def test_an_alias_account_is_an_engine_that_runs_the_claude_step_runner_its_own_way():
    account = Account("claude2", ("/bin/claude",), {"CLAUDE_CONFIG_DIR": "/home/.claude-2"})
    engine = Registry(accounts=lambda: [account]).engine("claude2")

    assert engine.run is run_claude_step and engine.can_fork
    assert engine.command == ["/bin/claude"] and engine.extra_env == {"CLAUDE_CONFIG_DIR": "/home/.claude-2"}
    assert engine.label == "Claude 2"


def test_an_engine_no_alias_defines_anymore_falls_back_to_claudes_own_login():
    # The chain is read live, so an engine a run moved on to can vanish from it.
    engine = Registry(claude_bin="claude", accounts=list).engine("claude2")

    assert engine.run is run_claude_step and engine.command == "claude" and engine.extra_env == {}


def test_the_reader_routes_to_the_one_each_cli_was_given():
    account = Account("claude2", ("claude",), {})
    registry = Registry(accounts=lambda: [account], claude_reader=lambda: ["c"],
                        account_reader=lambda a: [a.name], read_codex=lambda: ["x"], read_gemini=lambda: ["g"])

    assert registry.reader(CLAUDE)() == ["c"]
    assert registry.reader(CODEX)() == ["x"] and registry.reader(GEMINI)() == ["g"]
    assert registry.reader("claude2")() == ["claude2"]


def test_a_cli_or_alias_with_no_reader_has_none():
    # The runner builds a registry with commands but no readers; nothing reads through it.
    assert Registry(claude_bin="claude").reader(CODEX) is None
    assert Registry(accounts=list, account_reader=lambda a: []).reader("claude2") is None


def test_the_chain_pieces_are_the_logins_live_and_the_standins_in_order():
    accounts = [Account("claude2", ("claude",), {})]
    registry = Registry(accounts=lambda: accounts)

    assert registry.logins() == [CLAUDE, "claude2"]
    assert registry.standins() == list(STANDINS) == [CODEX, GEMINI]
    # An alias added later is in the chain without rebuilding the registry.
    accounts.append(Account("claude3", ("claude",), {}))
    assert registry.logins() == [CLAUDE, "claude2", "claude3"]


def test_no_engine_named_opens_on_claude():
    assert Registry().engine(None).name == CLAUDE


def test_a_gemini_step_runs_agy_as_an_ssh_session(tmp_path, monkeypatch):
    """So agy never opens Google's sign-in page (2026-10-21)."""
    seen = {}

    class Finished:
        stdout = iter([])

        def wait(self):
            return 0

        def poll(self):
            return 0

    def popen(command, **kwargs):
        seen.update(kwargs)
        return Finished()

    monkeypatch.setattr(gemini_step.subprocess, "Popen", popen)
    run_gemini_step("agy", tmp_path, "hi", None, False, lambda entry: None, lambda proc: None)
    assert "SSH_CONNECTION" not in seen["env"]  # agy reads its Keychain sign-in, as a plain run does
