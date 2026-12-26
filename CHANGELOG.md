# Changelog

## 0.7.1 (2026-12-26)
Built on 0.7.0. Fewer chats start over, new Claude sessions share more from the cache, a new Agents page, per-agent model aliases, LAN allowlisting, Claude 5.6 models, OpenAI-compatible image generation/edits, and a Google Antigravity (`agy`) backend. Not released yet: there is no tag or GitHub release, so no router updates to it on its own.

**Google Antigravity (`agy`) backend**
- **Run Gemini and Antigravity models on your Google subscription.** Added `agy_runner.py` supporting `gemini-helium`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-hydrogen`, `agy-claude-opus-5-5`, and `agy-claude-sonnet-5-5` with session continuity (`--conversation`), per-turn token accounting, read-only workspace screenshot inspection, automatic cleanup of ephemeral background sessions, and middle-trimming for oversized fresh prompts.

**OpenAI-compatible Image API**
- **`/v1/images/generations` and `/v1/images/edits`.** Serves OS3's image requests through Codex's image generation (`images.py`), supporting JSON and multipart uploads.

**Per-agent routing, LAN binding, and Claude 5.6**
- **`model_aliases`:** route specific OS3 agent model IDs to their own per-role model/effort overrides while keeping global roles for everything else.
- **`lan_bind` / `allow_from`:** optionally listen on a LAN interface while restricting access to allowed CIDRs.
- **Claude 5.6:** added `claude-sonnet-5-6` and `claude-opus-5-6` to the Claude model catalog.

**Chats keep their session (live on our ai-power router since 15 Dec)**
- **A chat continues when OS3 changes its key.** OS3 rewrites a chat's system message between your turns, and sometimes its first message or the tool list. The router's session key is made from those, so most chat turns started a fresh session in the middle of a conversation and sent the whole conversation again, uncached. A chat or worker step with no session under its key now continues the session whose last reply is its newest answer (by tool-call ids, or a plain answer plus an earlier message both share).
- **Only a changed text counts in the first message.** OS3 changes fields around a chat's first message that the model never sees, and the whole message (297,000 characters in one chat) went to the session again. Now only a change to its text counts, and a small change in a long first message goes in as just its changed lines, like the system message.
- **Every fresh start says why.** The request log names the reason a chat or worker step started a new session (new conversation, new key, history rewritten, dropped after a failure, swept idle, busy, other backend, account switch), with sizes and hashes only, never content.

**New Claude sessions share their start (built and tested, not live yet)**
- **The tool list goes in the system prompt.** A new Claude session now gets the fixed preamble and OS3's tool list as its system prompt instead of in its first message: the same words in the same order, so new sessions read that part from the cache. The text is kept per session and passed unchanged on every resume. Sessions started the old way resume as before, and a tool change in the middle of a session still goes in the change note. Off on Windows and for tool lists over 100 KB. `tools_in_system` set to `false` switches it off.

**Agents page (preview only, not live yet)**
- **See and change your OS3 agents from the router.** The new page at `/agents` lists your OS3 agents (rabbits) and can create, rename, edit, re-model and delete them, through the same routes the rabbit OS3 desktop app uses. It is drawn in the OS3 look.
- **Connect via browser.** The page hands out a small bridge script that you run in your own signed-in OS3 tab, by pasting it in the console or from a bookmark. The OS3 tab does the work and passes the agents to the page. The router never sees, stores or asks for your OS3 cookie or sign-in token. A pairing code and an exact-origin check (only `https://os3.rabbit.tech`) keep other sites out. When the page can't reach the OS3 tab, the bridge talks to the router directly. A tab that sends nothing for 20 s counts as closed.
- **Read-only until you allow changes.** Changes go through only after **Allow changes** is ticked, and that switches off again on every Connect. Deleting an agent asks you to type its name.
- Pasting a sign-in token is still there as a second way to connect. `agents_demo_url` adds demo data for previews.
- Tested against a fake OS3 in Chromium and WebKit, not yet against the real OS3.

## 0.7.0 (2026-12-10)
Brought up to date with OS3 and Claude Code as they are in December 2026.

