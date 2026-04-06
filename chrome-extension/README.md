# Sentinel Operator Extension

This Chrome extension is a lightweight operator control surface for Sentinel's
human-in-the-loop browser runs. It does not automate protected checkpoints or
attempt to bypass anti-bot systems. Its job is to let a human pause the agent,
work in the real browser session, leave a note, and return control to the
agent on the same run.

## What It Does

- Connects to an active Sentinel run over the existing `/ws/{run_id}` socket
- Sends `operator_takeover`, `note`, and `return_to_agent` interventions
- Shows live run state, recovery state, and handoff details
- Opens the full Sentinel run console in the local frontend

## Load The Extension

1. Open `chrome://extensions`
2. Enable `Developer mode`
3. Click `Load unpacked`
4. Select this `chrome-extension/` folder

## Configure It

The popup stores three values in `chrome.storage.local`:

- `API Base URL`: defaults to `http://127.0.0.1:8000`
- `Frontend URL`: defaults to `http://127.0.0.1:3000`
- `Run ID`: the Sentinel run you want to control

When a run ID is present, the popup connects to `ws://.../ws/{run_id}` and
resyncs automatically.

## Recommended Flow

1. Start the run in attached-user-browser mode
2. When Sentinel pauses for operator help, open the extension popup
3. Click `Take Control`
4. Solve the checkpoint manually in Chrome
5. Optionally leave a note
6. Click `Return To Agent`

If the page is still on a challenge, the backend will reject the resume action.

## Notes

- The popup websocket is only active while the popup is open
- Closing the popup does not affect the paused run state
- The extension is intentionally build-free and uses plain HTML, CSS, and JS
