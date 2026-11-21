import subprocess
from unittest.mock import patch

from mcp_servers.mac_ctl import tools as mac


def cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def test_quote_escaping():
    assert mac.applescript_quote('say "hi"') == '"say \\"hi\\""'
    assert mac.applescript_quote("a\\b") == '"a\\\\b"'
    assert mac.applescript_quote("l1\nl2") == '"l1" & linefeed & "l2"'
    # injection attempt stays inside the string literal
    q = mac.applescript_quote('x" & (do shell script "rm -rf ~") & "')
    assert q.startswith('"x\\"') and '\\"rm -rf ~\\"' in q
    assert "\x00" not in mac.applescript_quote("a\x00b")


def test_open_app_uses_argv_no_shell():
    with patch.object(mac.subprocess, "run", return_value=cp()) as run:
        assert "Opened Spotify" in mac.open_app("Spotify")
    args, kwargs = run.call_args
    assert args[0] == ["open", "-a", "Spotify"]
    assert not kwargs.get("shell")


def test_open_app_rejects_flag_like_name():
    with patch.object(mac.subprocess, "run") as run:
        assert "valid" in mac.open_app("-a evil")
        run.assert_not_called()


def test_open_app_error_returned_as_text():
    with patch.object(mac.subprocess, "run", return_value=cp(1, "", "Unable to find application")):
        assert "Couldn't open" in mac.open_app("Nope")


def test_quit_app_script():
    with patch.object(mac.subprocess, "run", return_value=cp()) as run:
        mac.quit_app('We"ird')
    cmd = run.call_args[0][0]
    assert cmd[:2] == ["osascript", "-e"] and cmd[2] == 'tell application "We\\"ird" to quit'


def test_set_volume_and_bounds():
    with patch.object(mac.subprocess, "run", return_value=cp()) as run:
        assert "30" in mac.set_volume(30)
        assert run.call_args[0][0] == ["osascript", "-e", "set volume output volume 30"]
    with patch.object(mac.subprocess, "run") as run:
        assert "between" in mac.set_volume(150)
        assert "number" in mac.set_volume("loud")
        run.assert_not_called()


def test_get_volume():
    with patch.object(mac.subprocess, "run", return_value=cp(0, "42\n")):
        assert mac.get_volume() == "Volume is 42."


def test_osascript_missing_and_timeout():
    with patch.object(mac.subprocess, "run", side_effect=FileNotFoundError):
        assert "not available" in mac.get_volume()
    with patch.object(mac.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
        assert "timed out" in mac.get_volume()


def test_get_datetime():
    assert mac.get_datetime().startswith("It's ")


def test_create_note_escapes_html_and_quotes():
    with patch.object(mac.subprocess, "run", return_value=cp()) as run:
        out = mac.create_note('T"1', 'a <b> & "c"\nline2')
    assert "Created note" in out
    script = run.call_args[0][0][2]
    assert script.startswith('tell application "Notes" to make new note')
    assert "&lt;b&gt;" in script and "&amp;" in script and "<br>" in script
    assert 'T\\"1' in script or "T&quot;1" in script
