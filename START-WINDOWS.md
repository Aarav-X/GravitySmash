# Freefall Desktop for Windows x64

## Install

Run **Freefall-Setup-x64.exe**, then open **Freefall Desktop** from Start. This unsigned preview installs Python 3.12 and the app for your Windows account. Windows may show a security warning. Only install a build from a source you trust. Close the app before upgrading or uninstalling it through Settings → Apps. Uninstalling preserves logs and task history.

To run from source instead, install 64-bit Python 3.12 with pip, Tcl/Tk and the Python launcher. Extract the repository into a writable folder and double-click **Freefall.cmd**. The first launch installs dependencies in the local virtual environment.

## First run

Choose a display and click **Run demo**. This local scripted preview never clicks or types. Restart after changing monitors.

For your own task, set the provider key in your Windows user environment variables before launching (for example `OPENAI_API_KEY`). Select **Text task**, enter a vision-capable model and a request, then click **Preview task**. Close sensitive windows first. Confirm only if you want to send the request and images of the entire selected display to your model provider. Provider charges may apply.

## Mouse and keyboard control

1. Open a blank Notepad document. Leave it directly behind Freefall on the selected screen.
2. Enter a simple task such as “Click inside the blank document and type Hello”. Check **Allow mouse and keyboard control** and click **Start live**. This also works with the voice modes below.
3. Review the confirmation. The launcher minimizes when you approve. Control applies across applications. Keys go to the focused window. The display selector controls capture and does not isolate input.
4. **Press Esc twice within one second to stop**, or restore Freefall from the taskbar and click **Stop**. Avoid elevated windows because Windows may block input hooks there. The launcher refuses live control if the input monitor fails to start.

Freefall asks before actions flagged by its safety gate. Choose **Deny** or **Allow once**. Closing the prompt or waiting a minute denies the action. Stay present during a run. Live control resets to off after each session.

Logs are saved under `%LOCALAPPDATA%\Freefall Desktop\runs` for the Start menu installation or `runs` in the source checkout. Default task history lives under `%USERPROFILE%\.freefall`. These files may contain sensitive text.

## Voice input

Choose **Microphone** for a spoken request or **WAV file** to browse for a 16-bit PCM recording. Select the planning model and language. Automatic detection depends on the transcription service.

- **whisper-local** requires a running local Whisper server. Configure its loopback URL with `FREEFALL_WHISPER_LOCAL_BASE_URL` if needed. The planning model still receives the transcript and screen images.
- **openai:gpt-4o-mini-transcribe** sends audio to OpenAI and requires `OPENAI_API_KEY`. Usage charges may apply.

Click **Start listening** or **Preview task**, review the sharing prompt and confirm. Speak a direct request such as “Open the calendar”. The microphone can remain active until the task ends or you click **Stop**. If Windows blocks the microphone, check microphone access for desktop apps in Windows privacy settings.

After a run, **Save log** exports the visible output as UTF-8 text. Review it for private content before sharing.
