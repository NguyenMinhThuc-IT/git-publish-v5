"""Nested repository regressions; Git writes only to temporary projects."""

from pathlib import Path

import pytest

from src.gitpublish import cli, git


def metadata(repo):
    return {
        path.relative_to(repo / ".git"): path.read_bytes()
        for path in (repo / ".git").rglob("*") if path.is_file()
    }


@pytest.fixture
def nested(tmp_path):
    parent = tmp_path / "repository cha"
    parent.mkdir()
    git.initialize_git(parent)
    git.run_git(parent, "config", "user.name", "Offline Test")
    git.run_git(parent, "config", "user.email", "test@example.invalid")
    git.run_git(parent, "branch", "-M", "parent-branch")
    git.add_remote(parent, "https://github.com/example/parent.git")
    # A tracked sibling that would match a nonliteral [1] pathspec.
    sibling = parent / "lớp học" / "dự án 1"
    sibling.mkdir(parents=True)
    (sibling / "outside.py").write_text("# synthetic\n", encoding="utf-8")
    (parent / ".env").write_text("SYNTHETIC=1\n", encoding="utf-8")
    git.stage_files(parent)
    git.commit(parent, "Synthetic parent history")
    project = sibling.with_name("dự án [1]")
    project.mkdir()
    (project / "main.py").write_text("# synthetic project\n", encoding="utf-8")
    return parent, project


def test_new_project_initializes_without_confirmation(tmp_path):
    def unexpected(question):
        pytest.fail("A new project must not ask about a parent repository")

    assert not git.is_git_repository(tmp_path)
    git.initialize_git(tmp_path, confirm_nested=unexpected)
    assert Path(git.run_git(tmp_path, "rev-parse", "--show-toplevel")).resolve() == tmp_path.resolve()
    assert git.get_current_branch(tmp_path) == "main"


def test_existing_root_preserves_branch_origin_index_and_history(nested):
    parent, _ = nested
    before = metadata(parent)

    def unexpected(question):
        pytest.fail("An existing root must not ask about a parent repository")

    git.initialize_git(parent, confirm_nested=unexpected)
    assert git.get_current_branch(parent) == "parent-branch"
    assert git.get_remote_url(parent) == "https://github.com/example/parent.git"
    assert metadata(parent) == before


def test_untracked_nested_project_initializes_only_child(nested, capsys):
    parent, project = nested
    before = metadata(parent)
    questions = []

    def confirm(question):
        questions.append(question)
        return True

    git.initialize_git(project, confirm_nested=confirm)
    assert len(questions) == 1
    output = capsys.readouterr().out
    assert str(parent) in output and str(project) in output
    assert Path(git.run_git(project, "rev-parse", "--show-toplevel")).resolve() == project.resolve()
    assert git.get_current_branch(project) == "main"
    assert git.get_remote_url(project) is None
    assert not git.has_commits(project)
    assert metadata(parent) == before


@pytest.mark.parametrize("answer", ["", "n", "no"])
def test_nested_cli_defaults_to_no_before_auth_or_writes(nested, monkeypatch, answer):
    parent, project = nested
    before = metadata(parent)
    prompts = []

    def respond(prompt):
        prompts.append(prompt)
        return answer

    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "check_requirements", lambda: None)
    monkeypatch.setattr("builtins.input", respond)
    monkeypatch.setattr(cli, "check_github_login", lambda: pytest.fail("Must stop before auth"))
    monkeypatch.setattr(cli, "push", lambda *a: pytest.fail("Must not push"))
    with pytest.raises(git.GitCommandError, match="Đã hủy"):
        cli.main()
    assert len(prompts) == 1 and "[y/N]" in prompts[0]
    assert not (project / ".git").exists()
    assert metadata(parent) == before


def test_nested_without_confirmation_callback_is_blocked(nested):
    parent, project = nested
    before = metadata(parent)
    with pytest.raises(git.GitCommandError, match="Đã hủy"):
        git.initialize_git(project)
    assert not (project / ".git").exists()
    assert metadata(parent) == before


