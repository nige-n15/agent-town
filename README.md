# Agent Town

A terminal monitor for your Claude Code sessions. Each session is a little paper-cut-out kid
standing on a snowy street; click one to jump straight to it.

```
agent-town              # run it (any truecolor terminal with mouse support; made for Warp)
agent-town --demo       # a street of made-up agents, to see every mood
agent-town --list       # print what it found and exit
```

No dependencies: Linux or macOS, and the Python 3.9+ standard library. (The optional picture
mode, sexymod, needs Pillow: see [On a Mac](#on-a-mac) or `sudo apt install python3-pil`.)

## Install (on each computer)

Clone this repo (or copy `agent-town-<version>.tar.gz` over and unpack it), then run its
installer:

```
git clone https://github.com/nige-n15/agent-town.git
./agent-town/install.sh
```

That puts the app in `~/.local/share/agent-town`, the `agent-town` command in `~/.local/bin`, and
the status hook in `~/.claude/settings.json` (merged in; your other settings are kept, and the
original is saved once as `settings.json.before-agent-town`). Run a newer package's `install.sh`
to upgrade. `install.sh --no-hooks` skips the hook. To remove everything:
`~/.local/share/agent-town/uninstall.sh`.

To build the package from this folder: `./make-dist.sh` (writes `dist/agent-town-<version>.tar.gz`).

### On a Mac

The same steps work on macOS, with a few differences:

- **Python:** macOS's own `python3` (3.9, from `xcode-select --install`) is enough, and so is
  Homebrew's.
- **PATH:** `~/.local/bin` isn't on a Mac's PATH by default. The installer tells you the line to
  add to `~/.zshrc`.
- **sexymod:** `python3 -m pip install --user pillow`, or `brew install pillow` if you use
  Homebrew's Python.
- **Finding sessions:** there's no `/proc`, so Agent Town asks `ps`. It learns which Warp tab a
  session is in from the status hook, so keep the hook installed. A session that was already
  running when you installed it gets linked to its tab after its next prompt or tool call.
- **Fallbacks:** if Warp's tab link is missing, Agent Town looks in Warp's state DB under
  `~/Library/Group Containers/`. macOS may ask whether your terminal can access another app's
  data. As a last resort it presses `Cmd+<n>`, which only works after you give Warp
  Accessibility permission (System Settings > Privacy & Security > Accessibility).
- `--resume-in gnome-terminal` is Linux-only; on a Mac ended sessions always resume in Warp.

## What the kids are doing

| Kid                         | Status    | Meaning                                         |
|-----------------------------|-----------|-------------------------------------------------|
| talking, bobbing, bubble    | working   | Claude is busy; the bubble shows the current tool |
| waving, wide eyes, red bubble | needs you | waiting on a permission prompt, a question or a plan review (needs the hook) |
| blinking, glancing around   | idle      | finished its turn, ready for a new prompt       |
| grey, eyes closed, `zZ`     | asleep    | the process has ended (kept for `--hours`, default 12) |

Every session always gets the same kid (derived from its session id).

## Pictures instead of kids (sexymod)

Show each agent as a picture you choose (whoever you like looking at), drawn as a paper
cut-out standing in the snow. Press `m` in the monitor to flip between pictures and kids at
any time.

```
agent-town sexymod add ~/Pictures/one.jpg ~/Pictures/two.png   # copy pictures in
agent-town sexymod add fave.jpg --as rust-sandbox               # pin one to a project
agent-town sexymod                                              # folder, pictures, settings
agent-town sexymod on                                           # start with pictures from now on
agent-town sexymod off                                          # back to the kids by default
agent-town sexymod folder ~/Pictures/agents                     # use your own folder instead
agent-town --sexymod / --kids                                   # either one, just for this run
```

- Pictures live in `~/.config/agent-town/sexymod/` (or the folder you set). Drop files in
  there directly if you like: jpg, png, webp, gif or bmp. New ones are picked up within seconds.
- A picture named after a project folder or session name (`rust-sandbox.jpg`) always goes to
  that agent. Everyone else gets a picture of their own from the rest, dealt at random each
  run (repeats only when there are more agents than pictures). Press `s` to deal again.
- Select an agent and press `i` (or `I`) for its next (or previous) picture; that choice is
  remembered for the session. `+` and `-` change the picture size (S, M, L, XL).
- Photos are cropped to fill the frame, keeping the upper middle. A PNG with a transparent
  background is drawn as a cut-out of just the figure.
- In terminals that can show images (Warp, kitty, Ghostty, WezTerm) the pictures are drawn
  at full resolution; anywhere else they're made of coloured blocks. `AGENT_TOWN_IMAGES=0`
  forces the blocks.
- Moods still show: working agents bob, an agent that needs you flashes red with a beating
  heart, the selected one gets a gold frame and a heart, ended ones go grey.
- Pictures are only read locally and never leave the computer. Uninstalling leaves
  `~/.config/agent-town` alone.

## Clicking

| Session                          | Left click / Enter                                   | Right click / `r`                 |
|----------------------------------|------------------------------------------------------|-----------------------------------|
| running in a Warp tab            | focuses that exact tab and pane                      | —                                 |
| running in the Claude desktop app | opens it in the app (`claude://code/continue?...`)  | —                                 |
| ended                            | desktop sessions reopen in the app; CLI ones resume in a new Warp tab | `claude --resume <id>` in a new Warp tab |

Keys: arrows / `hjkl` select, `Enter` open, `r` resume, `e` show/hide asleep, `m` pictures/kids,
`i`/`I` next/previous picture, `s` shuffle pictures, `+`/`-` picture size, `?` help, `q` quit.
Mouse wheel scrolls when there are more agents than fit.

## How it finds things

- **Sessions:** `~/.claude/sessions/<pid>.json` (live registry: name, status, folder) plus
  transcripts in `~/.claude/projects/*/*.jsonl` (title, last prompt, current tool). Liveness is
  checked against `/proc` on Linux and `ps` on a Mac. Everything is read-only.
- **Which Warp tab:** every Warp pane exports `WARP_FOCUS_URL=warp://session/<pane id>`, and
  `claude` and its hooks inherit it. The status hook notes it for each session (and Agent Town
  can also read it from the process itself), then opens the link, which makes Warp raise the
  window and focus that pane. If it's missing, it looks the pane up by folder in Warp's state DB
  (`~/.local/state/warp-terminal/warp.sqlite`; on a Mac under `~/Library/Group Containers/`). As a
  last resort it presses the tab's `Ctrl+<n>` shortcut (`Cmd+<n>` on a Mac; `--focus keys`).
- **Resuming in Warp:** writes a Warp Tab Config to
  `~/.local/share/warp-terminal/tab_configs/agent_town_resume.toml` (`~/.warp/tab_configs/` on a
  Mac) and opens
  `warp://tab_config/agent_town_resume`. It shows up in Warp's `+` menu as
  "Agent Town: resume session" and is overwritten on each resume. Use `--resume-in gnome-terminal`
  to resume elsewhere (Linux only).

- **Needs you:** a Claude Code hook (`agenttown/hook.py`, added by `install.sh` or
  `agent-town --install-hooks`) runs on permission prompts, questions, tool results, prompt
  submit and stop, and writes one small file per session to `~/.local/state/agent-town/status/`.
  It prints nothing and always exits 0, so it can't block Claude; the per-tool one runs in the
  background. Claude Code has no "approved" event, so when you approve a command the monitor
  notices the command starting (a new `shell-snapshots` shell under the session's process) and
  shows the kid working again; other approved tools flip back when they finish.
  Sessions started before the hook was added don't report until they're restarted.
  Remove it with `agent-town --uninstall-hooks`.

## Options

```
--hours N            keep ended sessions visible for N hours (default 12)
--hide-ended         start with asleep agents hidden
--sexymod / --kids   pictures or kids for this run (default: agent-town sexymod on|off)
--fps N              animation speed (default 6; lower it if the terminal feels busy)
--focus auto|url|keys
--resume-in warp|gnome-terminal
--dry-run            say what a click would do instead of doing it
--install-hooks      add the status hook to ~/.claude/settings.json
--uninstall-hooks    remove it
```
