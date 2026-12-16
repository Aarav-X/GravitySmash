# Freefall desktop preview for Windows

1. Install 64-bit Python 3.12 from python.org with pip, Tcl/Tk and the Python launcher.
2. Clone the repository or extract the source ZIP into a writable folder. Double-click Freefall.cmd. The first launch downloads dependencies into a local .venv folder. Leave the console open.
3. Choose a display and click **Run demo**. The demo captures that screen locally and prints scripted actions. It needs no API key. The launcher only runs previews and never clicks or types.
4. For a real plan, set the provider's API key in your environment before launching (for example OPENAI_API_KEY). Choose **Use a model**, enter a vision-capable vendor:model and a task, then click **Preview task**. Confirm only if you want to share the task and entire selected screen with that provider. Close sensitive windows first. Restart after changing monitors.

Click **Stop** to interrupt the preview. Closing the launcher stops its child process. The CLI saves local logs under runs and task history under %USERPROFILE%\.freefall by default. These can contain sensitive text.

This preview uses the Freefall Python engine. Voice and live control are outside this launcher.
