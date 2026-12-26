<p align="center"><img src="assets/icon-256.png" width="128" alt="os3-router"></p>

# os3-router

Use your **Codex / ChatGPT subscription** and/or your **Claude Code** login as the LLM for **rabbit OS3**:
chat, tool calling, workers, browser and computer use, and **image generation and editing**, all on the
subscription you already pay for. Mix them per role, e.g. `gpt-6-luna` for the main chat and `claude-sonnet-5-5`
for the workers. It includes the OS3 Router app, token and limit tracking, a watchdog that repairs a stuck
rabbit-agent, and automatic updates.

**Up to date with (0.7, December 2026):** OS3's reorganised settings (**settings → model & billing**, tiers
*main* and *background*), the **rabbit OS3 desktop app** (also when it runs the rabbit-agent itself), and
**Claude Code 2.1** (Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5; choose which of your Claude accounts is used).

**Highlights**
- **Your subscription, not an API bill:** Codex (ChatGPT Plus/Pro) and Claude Code logins, per role
- **Fast and light on your limits (0.5):** one Codex stays running (replies up to 3× faster) and your chat keeps
  its conversation, so about 92% of it comes from the cache
- **Two ChatGPT accounts (0.5):** when one runs out, the router continues on the next and comes back later
- **Images included:** rabbit makes and edits pictures with Codex's own image generation, no paid image provider
- **Browser and computer use that doesn't give up:** workers look at the screen when a page can't be read
  (Excel Online, Google Docs, canvas apps) and check again before saying something isn't there
- **Keeps working:** watchdog for the rabbit-agent tunnel, fallback model at the usage limit, automatic updates
  that test themselves before switching over

```
OS3 cloud ──▶ rabbit-agent (your machine) ──▶ os3-router (localhost:11435) ──▶ codex exec / claude -p ──▶ your subscription
```

