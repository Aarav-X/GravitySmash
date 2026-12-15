import Foundation
import FreefallCore
import Testing
@testable import FreefallApp

@MainActor
@Test(arguments: [true, false])
func speechModelRemovalReportsWhetherTheModelWasRemoved(succeeds: Bool) async {
    let models = SpeechModels { args in
        let executable = args.contains("remove") && !succeeds ? "/usr/bin/false" : "/usr/bin/true"
        return try BrainLaunch.pythonCommand([], install: .init(python: executable),
                                             bundlePath: "/fixtures/Freefall.app", uvCandidates: [],
                                             exists: { $0 == executable })
    }
    let id = "test"
    models.states[id] = .ready
    let removed = await withCheckedContinuation { continuation in
        models.remove(id) { continuation.resume(returning: $0) }
    }
    #expect(removed == succeeds)
    #expect(models.state(id) == (succeeds ? .missing : .ready))
}
