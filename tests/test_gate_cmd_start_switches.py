"""cmd.exe start accepts switches between an empty title and the program."""

from freefall.safety.gate import windows_deny


def test_cmd_start_switches_before_destructive_program_are_denied():
    for text in (
        'start "" /b format c: /q',
        'start "" /wait format c: /q',
        'start /b "" format.com c: /q',
        'start "" /min shutdown /s /t 0',
        'start "" /b vssadmin delete shadows /all /quiet',
        "start \"\" /b reg delete HKCU\\Software\\X /f",
        'cmd /c start "" /b format c: /q',
        'powershell -c "start /b format c: /q"',
    ):
        assert windows_deny(text), text


def test_ordinary_cmd_start_is_allowed():
    for text in (
        "start chrome https://example.com",
        'start "" notepad C:\\tmp\\notes.txt',
        "start /wait notepad",
        "start /b /min notepad",
        "start a new task",
    ):
        assert not windows_deny(text), text
