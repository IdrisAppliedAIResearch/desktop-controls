# For agents working in this repository

A phone page that controls a Windows PC and a laptop. Python server, plain JavaScript page, PowerShell launchers. Read `README.md` first and `docs/guide.md` for what each part does.

- **Real machines hang on this.** Never test against the live page, the models or the laptop. `npm run demo` shows the page, `npm test` covers the rest with stand-ins.
- **Nothing of one PC in the code.** Names, addresses, folders and the time zone belong in `app/phone-settings.json`, with a made-up value in the example and a test in `tests/test-settings.py`. Use `$PSScriptRoot`, `$env:USERPROFILE` or `Path(__file__)` for folders.
- **Made-up data only** in tests, pictures and commit messages. The commit check refuses private details and secrets. Never skip it with `--no-verify`.
- An action must never run twice because an answer was lost: save it before you do it, and keep the request ID.
- Everything that stops, restarts or shuts down asks first. The page never sends a command, only the name of a fixed action.
- Change the `?v=` stamp in `phone-control.html` whenever a script or style changes. Otherwise phones keep the old one.
- Look at the page after a visible change, at 390 px width, for the desktop and the laptop: `npm run pictures`.
- Work on a branch and commit every finished step with a message that says why. Run `npm test` first. Tag versions that work.
- Never edit the live folder. `npm run release` shows the difference. Release, restart and push only when the user asks.
