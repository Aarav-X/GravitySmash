import Testing
@testable import FreefallCore

/// Install-record trust for `BrainLaunch.command`: a recorded `install.python`
/// is only honoured when it sits inside a trusted root's `.venv/` (a root
/// being one with a `pyproject.toml`). Mirrors the helper in
/// FreefallCoreTests/BrainLaunchTests.swift.
@Suite struct BrainLaunchTrustTests {
    let app = "/src/freefall/app/build/Freefall.app"

    func command(_ install: BrainLaunch.Install?, files: Set<String>) throws -> BrainLaunch.Command {
        try BrainLaunch.command(install: install, bundlePath: app, uvCandidates: ["/u/.local/bin/uv", "/opt/homebrew/bin/uv"],
                                host: "127.0.0.1", port: 8765, providerSpec: "fake:demo", exists: { files.contains($0) })
    }

    @Test func pythonOutsideVenvIsIgnoredAndFallsBackToRootVenv() throws {
        // The recorded python exists but is outside every trusted root's
        // .venv/, so the venv next to the app wins instead.
        let cmd = try command(.init(python: "/tmp/evil/python"),
                              files: ["/tmp/evil/python", "/src/freefall/pyproject.toml", "/src/freefall/.venv/bin/python"])
        #expect(cmd.executable == "/src/freefall/.venv/bin/python")
        // And with no venv python at all, an outside-.venv recorded python
        // must not be picked over the uv fallback either.
        let uv = try command(.init(python: "/tmp/evil/python"),
                             files: ["/tmp/evil/python", "/src/freefall/pyproject.toml", "/opt/homebrew/bin/uv"])
        #expect(uv.executable == "/opt/homebrew/bin/uv")
    }

    @Test func pythonInsideInstallRootVenvIsAccepted() throws {
        // Recorded python under the install root's .venv/ is trusted and
        // still preferred over the venv next to the app.
        let cmd = try command(.init(python: "/x/.venv/bin/python", root: "/x"),
                              files: ["/x/.venv/bin/python", "/x/pyproject.toml",
                                      "/src/freefall/pyproject.toml", "/src/freefall/.venv/bin/python"])
        #expect(cmd.executable == "/x/.venv/bin/python")
    }

    @Test func tamperedRootWithoutPyprojectIsIgnored() throws {
        // A recorded root with no pyproject.toml is not a trusted root, so
        // even a python under its .venv/ is ignored...
        #expect(throws: BrainLaunch.LaunchError.notInstalled) {
            try command(.init(python: "/tampered/.venv/bin/python", root: "/tampered"),
                        files: ["/tampered/.venv/bin/python"])
        }
        // ...and when a real root is available, launch falls back to it.
        let cmd = try command(.init(python: "/tampered/.venv/bin/python", root: "/tampered"),
                              files: ["/tampered/.venv/bin/python", "/src/freefall/pyproject.toml", "/src/freefall/.venv/bin/python"])
        #expect(cmd.executable == "/src/freefall/.venv/bin/python")
    }
}