**rabbit OS3**
- **The setup wizard follows OS3's new settings.** OS3 moved the connection from *api keys* to **settings → model & billing**: a list of *providers* with **add provider**, and a *models* section with the tiers **main** and **background**. The wizard, the help desk, `setup-info` and the README now name those screens, and the wizard draws each OS3 screen with your own values instead of showing screenshots of a layout that no longer exists. New last step: both tiers must use the local model (OS3 only fills in a tier that was still empty).
- **Works when the rabbit OS3 desktop app runs the rabbit-agent.** The app can run the agent as its own background service instead of rabbit's install command. The watchdog, the keep-alive and *Restart rabbit-agent* now restart whichever one is in use, find the agent's status file under either name, and no longer try to restart a computer that OS3 has unlinked (the setup page says to sign in again instead).
- **“OS3 still points at the old device.”** Reinstalling the agent, or the app connecting the computer anew, gives it a new device id, and OS3's Local model keeps the old one: every task then fails with "device can't be reached". The setup page now notices this and says to delete the local model in OS3 and add it again.
- **The effort you set in the app is the one used.** OS3 sends a reasoning effort with every request, also when its own setting is on *default* (it then picks one, usually low). That silently overrode the app: a router with its workers on *xhigh* ran them on *low*. OS3's value now only decides when you switch on **Let OS3 decide the effort** under Models.
- **Endpoint `http://localhost:11435/v1`.** OS3's own presets are written `http://localhost…` now, so the wizard gives that address; `http://127.1:11435/v1` stays one click away for when OS3 answers HTTP 403 on saving.
- **Model id `os3-router`.** A neutral name to type in OS3 ("whatever the router's settings say") instead of a ChatGPT model's name, also for people who only use Claude. Connections that use another id keep working.
- `/v1/models` lists `os3-router` first, answers `/v1/models/<id>`, and reports a context window for every model (at most `max_context`, 200,000 by default) for OS3's "auto-detected" context size.
- The roles are called **Chat**, **Workers** and **Background** everywhere. They were named after OS3's old tier names (*Small*, *Standard*), which OS3 now shows as *background* and *main*.

