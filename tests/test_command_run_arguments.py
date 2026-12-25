"""Free-text command arguments are kept as spoken; power commands stay held."""
from __future__ import annotations

import pytest

from yazses.cmdsafety.classify import assess_command
from yazses.commands.grammar import classify


@pytest.mark.parametrize("spoken,cmd", [
    ("Run cd ..", "cd .."),
    ("run cd .", "cd ."),
    ("run git add .", "git add ."),
    ("run rm -rf .", "rm -rf ."),
    ("run cd ../..", "cd ../.."),
    ("run go test ./...", "go test ./..."),
    ("run ./x.", "./x"),
    ("Run ls *.", "ls *"),
    ("run echo 'hi'", "echo 'hi'"),
    ("run echo 'hi'.", "echo 'hi'"),
    ('"Run ls."', "ls"),
    ("run make build.", "make build"),
    ("run echo one", "echo one"),
])
def test_run_keeps_the_command_as_spoken(spoken, cmd):
    intent = classify(spoken)
    assert intent.action == "run_command"
    assert intent.args == {"cmd": cmd}


def test_names_keep_number_words_and_counts_do_not():
    assert classify("Open file one.txt.").args == {"name": "one.txt"}
    assert classify("rename it to layer two").args == {"name": "layer two"}
    assert classify("go to line seven").args == {"n": "7"}


@pytest.mark.parametrize("cmd", [
    "sudo reboot", "please reboot", "systemctl reboot", "sudo systemctl reboot",
    "ls && reboot", "ls; reboot", "ls | reboot", "ls && sudo reboot", "sleep 5\nreboot",
    "sudo reboot --force", "sudo reboot the box", "sudo -u root reboot",
    "/sbin/reboot", "sudo /sbin/shutdown -h now", "env reboot", "nohup reboot",
    "$(reboot)", "`reboot`", "(reboot)", "bash -c 'reboot'", "'reboot'",
    "if true; then reboot; fi", "reboot > /dev/null", "reboot?",
])
def test_power_commands_are_held(cmd):
    assert assess_command(cmd).level == "dangerous"


@pytest.mark.parametrize("text", [
    "we need to reboot the router", "please reboot the router", "echo reboot",
    "the server will shutdown tonight", "then reboot the router when you can",
])
def test_prose_about_power_is_not_held(text):
    assert assess_command(text).level != "dangerous"
