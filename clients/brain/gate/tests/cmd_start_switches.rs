use freefall_gate::windows_deny_text;

#[test]
fn cmd_start_switches_before_destructive_program_are_denied() {
    for t in [
        "start \"\" /b format c: /q",
        "start \"\" /wait format c: /q",
        "start /b \"\" format.com c: /q",
        "start \"\" /min shutdown /s /t 0",
        "start \"\" /b vssadmin delete shadows /all /quiet",
        "start \"\" /b reg delete HKCU\\Software\\X /f",
        "cmd /c start \"\" /b format c: /q",
        "powershell -c \"start /b format c: /q\"",
    ] {
        assert!(windows_deny_text(t), "{t}");
    }
}

#[test]
fn ordinary_cmd_start_is_allowed() {
    for t in [
        "start chrome https://example.com",
        "start \"\" notepad C:\\tmp\\notes.txt",
        "start /wait notepad",
        "start /b /min notepad",
        "start a new task",
    ] {
        assert!(!windows_deny_text(t), "{t}");
    }
}
