"""Losing the network ends in one line and an exit code to try again on, not in a traceback."""

import subprocess
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from pkgkiln import aurweb, cli, network

URL = "https://example.org/r.git"


def failing(monkeypatch: pytest.MonkeyPatch, stderr: str) -> None:
    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 128, "", stderr)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    "said",
    [
        "Could not resolve host: example.org",
        "Failed to connect to example.org port 443 after 21 ms: Could not connect to server",
        "The requested URL returned error: 503",
        "Recv failure: Connection reset by peer",
    ],
)
def test_git_without_a_network(monkeypatch: pytest.MonkeyPatch, said: str) -> None:
    failing(monkeypatch, f"fatal: unable to access '{URL}/': {said}\n")
    with pytest.raises(network.Unreachable) as raised:
        network.git(["git", "fetch"], URL)
    assert str(raised.value) == f"Can't reach example.org: {said}"


def test_git_refused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A repository that's gone won't come back by trying again."""
    for said in ("remote: Not Found\nfatal: repository not found\n", "The requested URL returned error: 403"):
        failing(monkeypatch, said)
        with pytest.raises(subprocess.CalledProcessError):
            network.git(["git", "fetch"], URL)
        assert said in capsys.readouterr().err


def test_aur(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(error: Exception) -> type[Exception]:
        def urlopen(*_: Any, **__: Any) -> None:
            raise error

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        with pytest.raises(aurweb.AurError) as raised:
            aurweb.info(["yay"])
        return raised.type

    assert answer(urllib.error.URLError("no name")) is aurweb.AurUnreachable
    for code, kind in ((503, aurweb.AurUnreachable), (429, aurweb.AurUnreachable), (404, aurweb.AurError)):
        assert answer(urllib.error.HTTPError(URL, code, "", Message(), None)) is kind


def test_every_command_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def unreachable(*_: Any, **__: Any) -> int:
        raise network.Unreachable("Can't reach example.org: no network")

    monkeypatch.setattr(cli, "run_sync", unreachable)
    assert cli.run(tmp_path, tmp_path, ["sync"], "pkgkiln") == network.TRY_AGAIN
    assert (
        capsys.readouterr().err == "Can't reach example.org: no network\nTry again once the network is back\n"
    )


def test_the_preparation_tries_again() -> None:
    service = Path(__file__).parents[1] / "system" / "pkgkiln-prepare@.service"
    assert f"RestartForceExitStatus={network.TRY_AGAIN}\n" in service.read_text()
