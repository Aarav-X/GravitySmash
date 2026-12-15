import CoreML
import FluidAudio
import Foundation

// One utterance of 16 kHz PCM16LE on stdin. Keep SDK logs out of the transcript.
let output = FileHandle(fileDescriptor: dup(STDOUT_FILENO))
dup2(STDERR_FILENO, STDOUT_FILENO)
let folders = ["v3": "parakeet-tdt-0.6b-v3", "ultra": "parakeet-ultra"]
guard CommandLine.arguments.count == 2, let folder = folders[CommandLine.arguments[1]] else { exit(2) }
let directory = URL.applicationSupportDirectory.appending(path: "FluidAudio/Models").appending(path: folder)
let data = FileHandle.standardInput.readDataToEndOfFile()
guard !data.isEmpty, data.count.isMultiple(of: 2), data.count <= 120 * 32000 else { exit(2) }
let samples = data.withUnsafeBytes { bytes in
    bytes.bindMemory(to: Int16.self).map { Float($0) / 32768 }
}
ModelHub.offlineMode = true
let config = MLModelConfiguration()
config.computeUnits = .cpuAndNeuralEngine
do {
    // FluidAudio's v3 cache resolver uses the canonical folder for both variants.
    // Open the selected files directly, including Ultra's own encoder.
    func load(_ name: String) throws -> MLModel {
        try MLModel(contentsOf: directory.appending(path: name + ".mlmodelc"), configuration: config)
    }
    let data = try Data(contentsOf: directory.appending(path: "parakeet_v3_vocab.json"))
    let vocabulary = try JSONDecoder().decode([Int: String].self, from: data)
    let models = try AsrModels(
        encoder: load("Encoder"), preprocessor: load("Preprocessor"),
        decoder: load("Decoder"), joint: load("JointDecisionv3"),
        configuration: config, vocabulary: vocabulary, version: .v3
    )
    let manager = AsrManager()
    try await manager.loadModels(models)
    var state = try TdtDecoderState()
    let result = try await manager.transcribe(samples, decoderState: &state)
    try output.write(contentsOf: Data(result.text.utf8))
} catch {
    exit(1)
}
