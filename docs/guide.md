# Guide

## Controls

Tap the name at the top to switch between the desktop and the laptop. The page remembers the choice. Each device has its own actions and its own messages, so neither waits for the other.

| Card | What it does |
| --- | --- |
| Model | Starts, switches or stops the model. Switching first stops the old one completely, so its memory is free. A model that is working is not switched. Stop always works. |
| OpenCode, DSH | Start the agent's web page and open it, or stop it. Saved sessions stay on disk. |
| DSH (laptop) | It also does the laptop's part of the shared chat, so a chat starts it by itself. Then it stops again after half an hour without work. If you start it yourself, it stays on. |
| Status | GPU memory, RAM, and whether the device is busy. |
| Device | Desktop: restart, shut down, scheduled start. Laptop: shut down, restart and sleep while it is on; turn on, restart and wake while it is not. |

Stopping, restarting and shutting down ask first, and then force their way through whatever is running. An action is never repeated because its answer was lost.

A script that sends an action can add `"quiet": true`. Then the phone hears only of a failure.

The phone also hears when an agent waits for a permission. For the shared chat, a tap on that message opens the chat, where it can be answered.

## The laptop

It stays an ordinary laptop. Nothing starts there at boot or on a timer. Everything goes over its own SSH server with the fixed commands in `phone-laptop.py`, and it works with nobody signed in.

- **Needed there**, in the folder `bin` of the home folder: `full-speed.ps1`, `stay-awake.ps1` and `stop-node.mjs` from [dsh-idris](https://github.com/IdrisAppliedAIResearch/dsh-idris/tree/idris/fork/bridge/laptop), and a script of your own, `switch-local-model.ps1 muse|qwen4|off`, that loads the model or unloads it.
- **OpenCode's password** comes with `deploy-laptop.ps1`. If the settings want one and it is missing there, OpenCode does not start.
- **Waking** sends a wake-on-LAN packet until the laptop answers, for up to 90 seconds. On Wi-Fi this works from sleep only. After *Shut down* it has to be switched on by hand.
- **Live values** come over one SSH connection that is open only while someone looks at them. Looking never wakes a sleeping laptop.
- **DSH there** works in the folder `PycharmProjects`. Never point it at the home folder: DSH lowers the protection of the folder it works in.
- **Logs and tasks there:** `llm-control\logs`, and the scheduled tasks `PhoneDsh`, `PhoneDshDesktop` (while somebody is signed in) and `PhoneOpenCode`. None has a trigger.
- The size of a model's window is written in `laptop/phone-dsh.patch.yml`, `laptop/phone-opencode.json` and `LAPTOP_CONTEXT` in `phone-metrics.py`. Keep them equal to what the model is started with.

After a change in `laptop/`, run `laptop\deploy-laptop.ps1`. After a change to DSH or OpenCode on the desktop, `python laptop\sync-laptop.py` says how the laptop's copy differs, and `apply` copies it over. Models, chats, sign-ins and `AGENTS.md` stay each machine's own.

`laptop\share-exa-key.ps1` gives the laptop the desktop's key for [opencode-toolkit](https://github.com/IdrisAppliedAIResearch/opencode-toolkit)'s web search, if you use one. The laptop encrypts it for itself.

## Metrics

Context and speed of the latest answers, tokens per day and per model, and running subagents. Tokens are counted once per finished answer, from OpenCode's database and DSH's session files on both devices, and stay counted when a chat is deleted. Nothing is sent to a model to get a number.

## Artifacts

Browses Downloads, Desktop and Documents. It shows pictures, PDF, Markdown, text, tables, audio, video and the text of Office files. HTML runs in a sandbox without network. The tab has no way to edit, delete, upload or run anything. *Open by desktop path* opens any other file on the PC.

A link to a file ends after an hour, or when the file changes.

## Tasks

Assignments for an agent, at a time, on certain days, or every few minutes. The PC must be on. Each task keeps one conversation, which you can read and continue. A task that was due while the PC was off runs once when it is back.

Agents manage tasks with `python scheduled-tasks.py list`, `create`, `update`, `pause`, `resume` and `run-now`.

Nobody has to sit and wait: after ten minutes without an answer, the scheduler picks the first option of a question and refuses a permission request. In DSH it ends the turn instead. The task's report says so.

## Old chats

Chats of subagents and runs of tasks add up to many gigabytes. Set `keep_days` in the settings, and once a day `chat-retention.py` deletes what has not changed for that many days. We use 30. Without it, nothing is deleted.

- **Goes:** chats of subagents in OpenCode and DSH, runs of tasks, and OpenCode's internal event log, which it needs only to replay a chat on another device.
- **Stays for good:** main chats, the latest run of every task, and the token counts. A subagent's chat also stays as long as one that it started itself is newer.

`python chat-retention.py --look` says what would go, and `--now` does it at once. What is gone cannot be brought back.

## Files next to the page

| Path | Contents |
| --- | --- |
| `state/` | History of actions, tasks and their runs |
| `logs/` | Logs, and the token ledger `token-usage-ledger.sqlite3` |
| `.ntfy-topic`, `.opencode-server-password` | The push topic and OpenCode's password, one line each. Both are secrets. |
