# Freefall desktop preview for Windows

1. Install 64-bit Python 3.12 from python.org with pip, Tcl/Tk and the Python launcher.
2. Clone the repository or extract the source ZIP into a writable folder. Double-click Freefall.cmd. The first launch downloads dependencies into a local .venv folder. Leave the console open.
3. Choose a display and click **Run demo**. The demo captures that screen locally and prints scripted actions. It needs no API key. The launcher only runs previews and never clicks or types.
4. For a real plan, set the provider's API key in your environment before launching (for example OPENAI_API_KEY). Choose **Text task**, enter a vision-capable vendor:model and a task, then click **Preview task**. Confirm only if you want to share the task and entire selected screen with that provider. Close sensitive windows first. Restart after changing monitors.

Click **Stop** to interrupt the preview. Closing the launcher stops its child process. The CLI saves local logs under runs and task history under %USERPROFILE%\.freefall by default. These can contain sensitive text.

## Voice previews

Choose **Microphone** for a spoken request or **WAV file** to browse for a 16-bit PCM recording. Select the planning model and language. Automatic detection depends on the transcription service.

- **whisper-local** requires a running local Whisper server. Configure its loopback URL with `FREEFALL_WHISPER_LOCAL_BASE_URL` if needed. The planning model still receives the transcript and screen images.
- **openai:gpt-4o-mini-transcribe** sends audio to OpenAI and requires `OPENAI_API_KEY`. Usage charges may apply.

Click **Start listening** or **Preview task**, review the sharing prompt and confirm. Speak a direct request such as “Open the calendar”. The microphone can remain active until the task ends or you click **Stop**. If Windows blocks the microphone, check microphone access for desktop apps in Windows privacy settings.

After a run, **Save log** exports the visible output as UTF-8 text. Review it for private content before sharing. All modes are dry runs. Live control is unavailable in this launcher.
