import Foundation
import FreefallClient

struct Recognition: Identifiable {
    let id: String
    let name: String

    static var installed: [Recognition] {
        let fm = FileManager.default
        guard let python = BrainProcess.readInstall()?.python else { return [] }
        let bin = URL(filePath: python).deletingLastPathComponent()
        let support = URL.applicationSupportDirectory
        var options: [Recognition] = []
        if fm.isExecutableFile(atPath: bin.appending(path: "FreefallParakeet").path) {
            for (variant, folder) in [("Ultra", "parakeet-ultra"), ("v3", "parakeet-tdt-0.6b-v3")] {
                let root = support.appending(path: "FluidAudio/Models").appending(path: folder)
                let files = ["Encoder.mlmodelc", "Decoder.mlmodelc", "JointDecisionv3.mlmodelc", "Preprocessor.mlmodelc", "parakeet_v3_vocab.json"]
                if files.allSatisfy({ fm.fileExists(atPath: root.appending(path: $0).path) }) {
                    options.append(Recognition(id: "parakeet:" + variant.lowercased(), name: "Parakeet " + variant))
                }
            }
        }
        if fm.isExecutableFile(atPath: bin.appending(path: "whisper-cli").path) {
            for folder in ["Freefall/Models", "superwhisper", "MacWhisper/models"] {
                let root = support.appending(path: folder)
                let files = (try? fm.contentsOfDirectory(atPath: root.path)) ?? []
                for file in files.sorted() where file.hasPrefix("ggml-") && file.hasSuffix(".bin") {
                    let model = file.dropFirst(5).dropLast(4).replacingOccurrences(of: "-", with: " ")
                    options.append(Recognition(id: root.appending(path: file).path, name: "Whisper " + model))
                }
            }
        }
        return options
    }

    static func environment(id: String, language: String) -> [String: String] {
        if id.isEmpty { return [:] }
        if id.hasPrefix("parakeet:") { return ["FREEFALL_STT": id] }
        return ["FREEFALL_STT": "whisper.cpp:" + language, "FREEFALL_WHISPER_MODEL": id]
    }
}
