//! `say` replies through the Windows speech API (#161). System.Speech is the
//! speech API every Windows has had since Vista; Freefall drives it through
//! a short-lived PowerShell process so the client takes no new crate or COM
//! dependency. `stop` kills the process, silencing it mid-word. PowerShell
//! is always present on Windows 10/11; spawn failures are swallowed like
//! every speech error (a say line still reaches stdout).

use freefall_client_core::backend::Speech;
use freefall_client_core::speech::ProcSpeech;

/// One `'` inside the text is doubled, the PowerShell single-quote escape.
fn args(text: &str) -> Vec<String> {
    vec![
        "-NoProfile".into(),
        "-NonInteractive".into(),
        "-Command".into(),
        format!(
            "Add-Type -AssemblyName System.Speech; \
             (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{}')",
            text.replace('\'', "''")
        ),
    ]
}

pub fn system() -> Box<dyn Speech> {
    Box::new(ProcSpeech::new("powershell", args))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quotes_inside_the_line_are_escaped_for_powershell() {
        let a = args("it's done");
        let script = &a[3];
        assert!(script.contains("Speak('it''s done')"), "{script}");
        assert!(script.contains("System.Speech"));
    }
}
