using System;
using System.Globalization;
using System.IO;
using System.Speech.Recognition;
using System.Text;

internal static class WindowsDictation {
    private static int Main(string[] args) {
        Console.OutputEncoding = new UTF8Encoding(false);
        try {
            var culture = new CultureInfo(args.Length == 0 ? "en-US" : args[0]);
            using (var audio = new MemoryStream()) {
                using (var input = Console.OpenStandardInput()) {
                    var buffer = new byte[8192];
                    int count;
                    while ((count = input.Read(buffer, 0, buffer.Length)) > 0) {
                        if (audio.Length + count > 8000000) return 2;
                        audio.Write(buffer, 0, count);
                    }
                }
                audio.Position = 0;
                using (var engine = new SpeechRecognitionEngine(culture)) {
                    engine.LoadGrammar(new DictationGrammar());
                    engine.SetInputToWaveStream(audio);
                    var text = new StringBuilder();
                    for (int n = 0; n < 20; ++n) {
                        var result = engine.Recognize(TimeSpan.FromSeconds(5));
                        if (result == null) break;
                        if (result.Confidence >= 0.35f) {
                            if (text.Length > 0) text.Append(' ');
                            text.Append(result.Text);
                        }
                    }
                    Console.WriteLine(text.ToString());
                }
            }
            return 0;
        } catch (Exception) {
            // Never echo audio, transcript or machine paths in failures.
            Console.Error.WriteLine("Windows offline dictation unavailable.");
            return 2;
        }
    }
}
