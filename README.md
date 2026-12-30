# Desktop controls

[![CI](https://github.com/IdrisAppliedAIResearch/desktop-controls/actions/workflows/ci.yml/badge.svg)](https://github.com/IdrisAppliedAIResearch/desktop-controls/actions/workflows/ci.yml)

A page on your phone that runs your Windows PC and your laptop: start and stop local AI models and coding agents, give agents scheduled tasks, watch tokens and speed, open files, and switch the machines on and off.

<p align="center">
  <img src="docs/images/desktop.png" width="210" alt="The controls of the desktop: a model is ready, OpenCode and DSH are running.">
  <img src="docs/images/laptop.png" width="210" alt="The same controls for the laptop, which is working.">
  <img src="docs/images/metrics.png" width="210" alt="Metrics: context in use and the speed of the latest answer.">
  <img src="docs/images/tasks.png" width="210" alt="Two scheduled tasks with their latest reports.">
</p>
<p align="center"><sub>All pictures show made-up data.</sub></p>

It grew around one setup: a PC with a large GPU, a laptop, [OpenCode](https://opencode.ai) and [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (DSH) as agents, and [Tailscale](https://tailscale.com) as the private network. The code is meant to be read and adapted, not installed with one click.

## Try it

The demo needs Windows, [Python](https://www.python.org) 3.13 and [Node.js](https://nodejs.org) 22 or later. It shows made-up data and does nothing.

```powershell
git clone https://github.com/IdrisAppliedAIResearch/desktop-controls.git
cd desktop-controls
pip install -r requirements.txt
npm ci
npm run demo
```

## How it works

```text
phone ──Tailscale──▶ PC: phone-control.py on 127.0.0.1:4098
                      ├─ model launcher and gateway (:8000, not in this repository)
                      ├─ OpenCode (:4096) and DSH (:3081, for the phone through dsh-phone-proxy.mjs on :8445)
                      ├─ notify-watcher.py ──▶ ntfy.sh ──▶ phone
                      └─ SSH ──▶ laptop: phone-services.ps1
```

| Folder | Contents |
| --- | --- |
| `app` | What runs: the server and its modules (`phone-*.py`), the page (`phone-*.js`, `.html`, `.css`), the launchers (`serve-*.ps1`) |
| `app/laptop` | The laptop's half |
| `app/restart` | Restarts what an agent runs on, so that it [goes on afterwards](docs/guide.md#restarting-what-an-agent-runs-on) |
| `tests` | Tests with stand-ins for everything real |
| `demo` | The demo and the script for the pictures |
| `docs/guide.md` | [What every tab does](docs/guide.md) |

Two parts live elsewhere. The page works without them, but not the cards that need them:

- **The model launcher.** The page calls `serve-swap.ps1 -Preload <model> -RegisterOwner` next to it and expects a gateway, `handoff-router.py`, on port 8000. It answers `/health`, `/running` and `/handoff/status`, and passes on `/v1/...`. The models themselves are named in `app/restart/service.ps1`, and in `MODELS` in `phone-control.py`, `phone-schedules.py` and `phone-metrics.py`, and in `phone-control.html`.
- **Scheduled start** asks a small always-on computer that wakes the PC (`power_scheduler` in the settings).

## Set it up

1. Install Python and the agents for your user, in their default places. The launchers look for them there.
2. Copy `app/phone-settings.example.json` to `app/phone-settings.json` and fill it in. Git ignores it.
3. Put a push topic of your own into `app/.ntfy-topic`, and a new password for OpenCode into `app/.opencode-server-password`. The browser asks for it, with the user name `opencode`.
4. For the laptop, make an SSH key for it, put [the scripts it needs](docs/guide.md#the-laptop) there, and run `app\laptop\deploy-laptop.ps1`.
5. Start `app\serve-phone-control.ps1`, for example at sign-in. It keeps the page running.
6. Put the page on your private network: `tailscale serve --bg --http=4098 http://127.0.0.1:4098`

| Setting | Meaning |
| --- | --- |
| `instance` | A word in the names of the locks that keep a second copy from starting |
| `time_zone` | For tasks that name none, such as `Europe/Berlin` |
| `desktop` | The PC's short name, full tailnet name, Tailscale address, and the address of its Ethernet card (for wake packets) |
| `laptop` | Its tailnet name, Tailscale and home network address, broadcast address, MAC address, user name, home folder and SSH key |
| `power_scheduler` | Name and port of the computer that starts the PC |
| `service_desk_tests` | Optional: a folder with heartbeat files of a long test run |
| `opencode_password` | `true`: OpenCode asks for its password. `false`: it lets everyone in, see [Security](#security) |
| `keep_days` | `0`: nothing is deleted. `30`: chats of subagents and runs of tasks go after 30 days, see [Old chats](docs/guide.md#old-chats) |
| `retired_models` | Models that you no longer run. Their tokens stay in the count |
| `dsh` | For `sync-laptop.py`: the scope of your own plugins, and the skills the laptop gets |
| `release` | The folder the page runs from, if it is not this one |

## Work on it

```powershell
git config core.hooksPath .githooks   # once: check every commit for secrets and private details
npm test                              # everything, about 20 seconds
npm run pictures                      # take the pictures above again
```

If the page runs from another folder, release into it:

```powershell
npm run release            # says what would change there
npm run release -- apply   # copies it, and keeps what it replaces
npm run release -- back    # undoes the last release
```

- One branch per change, small commits that say why, `main` always works.
- Tag what works: `git tag -a v1.1.0 -m "What is new"`. Only committed work can be released.
- To go back further than one release: `git switch --detach v1.0.0`, then `npm run release -- apply`.
- Put your own names, hosts and addresses in a file called `.private-words`, one per line. Commits that contain them are refused.

## Security

**Never expose this page to the internet. It has no login.** Everyone who reaches it can shut down both machines, start agents, and open any file on the PC that you can open. That includes every program on the PC, also an agent in a sandbox that may use the network.

- The network is the lock. Keep every service on `127.0.0.1` and share it with `tailscale serve` only, never with `tailscale funnel`. If other people or devices are in your tailnet, limit access with Tailscale's rules.
- **Against somebody who holds your unlocked phone,** put [owner-lock](https://github.com/IdrisAppliedAIResearch/owner-lock) in front. It asks for Face ID or a password, also for every Allow that an agent wants. This program knows of it: it keeps the lock running, and shares OpenCode only through it while it is on.
- `dsh-phone-proxy.mjs` signs in to DSH on behalf of anyone who reaches it. So everyone in your tailnet can run commands as you, on the PC and on the laptop.
- **On the laptop, DSH and OpenCode have administrator rights,** also while nobody is signed in (`app/laptop/phone-services.ps1`). Whoever reaches them can change everything there.
- **Keep OpenCode's password.** Without it, everyone in your tailnet can run commands there too, and so can another website that is open on the same computer: OpenCode does not check which name it is called by (DNS rebinding).
- This page and the DSH proxy do check: the host name, the origin, and the page also a token for every action. Other websites cannot use them.
- The page offers fixed actions only. It never runs a command that came from the browser.
- Push messages carry task names, the first lines of a result, and what an agent wants a permission for through [ntfy.sh](https://ntfy.sh). Whoever knows your topic can read them, so treat it like a password.

Please report a security problem privately, under *Security* → *Report a vulnerability*.

## License

**Dual licensed** by Idris Applied AI Research:

- [AGPL-3.0-or-later](LICENSE): free, for everyone. If others use your version, also over a network, they must be able to get its source.
- A [commercial license](COMMERCIAL-LICENSE.md), if you want to keep your changes private: write to [idrisappliedairesearch@gmail.com](mailto:idrisappliedairesearch@gmail.com).

Pull requests need a short [agreement](CONTRIBUTING.md#contributor-agreement), so that both licenses can cover them. The page uses [PDF.js](https://github.com/mozilla/pdf.js) (Apache-2.0, installed from npm) and [markdown-it](https://github.com/markdown-it/markdown-it) with the packages it contains (MIT and BSD-2-Clause, [notices](app/vendor/markdown-it-LICENSE), inside `phone-artifacts.js`), which keep their own licenses.
