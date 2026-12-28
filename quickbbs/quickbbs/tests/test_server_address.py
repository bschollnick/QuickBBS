"""SERVER_IP and SERVER_PORT are the default address of every way to start the server."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import get_commands, load_command_class
from django.core.management.commands.runserver import Command as RunserverCommand

pytestmark = pytest.mark.api

PROJECT_DIRECTORY = Path(settings.BASE_DIR)
DEFAULT_ADDRESS = f"{settings.SERVER_IP}:{settings.SERVER_PORT}"


def test_runserver_default_address() -> None:
    """The `runserver` that manage.py loads defaults to the two settings."""
    command = load_command_class(get_commands()["runserver"], "runserver")
    assert isinstance(command, RunserverCommand)
    assert f"{command.default_addr}:{command.default_port}" == DEFAULT_ADDRESS


def test_runserver_plus_default_address() -> None:
    """django-extensions reads its default from this setting."""
    assert settings.RUNSERVERPLUS_SERVER_ADDRESS_PORT == DEFAULT_ADDRESS


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        ("", DEFAULT_ADDRESS),
        ("9000", f"{settings.SERVER_IP}:9000"),
        ("127.0.0.1:9000", "127.0.0.1:9000"),
        ("not-a-port:x", None),
    ],
)
def test_start_script_address(argument: str, expected: str | None) -> None:
    """server_address.sh uses the script's argument, then the settings, and rejects a bad port."""
    result = subprocess.run(
        ["/bin/bash", "-c", 'source ./server_address.sh && echo "$BIND_ADDRESS $HOST:$PORT"', "start", argument],
        cwd=PROJECT_DIRECTORY,
        capture_output=True,
        text=True,
        check=False,
    )
    if expected is None:
        assert result.returncode == 1
    else:
        assert result.stdout.split() == [expected, expected]


def test_every_server_script_uses_the_shared_address() -> None:
    """Each script that starts a web server sources server_address.sh."""
    scripts = [path for path in PROJECT_DIRECTORY.glob("start_*.sh") if "QUICKBBS_SERVER=1" in path.read_text()]
    assert scripts
    assert [path.name for path in scripts if "source ./server_address.sh" not in path.read_text()] == []
