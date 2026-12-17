import Testing
@testable import FreefallCore

/// Everything setup sets, already in place: OpenAI with its key (which is
/// also the cloud speech key), consent, every permission.
private let allSet = SetupReadiness.Facts(permissionsGranted: true, provider: "OpenAI", savedKeys: ["OPENAI_API_KEY"],
                                          consentCovered: true)

private func with(_ change: (inout SetupReadiness.Facts) -> Void) -> SetupReadiness.Facts {
    var f = allSet
    change(&f)
    return f
}

@Test func everythingSetSkipsSetup() {
    #expect(SetupReadiness.missing(allSet) == [])
    #expect(SetupReadiness.ready(allSet))
    #expect(SetupReadiness.speechModelToCheck(allSet) == nil)
}

@Test func setupAlreadyOnScreenIsNeverSkipped() {
    // Reopened from the Dock midway, with everything set by now: setup comes forward.
    let f = with { $0.setupOnScreen = true }
    #expect(SetupReadiness.missing(f) == [])
    #expect(!SetupReadiness.ready(f))
    #expect(SetupReadiness.speechModelToCheck(with { $0.setupOnScreen = true; $0.speechModel = LocalSpeechModel.defaultID }) == nil)
}

@Test func aMissingPermissionShowsSetup() {
    let f = with { $0.permissionsGranted = false }
    #expect(SetupReadiness.missing(f) == [.permissions])
    #expect(!SetupReadiness.ready(f))
}

@Test func theDemoModelIsNoPlanner() {
    let f = with { $0.provider = "Demo" }
    #expect(SetupReadiness.missing(f) == [.planner])
}

@Test func aProviderWithoutItsKeyIsNoPlanner() {
    // Anthropic's key is missing; the OpenAI key still carries the voice.
    let f = with { $0.provider = "Anthropic" }
    #expect(SetupReadiness.missing(f) == [.planner])
    #expect(SetupReadiness.ready(with { $0.provider = "Anthropic"; $0.savedKeys.insert("ANTHROPIC_API_KEY") }))
}

@Test func keylessPlannersNeedNoKey() {
    for p in ["Local", ChatGPTPlan.providerName] {
        #expect(SetupReadiness.plannerSet(with { $0.provider = p; $0.savedKeys = [] }), "\(p)")
        #expect(SetupReadiness.ready(with { $0.provider = p }), "\(p)")
    }
}

@Test func consentThatDoesNotCoverTheRecipientsShowsSetup() {
    let f = with { $0.consentCovered = false }
    #expect(SetupReadiness.missing(f) == [.consent])
}

@Test func cloudSpeechWithoutItsKeyIsNoVoice() {
    // Local planner (no key), cloud speech to text, no OpenAI key.
    let f = with { $0.provider = "Local"; $0.savedKeys = [] }
    #expect(SetupReadiness.missing(f) == [.voice])
    #expect(SetupReadiness.speechModelToCheck(f) == nil)  // nothing on the Mac would change that
}

@Test func anOnDeviceModelCountsOnlyOnceTheBrainSaysItIsThere() {
    let chosen = with { $0.provider = "Local"; $0.savedKeys = []; $0.speechModel = LocalSpeechModel.defaultID }
    #expect(SetupReadiness.missing(chosen) == [.voice])
    #expect(SetupReadiness.speechModelToCheck(chosen) == LocalSpeechModel.defaultID)
    var there = chosen
    there.speechModelOnMac = true
    #expect(SetupReadiness.ready(there))
    var gone = chosen
    gone.speechModelOnMac = false
    #expect(SetupReadiness.missing(gone) == [.voice])
    #expect(SetupReadiness.speechModelToCheck(gone) == nil)
    // A saved cloud key does not stand in for a chosen model that is gone.
    #expect(!SetupReadiness.voiceSet(with { $0.speechModel = LocalSpeechModel.defaultID; $0.speechModelOnMac = false }))
}

@Test func theBrainIsNotAskedWhenSomethingElseIsMissing() {
    let f = with { $0.speechModel = LocalSpeechModel.defaultID; $0.permissionsGranted = false }
    #expect(SetupReadiness.missing(f) == [.permissions, .voice])
    #expect(SetupReadiness.speechModelToCheck(f) == nil)
}

@Test func theWhisperServerNeedsNoKey() {
    let f = with { $0.provider = "Local"; $0.savedKeys = []; $0.whisperServer = true }
    #expect(SetupReadiness.ready(f))
}

@Test func everyMissingPieceIsNamed() {
    let none = SetupReadiness.Facts(permissionsGranted: false, provider: "Demo", savedKeys: [], consentCovered: false)
    #expect(SetupReadiness.missing(none) == [.planner, .consent, .permissions, .voice])
}

@Test func theNoteNamesTheTalkShortcutFromSettings() {
    #expect(SetupReadiness.talkLine(.defaultTalk) == "Hold ⌃ space and say what to do.")
    let talk = Shortcut(keyCode: 49, modifiers: [.control, .option])
    #expect(SetupReadiness.talkLine(talk) == "Hold ⌃ ⌥ space and say what to do.")
    #expect(SetupReadiness.talkLine(Shortcut(keyCode: 40, modifiers: [.cmd, .shift])) == "Hold ⇧ ⌘ K and say what to do.")
    #expect(SetupReadiness.spoken(talk) == "Freefall is ready. Hold Control, Option and Space and say what to do.")
}
