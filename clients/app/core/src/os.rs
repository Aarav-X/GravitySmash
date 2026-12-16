//! The OS backend for the current platform, behind one factory so the bridge
//! and its tests never name an OS. Real backends are cfg-gated: Windows and
//! Linux only. `--fake` (or a test) uses the core's fakes, which never touch
//! the real screen, pointer or keyboard.
//!
//! The real backends are built on the thread that runs the session: they are
//! not `Send`.

use freefall_client_core::backend::Backends;
use freefall_client_core::fakes;
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::RunHooks;

pub struct Prepared {
    pub backends: Backends,
    pub hooks: RunHooks,
}

pub trait BackendFactory: Send + Sync {
    /// `client` in session.create. Its prefix tells the brain the platform.
    fn client_name(&self) -> String;
    /// A short label for the UI and tests: "fake", "linux", "windows".
    fn label(&self) -> &'static str;
    /// Build the backends for one task. Full screen only in this shell.
    fn build(&self, mode: Mode) -> Result<Prepared, String>;
}

/// The fake backends: a fixture frame, a scripted tree, an input recorder.
pub struct FakeFactory;

impl BackendFactory for FakeFactory {
    fn client_name(&self) -> String {
        #[cfg(target_os = "linux")]
        return freefall_linux::CLIENT_NAME.to_string();
        #[cfg(windows)]
        return freefall_windows::CLIENT_NAME.to_string();
        #[cfg(not(any(target_os = "linux", windows)))]
        return "freefall-fake/0.2".to_string();
    }
    fn label(&self) -> &'static str {
        "fake"
    }
    fn build(&self, _mode: Mode) -> Result<Prepared, String> {
        Ok(Prepared {
            backends: fakes::backends(None).0,
            hooks: RunHooks::fake(),
        })
    }
}

/// The real backends of this OS.
pub struct OsFactory;

impl BackendFactory for OsFactory {
    fn client_name(&self) -> String {
        FakeFactory.client_name()
    }

    fn label(&self) -> &'static str {
        if cfg!(target_os = "linux") {
            "linux"
        } else if cfg!(windows) {
            "windows"
        } else {
            "unsupported"
        }
    }

    #[cfg(target_os = "linux")]
    fn build(&self, mode: Mode) -> Result<Prepared, String> {
        use freefall_client_core::runner::FAKE_TARGET;
        let real = freefall_linux::real_backends(mode, None)?;
        let monitor = freefall_linux::require_monitor(mode, real.monitor)
            .map_err(|why| freefall_linux::with_cause(why, real.monitor_error))?;
        Ok(Prepared {
            backends: real.backends,
            hooks: RunHooks {
                target: real.target.unwrap_or(FAKE_TARGET),
                user_events: freefall_linux::user_monitor(monitor),
            },
        })
    }

    // Unverified: written against clients/windows/src/lib.rs `real`, type-checked
    // only by CI on Windows (not run on this Linux machine).
    #[cfg(windows)]
    fn build(&self, mode: Mode) -> Result<Prepared, String> {
        use freefall_client_core::runner::FAKE_TARGET;
        freefall_windows::win::init()?;
        let backends = freefall_windows::win::backends(None, mode == Mode::Background)?;
        let monitor = freefall_windows::win::monitor::Monitor::start()?;
        Ok(Prepared {
            backends,
            hooks: RunHooks {
                target: FAKE_TARGET,
                user_events: Box::new(move || monitor.drain()),
            },
        })
    }

    #[cfg(not(any(target_os = "linux", windows)))]
    fn build(&self, _mode: Mode) -> Result<Prepared, String> {
        Err("the real backends of this app run on Windows and Linux; the macOS app is the Swift one (use --fake to try the shell)".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_fake_factory_builds_without_touching_the_machine() {
        let p = FakeFactory.build(Mode::DryRun).unwrap();
        assert_eq!(p.backends.capture.displays().len(), 1);
        assert_eq!(FakeFactory.label(), "fake");
        assert!(FakeFactory.client_name().starts_with("freefall-"));
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn linux_declares_the_linux_platform() {
        assert!(OsFactory.client_name().starts_with("freefall-linux/"));
        assert_eq!(OsFactory.label(), "linux");
    }
}