> ⚠️ **Read first.** This drives the official Codex CLI and/or the official Claude Code CLI, unmodified, with
> **your own** login. Check whether OpenAI's and Anthropic's terms allow using your subscription this way;
> that decision is yours (see [Claude Code](#claude-code) for what we found). Heavy agent use also burns
> through your 5-hour and weekly limits quickly (the dashboard shows both).

> The project was called **codex-os3** before 0.2.0; old links redirect, and existing installs keep working.

## Install

On a computer that is connected to OS3 (it runs the rabbit OS3 app, or the rabbit-agent from OS3's
**settings → devices → rabbit agents**), in a terminal **on that computer** (not over SSH):

**macOS / Linux**
```sh
curl -fsSL https://raw.githubusercontent.com/Nesbesss/os3-router/main/install.sh | bash
```

**Windows (beta: no real OS3 test yet)**
```powershell
irm https://raw.githubusercontent.com/Nesbesss/os3-router/main/install.ps1 | iex
```

The installer:
1. uses Python 3.9+ if the machine has it, otherwise downloads a private Python just for the router (nothing else on the system changes); installs the Codex CLI with OpenAI's own installer if needed (no Node.js required) and signs you in (with a link + code when there is no browser, e.g. over SSH); if Claude Code is installed, it is detected too. If a step fails it tells you which one and what to do, and everything it printed is saved in `~/.codex-os3/install.log`
2. checks that this computer is connected to OS3 (the rabbit-agent, whether rabbit's install command or the rabbit OS3 app runs it)
3. installs the router as a service (launchd / systemd / Task Scheduler) that starts at login and restarts on crashes
4. installs the **OS3 Router app** (macOS) or tray icon (Windows)
5. opens the setup page and **waits until OS3 connects**

Then open the dashboard (`http://localhost:11435`): the **setup wizard** walks you through OS3 step by step,
draws each OS3 screen with your own values, checks each step live, and has a **Test my setup** button. In
short, in OS3 go to **settings → model & billing → add provider**, choose the provider **Local model**, and enter:

| field | value |
|---|---|
| device | **this computer** (the one you installed on); it must say *online* |
| endpoint | `http://localhost:11435/v1` (OS3 fills in Ollama's port 11434: replace it) |
| model id | `os3-router` (only a name; see [Models](#models)) |
| api key (optional) | shown by the installer and on the setup page; OS3 calls it optional, the router needs it |
| advanced → context window (tokens) | `200000` |
| advanced → max output tokens | leave empty |

Press **save connection**, then check **models** on the same page: both tiers, **main** and **background**,
must have your *local model* under **key**. OS3 only fills in a tier that was still empty, so after using
another provider you switch them yourself.

> OS3 before late 2026 called this page **api keys** and had one connection instead of a list of providers.
> The router works with both; only the labels differ.

**Pick models per role.** OS3 gives a Local model one model id for everything, but the router knows who is
asking, so you choose a model for each role in the app (Models):

| role | used for | default |
|---|---|---|
| **Chat** | the main chat you talk to | `gpt-6-luna` · medium |
| **Workers** | workers that carry out tasks (shell, files, computer use) | `gpt-6-sol` · medium |
| **Background** | memory, fact extraction and reply review (frequent, light) | `gpt-6-luna` · low |

(The roles are the router's own and are named after what the calls do. OS3's two tiers, *main* and
*background*, used to be called *standard* and *small*; with a Local model both go to the router anyway.)

The Codex list comes from your Codex account, so new models show up by themselves; Claude models appear
when Claude Code is installed. The dashboard shows token use per role.

**Effort.** The effort you set per role in the app is the one used. OS3 sends a reasoning effort with every
request, also when its own setting is left on *default*, and that used to silently override the app. If you
do set efforts in OS3 and want those to count for chat and workers, switch on **Let OS3 decide the effort**
under Models.

**Several nodes?** Install the router on **one** machine, ideally the one that is always on, and
pick it as the LLM device. Tasks still run on every node. No Tailscale, ngrok, or open ports are needed,
because rabbit relays model calls through the rabbit-agent of the device you picked.

**Other OS3 machines** (computers that don't run the router) can get a small keep-alive that reconnects their
rabbit-agent after sleep or a lost connection:
```sh
curl -fsSL https://raw.githubusercontent.com/Nesbesss/os3-router/main/install.sh | bash -s -- --node-only
```

**Fallback at the usage limit.** In Settings → Models, give a role a fallback model (e.g. Workers:
`gpt-6-sol`, fallback `claude-sonnet-5-5`). When a subscription hits its limit, the same request is retried on
the fallback, OS3 keeps working, and the router tries the main model again every 15 minutes.

**Get help (Self fix).** Describe the problem in the dashboard; the router adds its own diagnostics (checks,
recent errors, the rabbit-agent log; never your messages or keys), asks `gpt-6-luna` for the cause and
offers fixes from a fixed, safe list (update Codex, restart the agent, …) that only run when you click them.

## What it does for OS3

Codex is an agent CLI, not a chat API, so the router does a lot of translation:

- **Tool calling** via a strict output schema, with **several calls per turn** (OS3's computer-use
  skill requires "act → wait → screenshot → look" in one turn)
- **Screenshots** go to the model as real images; the newest 2 are attached
- **One long-running Codex** (`codex app-server`, since 0.5): no process start per request, so replies come up to
  3× faster. Windows uses one `codex exec` per request for now; set `engine` to `exec` or `appserver` to choose.
- **One Codex conversation per task and per chat:** each turn sends only what's new instead of re-reading the
  whole conversation, the model keeps its own reasoning, and almost everything is read from the cache. OS3's
  changing "current time / state" note at the end of each chat request no longer forces a fresh start.
- **Call repair and validation** before OS3 sees a call: broken JSON escapes, device names or garbled device ids
  instead of ids, dlam actions sent as script names, missing `feed_image` after a screenshot, and every
  argument checked against OS3's tool schemas and `act.py`'s own parser. Invalid calls go back to the model once
  to be fixed.
- **Self-checks:** a false "tool not available" gets one retry, "done" after computer use gets one
  verify pass, and a screenshot loop gets a nudge. These extra steps can never make a request fail.
- **Browser workers that look:** when a web page's text comes back empty (Excel/Word Online, Google Docs, apps
  that draw their content), workers switch to screenshots and click through like a person; a "couldn't find it"
  after browsing gets one more careful look first
- **Hang handling:** no Codex activity for 90 s means the call is killed and retried once
- **Usage limit** shows up in OS3 as a clear message with the reset time, not "something went wrong"
- **Zero-downtime updates:** upgrades swap the worker process while running requests finish
- **Automatic updates:** every 30 min it checks for a new release, runs that release's tests on your machine,
  and only then switches over (keeps the previous version; off in Settings; see [Updates](#updates))

## Images: generate and edit with your subscription

OS3's newest version asks for a paid image provider when a task needs a picture (the *"Generate images"*
card). With the router you don't need one: when rabbit is asked to draw, generate or edit an image, the
worker uses **Codex's built-in image generation** and hands the file to OS3, which shows it to you.

- **Generate:** "make an image of a red apple"
- **Edit (image to image):** send rabbit a photo and ask for a change ("make the apple blue")
- It counts toward your normal Codex limit (about 1% of a Plus 5-hour window per image in our tests) and takes
  roughly 30–60 seconds
- If the model makes the image but forgets to hand it over, the router hands it over itself
- Switch it off with `codex_images: false`; with a Claude model as worker, OS3's own image tool is used

**As an image provider.** The router also serves OpenAI's image API: `POST /v1/images/generations` and
`POST /v1/images/edits` (multipart or JSON), with the same API key and the model id `codex-image`. That is the
router's own name: Codex doesn't say which image model it uses. It returns one PNG per request as `b64_json`.
`size` is a wish that goes into the prompt, `quality` has no effect, and masks, `n` above 1, streaming, links and
other output formats get a clear error. At the usage limit, or signed out, the request fails: nothing else makes
the image instead. `codex-image` can't chat.

OS3 also checks whether the model can **see** images before a worker may use screenshots (it asks for the
colours of four bands in a test picture, the *"Understand images"* card if it fails). The router answers that
check with your worker model, so browser and computer use work without an extra provider.

## Several ChatGPT accounts

Open **Accounts** in the app and click **Add account**: you get a link and a short code, and you sign in there with
the other ChatGPT account (on any device, e.g. your phone). The router then:
- uses one account at a time and moves to the next when one is at **95%** or hits its limit
- keeps a conversation on its account as long as it can (switching loses the cache once)
- goes back to your main account as soon as it has room again
- shows each account's 5-hour and weekly limits

> ⚠️ Using more than one ChatGPT account this way may go against OpenAI's terms of use, and OpenAI could limit or
> close the accounts involved. The app asks you to accept that risk before adding an account. You do this at your
> own risk; the developer is not responsible for any limits, suspensions or bans.

Each extra account has its own Codex folder (`~/.codex-os3/accounts/<n>`); **Remove** deletes it again.

## Updates

The router checks for a new release every 30 minutes, runs that release's own tests on your machine, and only
then switches over, without dropping running requests. The previous version is kept.

**Stuck on an old version** (updates failing with `CERTIFICATE_VERIFY_FAILED`)? Some Python installs have no
root certificates; since 0.4.7 the router works around that, but a router older than 0.4.7 needs **one** manual
update, after which it updates itself again:
- **macOS:** double-click *Install Certificates.command* in Applications → Python 3.x, or rerun the install command
- **Windows:** rerun `irm https://raw.githubusercontent.com/Nesbesss/os3-router/main/install.ps1 | iex` in PowerShell

Rerunning the install command always updates to the latest release and keeps your settings and API key.

## The OS3 Router app (macOS)

A small app with your status, limits, models (with an effort slider), the setup wizard, help and problem
reports. It lives in the menu bar and opens a window from Launchpad/Finder. The installer adds it; you can also
download **OS3Router.dmg** from the [latest release](https://github.com/Nesbesss/os3-router/releases/latest) and drag
it to Applications. It's the router's own page (`http://localhost:11435/app`) in a native window, so it updates
together with the router.

**First open:** the app isn't signed with a paid Apple developer account, so macOS says *"OS3 Router" Not Opened*.
Click **Done**, open **System Settings → Privacy & Security**, scroll down and click **Open Anyway** (then your
password). You only do this once; router updates don't replace the app.

## Dashboard, menu bar app, watchdog

`http://localhost:11435/` (local only; from elsewhere it needs the API key):

- **Dashboard:** 5-hour and weekly limits with reset countdowns, tokens per hour, recent requests
- **Setup:** OS3 values with copy buttons, key rotation, checks, and a "connected" indicator
- **Watchdog:** events and actions, plus a manual rabbit-agent restart
- **Tasks & export:** one row per OS3 task and a **log export** (zip with a report, the timeline and
  router fixes, with secrets redacted), meant for bug reports
- **Settings:** model, effort, watchdog, captures, alert webhook, optional Jev key

**Watchdog.** The rabbit-agent's LLM tunnel can die silently: it still says "connected" and still runs
commands, but OS3's model requests never arrive, and every task fails with *"Local LLM device can't be
reached"*. The watchdog detects this from hard evidence (our reply asked OS3 to run tools, the agent ran them
or aborted the task, and no follow-up request came) and restarts the agent **through whatever runs it** (the
rabbit OS3 app's own background service, or the scheduler job of rabbit's install command), so on macOS it keeps
its Accessibility and Screen Recording permissions. It acts at most once per stalled reply
and ignores normal waits (`ask_user`, `wait`, workers). It also warns about usage limits and unstable Codex
connections, and can post alerts to a webhook (e.g. `https://ntfy.sh/<topic>`).

**Jev (optional).** With a [TypeSafe](https://typesafe.ai) key, the watchdog also asks Jev for a second
opinion on the ambiguous case ("is this silence normal?"). Jev receives only timings, tool names and agent log
lines, never your messages or screenshots. Rules stay in charge: Jev can only escalate when it is ≥ 90% sure
*and* the hard signals agree.

## Models

The dashboard's model selector lists exactly what **your** Codex account offers (read from Codex's own
model list), so it may differ per account and changes when OpenAI adds models. Typical options:

| model | Codex's description | good for |
|---|---|---|
| `gpt-6-luna` | Fast and affordable model for easier tasks | **Chat** and **Background**; clean tool calls |
| `gpt-6-sol` | Workhorse model for coding and everyday work | **Workers**: multi-step tasks, computer use |
| `gpt-6-astra` | Frontier intelligence for the most demanding work | hard worker tasks; uses the most of your limit |
| `gpt-5.6-luna` / `gpt-5.6-sol` / `gpt-5.5` | older generations | fallback |
| `claude-sonnet-5-5` | Claude Code · fast and capable | **Chat** and **Workers** |
| `claude-haiku-5-5` | Claude Code · fastest and lightest | **Background** |
| `claude-opus-5-5` | Claude Code · very capable | hard worker tasks; uses more of your limit |
| `claude-fable-5-2` | Claude Code · the most capable | the hardest tasks; uses the most of your limit and isn't in every plan |
| `claude-fable-5-1` / `claude-sonnet-5` / `claude-haiku-4-5` | the previous generation | still selectable |

Each model offers its own **effort** levels (from `low` up to `max` or `ultra`); higher is slower and uses
more of your 5-hour and weekly limits. Suggested starting point: Chat = `gpt-6-luna` medium,
Workers = `gpt-6-sol` medium, Background = `gpt-6-luna` low.

What we measured with computer use (small sample, your mileage may vary): `gpt-6-luna` occasionally
**misreads digits in screenshots** (226295 → 26295), while `gpt-5.6-luna` read them correctly. If a
worker task depends on exact numbers from the screen, double-check them or use a stronger worker model.

In OS3 itself, the model id is only a name: `os3-router` means "whatever the router's settings say". A real
id (e.g. `gpt-6-sol`, or with an effort `gpt-6-sol-high`) also works and decides the model when per-role models
are switched off in the app; then that one model is used for everything. Existing connections with another id
keep working.

**Context window.** Enter `200000` under *advanced* in OS3, even for models that take a million tokens: OS3
fills the room it is given, and a fuller prompt is slower and uses more of your limits. The router also reports
that size itself in `/v1/models` (never more than `max_context`, 200,000 by default; `0` = each model's own
size) for when the field is left empty: OS3 then reads the size "from endpoint", but rabbit doesn't document
which field it looks for, so the router answers under the names the common local servers use.

The logo is an original mark (a terminal prompt whose cursor branches into two routes); os3-router is not
affiliated with or endorsed by OpenAI, Anthropic or rabbit.

## Claude Code

Pick a Claude model for any role under Models. The router then runs the official `claude` CLI
(`claude -p`), unmodified, the way it runs `codex exec`: Claude Code's own tools, MCP servers, hooks, plugins,
memory and settings are switched off for these calls (on Claude Code 2.1 also through its `--safe-mode`), OS3's
tools are passed as a schema, screenshots go in as images, and each task keeps one Claude Code session. The
dashboard shows your Claude 5-hour and weekly limits next to Codex's.

Setup: install Claude Code on the same machine and sign in **in Claude Code itself** (`claude`, then
`/login`). The router never asks for, reads or stores your login; it only starts the `claude` binary.

**Which Claude account.** People with two Claude subscriptions usually keep each one in its own Claude Code
folder (a profile, started with `CLAUDE_CONFIG_DIR=~/.claude-work claude`). The router's background service
would otherwise use the default one. Under **Models → Claude account** the app lists the profiles it finds
(the default `~/.claude` and folders named `~/.claude*`), shows who is signed in to each according to Claude
Code (`claude auth status`), and lets you choose; any other folder can be entered by hand
(`claude_config_dir` in the config). Sessions and limits then belong to that account.

On the terms: Anthropic's [Claude Code legal page](https://code.claude.com/docs/en/legal-and-compliance)
allows an end user to sign in to the unmodified Claude Code binary with their own subscription, including
where another product runs Claude Code, and Anthropic's support assistant said this setup is allowed
(an AI chatbot, not a binding ruling). It also says
subscription limits assume ordinary, individual use and that Anthropic may enforce its restrictions without
notice. OS3 workers doing a lot of computer use are heavy use: keep an eye on the limits and decide for yourself.
The router does not load your `~/.claude/settings.json`; it uses the login you made in Claude Code. Only an
`ANTHROPIC_API_KEY` in the service's environment would switch it to per-token API billing.

## Troubleshooting

| you see | cause and fix |
|---|---|
| OS3: *"The request was rejected (HTTP 403)"* when saving or testing | rabbit's firewall has at times refused endpoints written as `http://localhost…` or `http://127.0.0.1…`. Write the same address as `http://127.1:11435/v1` |
| the setup page says *OS3 still points at the old device* | this computer was connected to OS3 again (agent reinstalled, or the rabbit OS3 app connected it anew) and got a new device id. In OS3 → settings → model & billing → providers, delete the local model and add it again |
| OS3 keeps answering with another model, and the router sees no requests | in OS3 → settings → model & billing → **models**, both tiers (main and background) must have the local model under **key** |
| Claude runs on the wrong account | choose the Claude Code profile under Models → Claude account (see [Claude Code](#claude-code)) |
| a role runs at another effort than the app shows | update to **0.7+**: the app's effort is used unless *Let OS3 decide the effort* is on |
| the installer stops with *"The install stopped during: …"* | run the same command again (safe: it continues where it can). Still stuck: share `~/.codex-os3/install.log` in the Discord or an issue |
| Accounts shows *Signed out* | OpenAI ended that login (for example after a plan change): click **Sign in again** and enter the code. The router uses your other accounts meanwhile |
| OS3: *"The device is offline or the local endpoint is unreachable"* when saving | the router must run on the **device you selected** in OS3 (it must say *online*), and the endpoint must be `http://localhost:11435/v1`, not the Ollama preset's 11434. Check `os3-router doctor` on that machine. |
| OS3: *"This model did not make a tool call"* when saving | make sure the **API key** field holds the router's key and `os3-router doctor` is all ✓ (an outdated Codex CLI is the usual cause), then save again; the check is a live model call, so an occasional retry is normal |
| OS3: *"Local LLM device can't be reached"* during tasks | the rabbit-agent's tunnel died; the watchdog restarts the agent automatically within ~2 min, or use *Restart rabbit-agent* in the dashboard / menu bar |
| *"Codex / Claude usage limit reached — resets at …"* | your plan's 5-hour or weekly limit; the app shows both per subscription. Use lighter models/effort per role, set a fallback model, or move a role to the other subscription |
| OS3 shows an *"Understand images"* card asking for a provider | update to **0.4.8+**: the router then passes OS3's image check itself |
| OS3 shows a *"Generate images"* card asking for a provider | update to **0.4.9+**: images are made with your Codex subscription |
| updates fail with `CERTIFICATE_VERIFY_FAILED` | Python without root certificates; update once by hand (see [Updates](#updates)), 0.4.7+ handles it |
| a worker fails at the end with *"unhashable type: 'dict'"* | a bug in 0.4.10, fixed in **0.4.11** (updates itself) |
| something behaves differently since 0.5 | set `engine` to `exec` in `~/.codex-os3/config.json` to use the 0.4 engine, then report it |
| installer says *run this in Terminal on the Mac itself* | macOS services started over SSH lose their permissions; run it locally |
| dashboard shows *Codex CLI version* ✗ | re-run the install command (it updates the Codex CLI), or `npm i -g @openai/codex@latest` (older CLIs reject the current models) |
| something else | open an issue with `os3-router doctor` output and a log export (dashboard → Tasks & export) |

`os3-router doctor`: `cd ~/.codex-os3/app && python3 -m codex_os3 doctor` (the internal names kept the old name)

## Privacy and security

- **Problem reports are opt-in.** The wizard asks once. If you say yes and a reporting endpoint is configured,
  errors and what Self fix or the router fixed can be sent to the developer's Discord channel: version, OS,
  a random install id and the event, with keys and tokens removed. Never message contents, names or hostnames.
  Switch it off in Settings anytime.


- The router listens on `127.0.0.1` only by default, and `/v1` always needs the API key
- It stores **metadata** (timings, token counts, tool names), not message contents. "Captures"
  (full requests, including screenshots and anything you typed) are **off** by default.
- History is kept for 7 days (configurable)
- Exports redact keys, tokens and password-like strings
- It never starts services from SSH on macOS (processes started that way lose their permissions)

## Commands

```sh
cd ~/.codex-os3/app && python3 -m codex_os3 <command>
  status | doctor | setup-info | key [--rotate] | reload | update | export <task>
```
Uninstall: `bash install.sh --uninstall [--purge]` · Windows: `install.ps1 -Uninstall [-Purge]`

## Maintainers: reports → GitHub issues

`tools/reports_to_issues.py` reads the reports channel with a Discord bot and turns problems into GitHub issues
(label `report`, duplicates become "+1" comments). Run it on your own machine, e.g. from an OS3 scheduled task;
the bot token stays there (`~/.os3-reports/discord_token`), never in this repo. New client code sends
opt-in reports to `https://os3-router-report-intake.vercel.app/api/report`. The separate
[`report-intake`](report-intake/README.md) Vercel Function validates and rate-limits submissions, then forwards
them to the same Discord reports channel. Its webhook is a sensitive Vercel Production environment variable,
never bundled with the client. `CODEX_OS3_REPORT_ENDPOINT` can override the public endpoint for testing;
setting it to an empty string disables reporting. This client change is staged on a feature branch and has
not been released to existing installs. Previously published webhook copies remain valid until separately revoked.

## Development

```sh
python3 -m unittest discover -s tests                     # offline tests (no Codex calls)
CODEX_OS3_HOME=/tmp/x CODEX_OS3_PORT=11499 python3 -m codex_os3 serve &
CODEX_OS3_HOME=/tmp/x CODEX_OS3_PORT=11499 python3 tests/live_smoke.py --reload   # uses real Codex quota
app/macos/build.sh                                        # menu bar app (Xcode 15+)
```
`bench/` runs real computer-use tasks on a Mac through the router (see `bench/README.md`). It is
expensive in Codex quota; never run it in CI.

## Platform status

| | install / service / upgrade / uninstall | with a real rabbit-agent + OS3 |
|---|---|---|
| **macOS** | ✓ launchd, tested on real Macs | ✓ in daily use (Codex); Claude Code tested live |
| **Linux** | ✓ systemd user service and cron fallback (CI + Docker) | not yet |
| **Windows** | ✓ Task Scheduler (CI on Windows Server) | not yet (beta) |

CI runs the full test suite on macOS, Linux and Windows with Python 3.9 and 3.12, against a fake Codex
CLI (no quota), plus end-to-end installer runs on Linux and Windows.

What changed in each version: [CHANGELOG.md](CHANGELOG.md) (the app also shows *What's new* after an update).

MIT license.