@pytest.mark.parametrize("state", ["staged", "committed", "deleted"])
def test_parent_tracked_child_is_blocked_without_modifying_parent(nested, state):
    parent, project = nested
    relative = (project / "main.py").relative_to(parent).as_posix()
    git.run_git(parent, "--literal-pathspecs", "add", "--", relative)
    if state != "staged":
        git.commit(parent, "Track synthetic child file")
    if state == "deleted":
        (project / "main.py").unlink()
    before = metadata(parent)
    with pytest.raises(git.GitCommandError, match="Repository cha đang theo dõi"):
        git.initialize_git(project, confirm_nested=lambda question: True)
    assert not (project / ".git").exists()
    assert metadata(parent) == before


def test_parent_tracking_check_error_stops_initialization(nested, monkeypatch):
    parent, project = nested
    before = metadata(parent)
    original = git.run_git

    def fail_tracking(directory, *args, **kwargs):
        if "ls-files" in args:
            raise git.GitCommandError("Cannot read parent index")
        return original(directory, *args, **kwargs)

    monkeypatch.setattr(git, "run_git", fail_tracking)
    with pytest.raises(git.GitCommandError, match="Cannot read parent index"):
        git.initialize_git(project, confirm_nested=lambda question: True)
    assert not (project / ".git").exists()
    assert metadata(parent) == before


def test_parent_index_is_rechecked_after_confirmation(nested):
    parent, project = nested
    after_confirmation = {}

    def confirm(question):
        relative = (project / "main.py").relative_to(parent).as_posix()
        git.run_git(parent, "--literal-pathspecs", "add", "--", relative)
        after_confirmation.update(metadata(parent))
        return True

    with pytest.raises(git.GitCommandError, match="Repository cha đang theo dõi"):
        git.initialize_git(project, confirm_nested=confirm)
    assert not (project / ".git").exists()
    assert metadata(parent) == after_confirmation


def test_failed_root_verification_stops_before_branch_changes(nested, monkeypatch):
    parent, project = nested
    before = metadata(parent)
    original = git.run_git

    def failed_init(directory, *args, **kwargs):
        if args == ("init",):
            return ""  # Simulate Git still resolving to the parent after init.
        if args[:2] == ("branch", "-M"):
            pytest.fail("Must verify the root before changing a branch")
        return original(directory, *args, **kwargs)

    monkeypatch.setattr(git, "run_git", failed_init)
    with pytest.raises(git.GitCommandError, match="Không xác minh được repository riêng"):
        git.initialize_git(project, confirm_nested=lambda question: True)
    assert metadata(parent) == before


@pytest.mark.parametrize("state", ["new", "existing", "nested"])
def test_cli_continues_using_only_project_repository(tmp_path, nested, monkeypatch, state):
    parent, nested_project = nested
    if state == "nested":
        project = nested_project
    else:
        project = tmp_path / state
        project.mkdir()
        (project / "main.py").write_text("# synthetic project\n", encoding="utf-8")
        if state == "existing":
            git.initialize_git(project)
    before = metadata(parent)
    (project / ".env").write_text("SYNTHETIC=1\n", encoding="utf-8")
    reached = []

    def login():
        assert Path(git.run_git(project, "rev-parse", "--show-toplevel")).resolve() == project.resolve()
        reached.append("auth")

    def options(directory):
        assert directory == project.resolve()
        assert git.get_remote_url(directory) is None
        reached.append("options")
        return "demo", False, False, False

    def select(detected, directory):
        assert directory == project.resolve()
        assert detected == [project / ".env"]
        reached.append("protection")
        return detected

    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "check_requirements", lambda: None)
    monkeypatch.setattr(cli, "check_github_login", login)
    monkeypatch.setattr(cli, "get_user_options", options)
    monkeypatch.setattr(cli, "choose_sensitive_files", select)
    # Accept nested init, then stop at the existing commit confirmation.
    monkeypatch.setattr(cli, "ask_yes_no", lambda question, default=False: "repository Git riêng" in question)
    monkeypatch.setattr(cli, "commit", lambda *a: pytest.fail("Must not commit"))
    monkeypatch.setattr(cli, "create_github_repo", lambda *a: pytest.fail("Must not create remote"))
    monkeypatch.setattr(cli, "push", lambda *a: pytest.fail("Must not push"))
    assert cli.main() == 0
    assert reached == ["auth", "options", "protection"]
    assert set(git.run_git(project, "ls-files", "-z").split(chr(0))) == {"main.py", ".gitignore", ""}
    assert (project / ".env").read_text(encoding="utf-8") == "SYNTHETIC=1\n"
    assert metadata(parent) == before