**Claude Code**
- **Choose which Claude account the router uses.** With two Claude subscriptions on one computer (one Claude Code profile folder each), the router's service ran on the default one. **Models → Claude account** lists the profiles on this computer with who is signed in (asked from Claude Code itself), and you pick one; `claude_config_dir` in the config does the same.
- **Current models:** Claude Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5 (the previous generation stays selectable). Choosing *Claude* in the wizard now uses Haiku 5.5 for Background.
- **Tested with Claude Code 2.1.** Uses its `--safe-mode` when the installed version has it (no CLAUDE.md, plugins, memory or custom agents in the router's calls), reads the end of a turn as JSON instead of matching one spelling of it, and no longer hands a surrounding Claude Code session's environment to the `claude` it starts.
- The setup page and Models show which account Claude Code is signed in with. The address is not part of problem reports.

**Workers use the prompt cache again**
- **A worker's steps continue one session instead of each sending the whole task anew.** OS3's workers now end every request with a message of their own (the state of your computers, as a tool call with an `os3_…` id) and swap it for a new one in the next request. The router took that for an answer from another model and started every step fresh: on a real router 289 worker steps sent 26 million input tokens with 7% of them read from the cache, while chats were at 96%. Those messages no longer count as answers, so a step sends only what is new and the rest comes from the cache.

**Many chats at once**
- **Up to 100 chats, workers and background jobs are answered at the same time.** The router ran three model calls at once and made every other one wait, so with several OS3 chats open, or a team of workers, answers queued behind each other. The number is now a setting, **Settings → Chats at once** (`max_codex`), from 1 to 100; new installs start at 8. A change counts from the next request on, also for the ones already waiting, without a restart.
- **Free memory decides how many really start.** With Claude every call is a Claude Code process of about 250 MB. Beyond the first three, a new one starts only while `min_free_mb` (600 MB) stays free, counting the processes that have just started and haven't grown yet; the others wait for one to finish (shown under Activity). A hundred chats arriving together no longer push the computer into swapping or get other programs killed. `0` switches this off. (Linux and macOS; Windows only counts.)
- The service raises its open-file limit itself (launchd gives 256, a hundred calls need about 800) and accepts 256 connections arriving in the same moment instead of 5.

**Also in this release** (fixed since 0.6.7, not released before)
- The shared Codex no longer runs out of files on macOS ("Too many open files"), and a request that hits it is retried on a fresh Codex.
- OS3's effort "none" can no longer end up in a Claude model's name.
- Updates: short network failures are retried quietly instead of being reported; Windows downloads survive an unreachable certificate-revocation server; a standalone Codex can be updated from the router without npm; restarting the rabbit-agent waits 120 s for it to reconnect.

## 0.6.7 (2026-10-03)
- **A streamed answer is kept once its text has been sent.** The router no longer starts silent correction calls after beginning an answer, which could leave OS3 waiting for more output and later replace the answer with different text or tool calls. Replies that have not been streamed still receive their validation and corrections.
- **“This doesn't mean the service is unavailable” no longer triggers an availability correction.** Actual unavailability assertions elsewhere in the same reply are still checked.

## 0.6.6 (2026-10-03)
- **Blank model answers are corrected before being sent to OS3.** An empty final reply gets up to two correction attempts in the same conversation. Empty tool-call content remains valid. Whitespace-only answers are held back from streaming, and exhausted corrections are recorded as a model error rather than a successful empty reply.
- **Disconnected-agent recovery uses the status transition time.** Rabbit heartbeat writes no longer reset the watchdog's disconnected timer. A handled model reply cannot suppress recovery from a later stopped or disconnected agent, and a failed restart remains retryable after the cooldown.
- These fixes do not repair Rabbit-agent's separately reproduced tunnel frame-buffering and socket-cleanup defects. A connected control channel and local router health check still do not establish that the cloud model route works.

## 0.6.5 (2026-10-01)
- **Windows updates have their own taskbar window.** Downloading, testing, installing and restarting stay visible while the router reloads. The taskbar shows activity during installation and an error state if the update fails. The window keeps the final result until you close it; closing it does not cancel the update. Reopen it from the tray's Update progress item.
- **An update is complete only after the updated router answers its health check.** Failed file replacement restores the previous files. Failed startup attempts restore the previous version before Windows starts a fallback worker. Failures remain visible in Settings and the update window, with a retry option.
- **Windows installation checks the replacement worker and version**, rather than accepting a reply from the old router, and respects the saved port during upgrades. Startup readiness no longer waits for optional Codex status checks. Shortcut and tray refresh errors are recorded and retried; manual updates refresh them even with automatic updates off.
- Startup rollback requires a supervisor running this version; worker reloads alone keep an older supervisor loaded. These checks improve specific failure paths, but do not guarantee every Windows configuration or recover the affected four-hour update incident without its diagnostics.

## 0.6.4 (2026-10-01)
- **Streams open promptly for chats and workers.** The router sends the initial assistant chunk before waiting for the model. Worker final answers can stream as they are written; tool calls still wait for validation.
- **Stalled HTTP transfers stop holding connections.** Uploads and response writes have a 30-second idle timeout. Failed response writes are recorded as delivery failures, and a dropped stream cancels the model without retrying it. Completed writes have a separate delivery event.
- **Recovery recognizes rabbit-agent 0.1.15 logs.** The watchdog reads command completion and task-abort events from the new guardian component. It can also recover a quiet task after an explicit tunnel session failure, while ignoring old process logs and failures followed by a replacement tunnel.

## 0.6.3 (2026-10-01)
- **ChatGPT requests keep working if the Codex app moves.** When a saved Codex path disappears, the router looks for a working CLI, including the copy inside ChatGPT.app. Valid custom paths stay in use. The dashboard and health checks now show when Codex is missing or cannot start.

## 0.6.2 (2026-09-30)
- **Protect saved logins from router tests.** Tests refuse to run against an already-loaded live router home. Update validation also uses separate temporary router and Codex homes, preventing test fixtures from emptying account 2's saved login or writing fake sign-out events to the live database.
- **Remove any account from the router.** Removal has an inline confirmation that works in the macOS app. Removing the main account disconnects it from the router while keeping the shared Codex login; it can be restored later. Removed accounts no longer leave limits behind when their number is reused.
- **Clearer authentication errors.** The app explains that a login may be missing or invalid, without claiming OpenAI deliberately signed the account out.

## 0.6.1 (2026-09-30)
- Regular and image tasks now share one Codex process per account, removing competing refresh-token caches that can contribute to repeated sign-outs. Image generation is configured per thread.

## 0.6.0 (2026-09-29)
A faster router. We measured a real router first (5,000+ requests) to see where the waiting is, and fixed what showed up.
- **Answers start appearing about 3 seconds sooner.** A chat answer is now shown while it is still being written, not after it is finished. In our test with a 150-word answer the first words came after 4.4 s instead of 7.7 s. This is for ChatGPT (Codex) on Mac and Linux; replies that are actions, not text, arrive whole as before. You can turn it off in **Settings**.
- **Follow-up messages carry on where they left off, far more often.** On the real router, 6 in 10 follow-ups started the whole conversation over: 11 s instead of 8 s, and about 50% more of your ChatGPT limit used. The router now finds its own last reply in OS3's next message even when OS3 has changed older messages, and carries on from there.
- **Chat never waits behind background work.** OS3's memory and review calls can take a while; they can no longer take the last free place. On the real router a chat reply took 16 s instead of 10 s while three other calls were running.
- **Models tells you when your Codex is too old for a new model.** New models (GPT-6.1 Sol, launched today, needs a newer Codex than 0.155) can be refused with a message that sounds like "your plan doesn't include it" when the real problem is an old Codex. The Models page now shows "A newer Codex is available" with an **Update Codex** button.
- **A Speed card on Home** shows how quickly chat replies come, how long until the first words appear, and how many follow-ups carry on, against the week before, from what your own router recorded.

## 0.5.14 (2026-09-29)
- **Setup asks which AI you use: ChatGPT, Claude, or both.** The setup guide used to check only Codex, so someone who only has Claude was stuck on a red step, and nobody could pick Claude there. There is now a first question. It shows what it found on your computer, and after you choose, the guide checks only that one:
  - **ChatGPT (Codex):** as before.
  - **Claude:** Sonnet for chat and workers, Haiku for the background calls that run often. No Codex needed on the computer.
  - **Both:** one is used, and the other takes over when it runs out of its limit.
  Picking again later changes only what needs changing: models you chose yourself stay. You can still change everything under **Models**.
- **The installers no longer stop when Codex isn't signed in.** If you only use Claude you can cancel the ChatGPT sign-in; the installer continues with a note, and the setup guide checks what you actually use.

## 0.5.13 (2026-09-28)
- **The router no longer restarts a healthy rabbit-agent after OS3's housekeeping calls.** After OS3 saves facts, memory or file notes it never calls the router back, and the router used to read that silence as a dead connection. On a real Mac this caused most of the "connection likely dead" and "no follow-up" warnings, and each false alarm restarted the agent, which sometimes came back disconnected. Silence after those calls is now normal; a real task that goes quiet is still watched.
- **Updating Codex no longer fails again and again.** If updating the Codex CLI fails (a broken npm, no permission), the router now waits 6 hours before trying again instead of every 30 minutes, and runs the update from its own folder, which fixes the "uv_cwd ENOENT" failure seen after an installer replaced the folder it was started in.
- **Claude models show up for people who use Claude through the Claude desktop app or the VS Code / Cursor extension.** Those programs carry their own copy of Claude Code and don't create a `claude` command, so the router found nothing. It now finds and uses that copy (the newest one), with the same login you already have.
- **A dropped connection during an update check isn't shown as a problem.** Wi-Fi hiccups and sleeping laptops filled "Problems" with "update check failed"; those now only appear in the activity log. Failed downloads and failed tests still show as problems.

## 0.5.12 (2026-09-28)
- **A router that can't start no longer restarts every 2 seconds for ever.** If the router keeps crashing right after it starts (for example another program took its port), it now waits longer between tries (up to a minute) and writes one problem entry per try for the first few, instead of filling the log and the activity list.
- **A slow start for one ChatGPT account no longer holds up the others.** With several accounts, starting Codex for one used to block requests for all of them until it finished.
- **A Codex that fails to start is no longer left running in the background.**
- **The "limit at 90%" warning names the account** when you have several ChatGPT accounts ("ChatGPT account 2 5-hour limit at 95%"), not just "ChatGPT".

## 0.5.11 (2026-09-28)
- **Security: a website can no longer read your router's key or change its settings.** A web page could make your browser talk to the router as if it were on your own computer (DNS rebinding) and read the API key from the dashboard. The router now only answers the dashboard to requests addressed to `localhost`, `127.0.0.1` or `::1`. Nothing changes for the app or for OS3. If you use the dashboard from another computer, that still works with your key as before. **Please update.**
- **The installer puts the latest release on your computer, not the newest unfinished code.** New installs (macOS, Windows, Linux) now get the same tested version updates give you.
- **Installing again over a running router can't leave you without one.** The installer keeps the previous version until the new one answers, and puts it back if the new one doesn't start. On Windows it also no longer tries to delete the folder the running router is using.
- **The installer checks the port by trying it.** Other programs, and ports Windows keeps for itself, no longer stop the router from starting: it takes the next free port.
- **After installing, the installer asks the running router what it sees**, not its own window: is Codex found and signed in, is Claude Code available, and (when you're watching) a real test request. If something is wrong it says what, instead of "installed".
- **Windows: a failed install no longer closes the window with the message in it,** any error (not only the ones the installer expected) gets the friendly explanation, and if Windows won't let you create the scheduled task (some company PCs), the router starts from your Windows startup list instead.
- **macOS: the installer prefers Homebrew's or the system's Python** over whatever `python3` your shell has (conda, pyenv), which the background service depends on for good.
- **Several ChatGPT accounts: the model list now shows every account's models.** With a Free account and a Plus account, the list used to show only the first account's models, so what Plus adds (like the bigger models) never appeared. It now shows all of them, marks the ones only some accounts have (for example "GPT-6-Sol (account 2 only)"), and sends a request to an account whose plan includes the model, instead of giving the Free account a model it refuses and switching to a smaller one. An account that hasn't handled a request yet is asked for its models once.
- **Failed installs write what a person helping needs** (versions, where Python, Codex and Claude were found, the router's own checks, the end of its log) to `install.log`. Nothing is sent anywhere.

## 0.5.10 (2026-09-28)
- **Claude Code signed out is now said plainly.** Before, a Claude Code that was signed out (or whose login had expired) gave a raw error, or the wrong message about Codex. The router now tells you to run `claude`, then `/login`, and a fallback model takes over meanwhile if you set one.
- **A Claude model that can't run no longer breaks a role.** If a role (or its fallback) uses a Claude model but Claude Code isn't installed or can't be found, the router uses your default ChatGPT model instead of failing every request.
- **A model Claude Code doesn't know or you can't use** (Claude Code too old, or not in your plan) now shows the "not in your plan, pick another model" message instead of a raw error.
- **Switching between ChatGPT and Claude in the middle of a task no longer wastes a call.** A task that moved to the other one (a fallback, or you changed the model) used to try to continue the other's conversation, fail, and retry; it now starts fresh straight away.
- **A second ChatGPT account on a smaller plan.** When the first account hit its limit and the next account's plan lacked the model (Free has only the small ones), the request failed; it now runs on a model that account has.
- **Faster requests.** The Claude lookup added in 0.5.9 could start a shell during a request; it no longer does, and an odd effort value in the settings no longer breaks a request.

## 0.5.9 (2026-09-28)
- **Claude models no longer go missing when Claude Code is installed in an unusual place.** If the router can't find Claude Code in its usual folders, it now asks your own shell where `claude` is. That covers installs through nvm, fnm, volta or asdf, and a `claude` that is only an alias.
- **You can point the router at Claude Code yourself.** When no Claude models are listed, **Models** now shows a box: run `which claude` in Terminal, paste the path, and the Claude models appear right away.
- **A new Codex install, or a second ChatGPT account, no longer hides the Claude models.** Until Codex had run once, the model list skipped Claude.

## 0.5.8 (2026-09-28)
- **Claude Sonnet 5.5.** Anthropic's new Sonnet (released today) is in the model list for every role, through your Claude subscription with Claude Code: faster than Sonnet 5 and lighter on your limits. Pick it under **Models**.

## 0.5.7 (2026-09-28)
- **Claude models show up again on Macs.** The router only looked for Claude Code in the service's own PATH, which doesn't include `~/.local/bin`, where Claude Code's installer puts it, so many people only saw GPT models under Models. It now also finds Claude Code there (and in its other usual folders), even when it was installed after the router.
- **The app no longer gets stuck on "localhost refused to connect" (Windows).** When switching to a new version failed on Windows, the router could end up with nothing listening while it looked like it was running. It now starts a fresh copy instead, and it checks itself: a router that stops answering is restarted within about a minute.

## 0.5.6 (2026-09-28)
- **Help explains a read-only Codex state database.** If Codex cannot write its state, Find the problem now points to the folder permissions to check instead of repeating the raw SQLite error.
- **Setup separates a saved connected status from a running node.** When the saved status says connected but its process cannot be verified, Setup explains the mismatch without offering a restart.

## 0.5.5 (2026-09-28)
- **Fix for "The request was rejected (HTTP 403)" in OS3's new *models and connections* screen.** rabbit's firewall blocks saving a connection whose endpoint is `http://localhost…` or `http://127.0.0.1…`. The router now tells you to use `http://127.1:11435/v1`: the same address, written in a way the firewall lets through. Already set up and working? Nothing to change. Getting the 403? Replace the endpoint with the new one and save again.

## 0.5.4 (2026-09-28)
- **The installer works on Linux machines without systemd or cron** (containers, WSL, minimal installs): the router starts right away and again at every login, instead of stopping with "could not write your crontab".
- **Never two routers at once.** A keep-alive can no longer start a second copy next to a running router (on cron machines one could be added every 2 minutes).

## 0.5.3 (2026-09-28)
- **Pick which account is used first.** Accounts has a *Use first* button: put your account with a 5-hour window first and keep another as the leftover. The router moves to the next account when the first is almost out, and goes back once it resets.
- **Signed-out accounts are handled.** When OpenAI ends a login (for example after a plan change), the account shows *Signed out* with a *Sign in again* button (main too), requests move to your other accounts, and you get a notification instead of errors.
- **The plan shown is the real one.** It now comes from OpenAI's live usage data, so a changed plan shows right away instead of days later.
- **A much friendlier installer.** No Node.js or Python needed anymore (it gets them itself), sign-in works without a browser (a link and a code), numbered steps with progress, a free port is picked if 11435 is taken, and if something fails it tells you which step and what to do. Everything is saved to `~/.codex-os3/install.log`.

## 0.5.2 (2026-09-28)
- **Codex Max plan:** only the windows your plan has are shown. Max has a weekly limit and no 5-hour one, so you now see one weekly ring instead of an empty 5-hour ring. Rings, warnings and `codex-os3 status` are labelled 5-hour / daily / weekly / monthly.
- **Codex Free plan:** when a model isn't included in your plan, the router runs the request on one that is (e.g. gpt-6-sol → gpt-6-luna) instead of replying "not included". It remembers this per account for a day, so an upgraded plan gets its models back by itself.

## 0.5.1 (2026-09-28)
- **Update checks keep working when GitHub's API rate limit is reached.** The router uses GitHub's public latest-release link to find the newest version, so automatic and manual update checks can continue without waiting for the API quota to reset. The fallback also works when Python cannot verify website certificates and must use the system's curl tool.

## 0.5.0 (2026-09-28)
The biggest update yet.
- **Up to 3× faster:** one Codex now stays running instead of starting for every message. Follow-up replies take
  about 2 seconds, browser steps are quicker too. (macOS and Linux; Windows keeps the old engine for now.
  Setting: `engine`, `auto` by default.)
- **Your limits last much longer:** your main chat keeps its conversation between messages instead of starting
  over, so almost everything is reused from the cache (92% instead of about 50% on real use). Browser tasks
  also read less per step.
- **Two ChatGPT accounts (or more):** add another account under *Accounts* in the app (you sign in with a link
  and a code). When one is almost out, the router moves on to the next by itself, and back when the first resets.
  Using several accounts may go against OpenAI's terms: the app asks you to accept that risk first.
- **Hangs are caught sooner:** a stalled model call is retried after a few minutes instead of blocking a task.
- **When OS3 rejects a browser result** as unconfirmed, the worker takes a fresh look and reports again instead of
  giving up.
- **Token counts on the dashboard are correct** for tasks with several steps (they were shown as running totals).
- **Mac: keep running with the lid closed** (Settings). macOS asks for your password once to switch it on or off.
- A new *What's new* screen for this release 🎉

## 0.4.15 (2026-09-28)
- **Check and retry router updates from Settings.** Find new updates checks GitHub right away. When a newer release is available, Install update now asks the router to test and install it, even if automatic updates are turned off or the last attempt failed. Settings shows whether the update is waiting, installing, failed, or running on the new version. Installer-made Mac, Windows, and Linux installs support this; a source checkout still updates with git.

## 0.4.14 (2026-09-29)
- **Keep OS3 running while the computer is idle.** Turn on Prevent idle sleep in the app's Settings, the Mac menu bar, or the Windows tray. It is off by default. The screen may still turn off; choosing Sleep or closing a laptop lid still pauses OS3.

## 0.4.13 (2026-09-29)
- **Restart confirmation works reliably.** Refreshing the Activity page no longer makes one Restart click open multiple confirmation dialogs.

## 0.4.12 (2026-09-29)
- **More reliable updates on Windows.** A router timeout test now allows extra time for Windows to close processes, so a successful update is less likely to be rejected as a test failure.

## 0.4.11 (2026-09-27)
- **Fix for 0.4.10:** workers could fail at the very end with "unhashable type: 'dict'" when they reported their
  result files. OS3 describes each file as an object (node, path, deliver to user); the router now reads and writes
  that format, and handing over generated images can never fail a task anymore.

## 0.4.10 (2026-09-27)
- **Generated images always reach you.** If the model makes an image but forgets to hand it to OS3, the router now
  hands it over itself. Editing images works too: send rabbit a photo and ask for a change.

## 0.4.9 (2026-09-27)
- **Image generation with your ChatGPT subscription.** When you ask rabbit for an image, the worker now creates it
  with Codex's own image generation (it counts toward your normal Codex limit) and hands the file to OS3, instead
  of OS3 asking you to connect a paid image provider ("Generate images" card). Turn it off with `codex_images: false`.
  With Claude as the model, OS3's own image tool is still used.

## 0.4.8 (2026-09-27)
- **Computer use and browser tasks work again with OS3's newest version.** OS3 now checks whether the model can
  read images (it asks for four colour bands) before a worker may look at screenshots. The small background model
  often misread that check, and OS3 then asked you to connect a paid image provider. Background calls that
  contain an image now run on your worker model (Standard), which passes the check.

## 0.4.7 (2026-09-27)
- **Automatic updates work again on Macs and PCs where they failed with `CERTIFICATE_VERIFY_FAILED`.** Some Python
  installs have no root certificates (the python.org Python on macOS until "Install Certificates" is run; on Windows,
  Python only sees certificates Windows already downloaded). The router now uses macOS's own certificates when
  Python has none, and downloads updates with the system's `curl` if Python's download still fails on a certificate.
- **Stuck on an older version?** Update once by hand, after that it updates itself again. Mac: double-click
  "Install Certificates.command" in Applications → Python 3.x, or rerun the install command. Windows: rerun
  `irm https://raw.githubusercontent.com/Nesbesss/os3-router/main/install.ps1 | iex` in PowerShell.

## 0.4.6 (2026-09-27)
- **Workers give up less on web pages:** when a page's text can't be read (Excel, Word or Google Docs online,
  apps that draw their content), workers now look at the screen and click through like a person, for
  example the right sheet tab of a spreadsheet, instead of endlessly reading page code
- If a worker says it "couldn't find" something after browsing, it first takes one more careful look
  (other tabs and sections, the newest screenshot, the page's own search)

## 0.4.5 (2026-09-27)
- **Background tasks in OS3:** long memory updates (like saving what OS3 learned about you) no longer get stopped halfway as "hung". The router now gives these background calls up to 5 minutes of quiet time while the answer is being written, instead of 90 seconds. Chats and normal tasks still get the fast check.

## 0.4.4 (2026-09-27)
- **Windows:** no more empty windows popping up about every 30 seconds while the OS3 Router app or dashboard is open. The router's Codex and Claude Code sign-in checks now run in the background without opening a window, so they no longer interrupt your typing.

## 0.4.3 (2026-09-27)
- **Windows tray icon:** starts 20 seconds after sign-in and retries if startup fails. Startup errors are saved to a log, and setup continues if the icon cannot start immediately.

## 0.4.2 (2026-09-27)
- **Windows installer:** signing in with ChatGPT no longer makes the installer stop at the Codex login check.

## 0.4.1 (2026-09-26)
- **The OS3 Router app on Windows and Linux:** its own window (no address bar), with the same screens as on Mac.
  Windows: Start menu → OS3 Router, or double-click the tray icon. Linux: OS3 Router in your app menu

## 0.4.0 (2026-09-26)
- **The OS3 Router app:** a calm, simple app with your status, your limits as rings, the models per role with
  an effort slider and a fallback, the setup wizard, help and problem reports. On macOS it opens as its own
  window (from Launchpad or the menu bar icon); anywhere else at `http://localhost:11435/app`
- **Mac:** the app now also comes as a DMG. The first time, macOS asks you to approve it once:
  System Settings → Privacy & Security → Open Anyway. Updates of the router don't ask again
- Smoother look: pages fade in, rings fill up, light and dark mode follow your system

## 0.3.4 (2026-09-26)
- Windows: Codex requests now start without opening a flashing Terminal window.

## 0.3.3 (2026-09-26)
- If you opt in to problem reports, they now go through a protected public endpoint instead of a Discord webhook in the app. You can change the endpoint or turn reporting off.
- The previously exposed webhook still needs to be revoked separately.

## 0.3.2 (2026-09-26)
- Problem reports are now off until the developer configures a webhook, so the app no longer ships with an exposed webhook.

## 0.3.1 (2026-09-25)
- **Report a problem:** a button in the dashboard (and under Get help) to tell the developer what went wrong,
  with the router's diagnostics if you like. Anonymous: no OS3 messages, names or keys

## 0.3.0 (2026-09-25)
- **New setup wizard:** step by step, with screenshots of every OS3 screen, Copy buttons, live checks and a
  clear message when something is wrong (e.g. an old connection or the wrong port). Opens by itself until
  you're connected
- **Test my setup:** one click sends OS3's own connection test and a worker tool call through the router, so
  you know it works before you touch OS3
- **Get help (Self fix):** describe the problem; the router looks at its own diagnostics, explains the
  cause and offers fixes you approve with one click
- **Fallback at the usage limit:** pick a fallback model per role (e.g. Claude Sonnet when Codex is out);
  OS3 keeps working and switches back after the reset
- **Codex updates itself** when it's too old for the current models
- **Heads-up at 90%:** a notification when a subscription's 5-hour or weekly limit passes 90%
- **Keep-alive for your other OS3 machines:** `install.sh --node-only` keeps their rabbit-agent connected
  (e.g. after sleep). The router itself now also restarts an agent that stays disconnected
- **Redesigned dashboard:** one card per subscription, the models in use, readable activity; Watchdog and
  Tasks are now one Activity tab
- Optional, anonymous problem reports to the developer (you're asked once; no messages, names or keys)

## 0.2.6 (2026-09-25)
- **This screen:** after every update you see what's new, once, in the dashboard, the menu bar app (Mac)
  or the tray icon (Windows). Continue hides it everywhere
- **Everything updates itself:** the router checks for a new version every 30 minutes, tests it on your
  machine first and switches over without interrupting OS3; the menu bar app and tray icon now come along too

## 0.2.5 (2026-09-25)
- **Windows:** fixed the "[WinError 193] %1 is not a valid Win32 application" error; no more editing
  config.json by hand. Thanks to the tester who reported it

## 0.2.4 (2026-09-25)
- Checks for updates every 30 minutes (was every 6 hours)

## 0.2.3 (2026-09-25)
- **OS3's reasoning sliders now count:** the effort you set in OS3 (Small / Standard) is the one used.
  Background keeps the effort from the dashboard, because OS3 has no slider for it
- Fewer "tool not available" hiccups: when OS3 requires a specific tool (like saving a memory), the model
  is now told so
- The Setup page shows which models are actually used; the model id you entered in OS3 is only a label,
  keep it as is
- No more false "Codex CLI version ✗" on the Setup page

## 0.2.2 (2026-09-25)
- **Automatic updates:** checks GitHub every 6 h; a new release is installed only after its own test suite
  passes on your machine, the previous version is kept in `app.prev`, and the switch is zero-downtime.
  Off in Settings; `update` checks right away
- Linux: a reload no longer resets a connection that was waiting in the old worker's queue

## 0.2.1 (2026-09-25)
- Watchdog no longer restarts the rabbit-agent while OS3 is still reaching the router (a request running,
  cancelled or failed after our reply counts as a sign of life); seen in a tester's log
- Hang detection gives high/xhigh efforts more time to think (180 s / 300 s instead of 90 s) instead of
  killing a run that is still working and starting over

## 0.2.0 (2026-09-25)
- Renamed to **os3-router** (was codex-os3); internal names, paths and services are unchanged, so upgrades
  need nothing
- **Claude Code backend:** any role can use a Claude model (`claude-sonnet-5`, `claude-opus-5-5`, …) through
  the official `claude` CLI and your own Claude Code login; mix it with Codex per role
- Dashboard shows the 5-hour and weekly limits per subscription; `doctor` checks Claude Code when a role uses it
- Token card follows the chart's range (it was empty right after midnight)
- Tested live on a Mac with Claude Pro: OS3's connection test, main chat, workers, background calls and computer
  use with Sonnet 5 and Opus 5.5, and mixed Codex + Claude per role
- Clear message in OS3 when a model isn't part of your plan (e.g. Fable 5.1 on Claude Pro)

## 0.1.1 (2026-09-24)
- Per-role models: **Small** (main chat), **Standard** (workers), **Background** (memory/review), chosen in the
  dashboard from the models your Codex account offers; token use per role
- Only passes `--disable` flags the installed Codex knows; the installer updates a too-old Codex CLI
- Fixed OS3's connection test failing now and then (the model thought OS3's tools were unavailable)
- Watchdog runs inside the worker, so upgrades update it
- Windows installer fixes found by CI (Python detection, console encoding, tray app port)
- App icon

## 0.1.0 (2026-09-24)
First public version, grown from a live prototype used with rabbit OS3.

- OpenAI-compatible router over `codex exec`: chat, streaming, tool calling with several calls per turn
- Computer use: screenshots passed as images (newest 2), one persistent Codex session per OS3 task
- Tool-call repair and validation (JSON escapes, node ids, dlam scripts, OS3 schemas, `act.py` arguments)
- Self-checks: false "unavailable" answers, unverified "done" after computer use, screenshot loops
- Hang detection (90 s without activity), readable usage-limit replies with the reset time
- Supervisor with zero-downtime reloads; the worker exits if the supervisor is killed
- Watchdog: detects a silently dead rabbit-agent LLM tunnel and restarts the agent through its own
  scheduler; optional TypeSafe Jev second opinion; webhook alerts
- Local dashboard: limits, tokens, requests, setup with copy buttons, watchdog events, per-task log export
  (redacted), settings; remote access via `/login?key=`
- Installers: macOS (launchd), Linux (systemd user service or cron), Windows (Task Scheduler, beta)
- macOS menu bar app, Windows tray icon (beta)
