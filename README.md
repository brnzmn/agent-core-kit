# agent-core-kit

One rulebook, one set of guards, one learning loop, shared by Claude Code and Codex. Codex handles new tasks by default. Claude takes over when it is signed in and has more weekly headroom. Both review code through the PR gate. Your personal rules and settings live in `local/`, which updates never touch.

## Short version

- A rulebook (`local/AGENTS.md`) that both tools load, plus a small adapter per tool.
- Subagents with model routing: Opus orchestrates, Sonnet carries the volume, Opus reviews, a gated top-tier advisor for hard calls.
- Hooks in both tools that deny destructive commands and name the safe alternative.
- A learning loop: corrections are captured, a curator proposes rules, you approve, a script applies them.
- A PR gate: independent Claude and Codex reviews of the exact head, with an optional provider-outage fallback requiring one passing review and passing full tests.
- Skills for handoffs, fan-out, worktrees, lean instruction files and verification.

Install:

```
git clone <repo-url> ~/agent-core-kit
cd ~/agent-core-kit
bash install.sh
claude
/setup
```

The installer checks whether Claude Code and Codex already have credentials on this machine. If a connection needs setup, use the CLI login it prints. Claude Code and Codex manage their own credentials.

`/setup` is a short interview that writes your rulebook and config, syncs both tools and checks the result. Then run `/hooks` once inside Codex and trust the kit's hooks.

## Requirements

- macOS or Linux. Windows is not supported.
- Python 3.9 or newer, standard library only.
- git.
- The Claude Code CLI (v2.1.251 or later, so each subagent's own model wins over the Sonnet default) and the Codex CLI, both signed in.
- `gh`, signed in, for the PR gate and `pr_review.py`.
- Node.js, for OpenAI's Codex plugin for Claude Code (`/codex:review`, `pr_review.py <pr> codex`).
- Optional: `zstd`, so the learning loop can read Codex's compressed sessions (`brew install zstd`).

## Install and /setup

Clone the repo anywhere. `~/agent-core-kit` is the suggested spot, and the examples below use it.

1. `bash install.sh` checks that your settings file is valid JSON, creates `local/` (your own git repo) from the templates, backs up the files it replaces into `local/backups/<timestamp>/`, installs, and merges settings. Your existing agents, skills, commands, hooks, model and env settings stay where they are; the kit installs next to them, and a same-named agent or skill of yours is left alone with a message. `local/install-state.json` records what install changed, so uninstall can put it back. Add `--clean-slate` if you want the old ones archived first.
2. Start a new Claude Code session so hooks and subagents load, then run `/setup`. It reads your previous global instructions, asks about you, how much autonomy agents get, your projects folder and data you want protected, writes `local/AGENTS.md` and `local/config.json`, runs `install.sh --sync` and `--check`, and ends with a `Needs you:` block for anything only you can do.
3. In Codex, run `/hooks` and trust the kit's hooks. Codex runs hooks only after you review them.
4. Run `gh auth login` if `gh` is not signed in yet.

Rerun `/setup` any time to change answers.

## What gets installed where

| From the kit | Installed to |
|---|---|
| Kit defaults + `local/AGENTS.md` + `adapters/claude.md` + `local/claude.md` | `~/.claude/CLAUDE.md` (generated, do not edit) |
| Kit defaults + `local/AGENTS.md` + `adapters/codex.md` + `local/codex.md` | `~/.codex/AGENTS.md` (generated, do not edit) |
| `claude/agents/*.md` | `~/.claude/agents/` |
| The same roles for Codex (`explorer`, `worker`, `verifier`, `reviewer`) | `~/.codex/agents/*.toml` |
| `skills/*` | `~/.claude/skills/` and `~/.agents/skills/` (Codex reads that one) |
| `claude/hooks/*.py` | `~/.claude/hooks/agent-core/`, with `.core-dir` and `.local-dir` naming the kit and your `local/` |
| `claude/settings.json` | merged into `~/.claude/settings.json`; your own rules and settings are kept |
| Codex hooks and rules | `~/.codex/hooks.json`, `~/.codex/rules/` |
| `vendor/codex-plugin-cc` | Claude Code plugin `codex@openai-codex` |
| A pre-commit hook | every git repo under `projects_root` (off when it is empty) |
| What the installer replaced | `local/backups/<timestamp>/` |

Skills and agents are tracked in manifests. The installer adds or replaces only its own files and leaves anything of yours with the same name alone, with a message. If `~/.claude/CLAUDE.md` or another file it writes is a symlink (dotfiles), the link stays and the content goes through it.

Install and `--sync` include the kit's [GitHub PR defaults](templates/core/github-prs.md) in both generated rulebooks. Set your own defaults in `local/AGENTS.md` or override them for a tool in `local/claude.md` or `local/codex.md`.

The pre-commit hook is skipped, with a message, in repos whose hooks come from the pre-commit framework, husky or lefthook. A hook of your own is chained only when you run `install.sh`, never silently at session start.

## Daily use

| You want | Run |
|---|---|
| Log a lesson now | `/learn <what went wrong> -> <rule>` |
| Turn captured corrections into proposed rules | `/learn review` |
| Remove rules that stopped earning their place (monthly) | `/learn prune` |
| Check the learning loop | `/learn status` |
| Create or slim a repo's AGENTS.md, CLAUDE.md and rules | `/instructions` |
| Hand work to another session or tool | `/handoff` |
| Split work across subagents | `/fanout` |
| Create, list or retire a worktree safely | `/worktree` |
| Get a read-only Claude review of a Codex diff | the `claude-review` skill, in Codex |
| Review a PR, including provider outages | `python3 ~/agent-core-kit/bin/pr_review.py <pr> auto` (`claude`, `codex`, and `codex --adversarial` remain available). To merge on your order when the gate holds the PR: `... <pr> --owner-go "<your words>"`. To merge after review round two still blocks and the blockers are fixed: `... <pr> --close` |
| Get an independent second opinion on a plan or diff | `python3 ~/agent-core-kit/bin/second.py --plan FILE --from codex` |
| See plan usage and where new lanes should go | `python3 ~/agent-core-kit/bin/usage.py` |
| Redo the first-run interview | `/setup` |
| Compare what is installed with the kit | `bash ~/agent-core-kit/install.sh --check` |

Some skills load on their own when the task matches: `explain-codebase`, `verify-deployment`, `verify-final-artifacts`, `verify-native-controls`, `recover-background-work` and `audit-data-sources`.

## Scripts in bin/

| Script | What it does |
|---|---|
| `trash.py` | Moves files into a dated `_to_delete/` with a manifest; `--restore` puts one back. Nothing here deletes. |
| `secret.sh` | Stores and reads tokens as `agent/<provider>/<account>` in the macOS keychain, or the desktop secret store on Linux. Values never pass through argv. |
| `lint.py` | Checks instruction files against their line budgets and flags log sections, stale paths and shouting. |
| `learn.py`, `apply.py` | The learning loop: capture, mine, bundle, and apply approved proposals. |
| `second.py` | Claude, Codex or optional Gemini advice on a plan, committed diff or question. |
| `usage.py` | Claude and Codex plan usage in under 10 seconds, plus the routing call. A number it cannot read is reported as unknown, never guessed. |
| `pr_review.py`, `claude-review.sh` | The two PR reviews, the read-only Claude review, the merge on your order (`--owner-go`), and the close after two blocked rounds (`--close`). |
| `lane.sh` | Marks a worktree as one tool's lane. |
| `catch_up.py` | Brings the kit checkout up to GitHub's `main` by fast-forward and runs `install.sh --sync`; session start runs it when `sync_on_start` is on, and `--first-time` reconciles a checkout that cannot fast-forward. A background run never installs uncommitted edits. |
| `codex_scratch.py` | A throwaway Codex home for tests. Scratch runs count against your Codex plan. |
| `build.py`, `git_hooks.py`, `precommit.py` | What `install.sh` drives: builds, installs, checks, and the instruction-file pre-commit hook. |

## Model routing

| Role | Model | Effort | Job |
|---|---|---|---|
| Main session | Opus | medium | Plans, delegates, judges. `/effort high` for planning, hard debugging and merging parallel work. |
| `Explore` | Sonnet | medium | Read-only search and summaries. |
| `worker` | Sonnet | high | One scoped implementation with tests. |
| `verifier` | Sonnet | medium | Runs the repo's gates and checks the real boundary. Returns PASS, FAIL or UNVERIFIED. |
| `researcher` | Sonnet | medium | Web and docs research with sources and confidence. |
| `reviewer` | Opus | high | Read-only, defect-first review of a diff. |
| `curator` | Opus | high | Turns captured lessons into proposed rules. |
| `advisor` | Fable | high | Second opinion on a high-stakes call, or after a task failed its checks twice at Opus high. Gated: Claude Code asks you before it starts. |
| Haiku | Haiku | n/a | Trivial mechanical work only, after a script could not do it. Never a judgment call. |
| Codex `explorer`, `worker`, `verifier`, `reviewer` | Codex's default model | its default | Codex's own subagents. Pin a model per role with `codex.models` in the config. |

Subagents without a pinned model run on Sonnet. When a model refuses or a task keeps failing, the agent names the next tier to try (advisor, then Opus, then Sonnet) and never Haiku.

### Optional Gemini advice

Use `--to gemini` on a second-opinion request to send its supplied text to Gemini through Google or OpenRouter. Configure `GEMINI_API_KEY`, `GOOGLE_API_KEY` or `OPENROUTER_API_KEY`, or store a key with `bin/secret.sh set google/gemini` or `bin/secret.sh set openrouter/gemini`. The chosen provider receives the redacted material in one bounded request. The provider may charge for usage. Set `"advice": {"gemini_fallback": true}` in `local/config.json` to allow Gemini on implicit Codex requests when Claude is confirmed unavailable. An explicit provider choice always wins.

## How Claude and Codex split the work

- **Claude orchestrates.** Planning, delegation, judgment calls and work you steer stay in Claude Code.
- **New tasks start on Codex by default.** Signed-in Claude takes over with at least 15 percentage points more weekly headroom, or when Codex reaches the cap and Claude has headroom or unknown usage. The cap for either provider defaults to 80%. When Codex is at the cap and Claude is ineligible, finish existing work and open no new lanes. `bin/usage.py --json` includes the recommendation in `builds` (`codex`, `claude`, or `null`).
- **Use a second opinion for consequential plans, risky diffs and recurring bugs.** `bin/second.py` accepts `--plan FILE`, `--diff REF` (compared with the current committed head), or a quoted question. Set `--from codex` or `--from claude` if the caller is ambiguous. It sends the supplied text with secret-like strings redacted. Advice stays outside the PR gate.
- **The review gate covers deploy branches.** `pr_review.py <pr> auto` attempts both providers on the exact PR head. Both must pass when available. If `pr_gate.allow_single_on_unavailable` is enabled, a confirmed quota, authentication, service or missing-CLI outage may use one real PASS plus a passing configured full test suite. Claude runs with `--output-format json`: typed API status fields classify quota, authentication and service outages. A bad model or request, a budget or turn limit, and a completed result hold the gate. For older Claude CLIs and CLI-built errors without an API status, only a short diagnostic (at most 500 characters) may establish an outage; a long partial review cannot. Codex requires typed provider error codes. A missing CLI is checked independently. A BLOCK always holds the merge. Both unavailable, malformed results, timeouts, failed tests or stale evidence hold it too. Only your signed-in gh user or `pr_gate.reviewers` may publish counted evidence; only `pr_review.py` posts it. A new commit needs fresh reviews and tests. Codex bot reviews cannot supply the outage fallback. Once an automatic run starts, its latest completed result controls the gate. Failed or interrupted automatic runs require a fresh successful `auto` run; manual verdict comments cannot reuse an older automatic success.

`pr_gate.required_reviews: 1` selects one review per PR, by the vendor that did not write it. A head branch that starts with `codex/` is Codex's, so Claude reviews it; any other head branch gets Codex. The merge gate then wants a PASS from that reviewer only, and a PASS from the other vendor never opens it. `auto` runs only the required reviewer. It runs the other one only when the required one is unavailable and `pr_gate.allow_single_on_unavailable` is on, and then the usual fallback applies: a real PASS plus passing full tests. Codex's GitHub app does not count as the one review. Any other value of the key, or none, keeps both reviews.

`pr_review.py <pr> --owner-go "<words>"` is for the moment you order a merge the gate holds. It posts your words on the PR as "Owner merge order" and merges that head with `--match-head-commit`, without a review or tests. The guard lets it run only when the words are a whole sentence or clause of a message you typed in the session, or a button you tapped, and hold no "no" or hold. It reads the session transcript for that, so tool output, hook feedback, task notifications and the agent's own text never count. A later message of yours with a no or a hold about the same thing outranks the order. A part of a sentence is sent back to the agent to quote in full; anything else it cannot read as your order makes Claude Code ask you, and Codex is denied.

`pr_review.py <pr> --close` is for after review round two still blocks and the blockers are fixed, when a third paid round is not worth it. It needs reviews of two different heads, the latest a BLOCK on an older head; a clean checkout at the current head with no BLOCK on it; and a passing full test run from `pr_gate.test_commands`. Then it files the leftovers as one issue (the text of `--followups FILE`, or a generated list of the review links), posts "Agent-core review close" and merges that head. A missing condition stops it before anything is posted.

A plain `git push` that would put the head of an open PR onto a gated branch is denied, because it skips the gate and leaves no record of an order. The check lists the open PRs into that branch with one `gh api` call and compares their heads with the commit being pushed; it looks at where each refspec points, at the current branch when none is named, at `--all`, and at a saved upstream. A push that follows a merge, pull or rebase in the same command has to run on its own. The repository must be covered by `pr_gate.repos`. If GitHub does not answer in time, the push goes through as before.

Invoke the installed review runner from the PR checkout. Fallback tests run offline in a disposable
Docker container. Build the current worker from a trusted checkout: `docker build -t agent-core-review-tests:2 tools/review-tests`. Keep the local Docker engine
running when using fallback. The worker receives a shallow snapshot of the reviewed commit, without the
reviewer's files, environment or credentials. Passing unittest, pytest, Jest/Vitest and Node TAP results can supply test evidence. If the configured full suite cannot run, the merge stays held.
Verify the worker with `python3 tools/review-tests/probe.py`.

- A passing review requires a completed provider response and an explicit verdict. Claude must return one terminal verdict. Codex requires a structured verdict, including for an adversarial review. Partial blockers still hold the gate.
- **Claude reviews Codex's own diffs.** Codex runs the `claude-review` skill, which starts a read-only Claude Opus session. The wrapper supplies the committed diff on stdin and disables all tools, so the reviewer cannot open host files or run Git commands. A configured provider outage uses the same review gate fallback. Set `AGENT_CORE_CLAUDE_REVIEW_MODEL=fable` to use the next reviewer tier; the default is `opus`, and other values are refused before Claude runs.
- **Lanes.** A lane is a worktree one tool works in. `bin/lane.sh <worktree> <claude|codex>` writes `.agent-lane` there, and the other tool's guard refuses commits in it. Work crosses over through a note from `/handoff`.
- **The Codex plugin.** OpenAI's plugin adds `/codex:review`, `/codex:adversarial-review`, `/codex:rescue`, `/codex:status`, `/codex:result` and `/codex:cancel` to Claude Code. Rescue is read-only unless you pass `--write`, and the stop-time review gate stays off.

Codex reviews block on any P0 or P1 finding. The adversarial review blocks on a needs-attention verdict.

The automatic runner records the unavailable provider separately from a verdict, runs the configured test command,
and posts the actual exit code and positive test count. It checks clean source and the local and remote heads before
publishing. The gate checks the author, exact head, base branch, base commit and configured command. A change to the
base branch's tip aborts an in-flight automatic run and invalidates its completed result, even if the PR head is
unchanged. Run `auto` again against the current base. Supported test summaries are
unittest, pytest, Jest/Vitest and Node TAP; no positive test count means no passing evidence. Existing personal configs stay
unchanged during updates; use `/setup` or edit `local/config.json` to opt in and configure test commands.

Fallback test commands must work offline without embedded credentials. Credential-like assignments and key,
token, secret or password options are rejected before publication. Receipts preserve the exact configured argv;
the runner validates structured data separately from redacting review prose.

```text
PR head -> Claude + Codex reviews -> both PASS -> merge
                                -> one unavailable + one PASS -> full tests -> merge, if enabled
                                -> BLOCK / both unavailable / tests fail -> hold
```

## The guard hook

A PreToolUse hook parses every shell command (quotes, pipes, `bash -c`, heredocs, `sudo` and `env` wrappers) and denies the dangerous ones, including commands hidden in `eval`, `$( )`, backticks, pipes into `sh` and heredocs fed to a shell. Each denial names the alternative. It asks for gated models and for a merge order it cannot tie to your words (below); everything else is a plain deny, so bypass mode does not stall on it. The same policy runs in Codex through its hooks, with a rules file as a second layer for unconditional Git denials. The hook checks complete staging paths and permits named staging such as `git add -A src/file.py`.

| Blocked | Use instead |
|---|---|
| `git add -A`, `git add .`, `git add ..`, `git stage`, `:(top)` pathspecs, `git commit -a` | Stage files by name. |
| Force-push to main or master (including a lease push with no refspec while on main), deleting main, `git update-ref -d` | Push a branch and open a PR. |
| Plain `git push --force`, `--mirror`, remote branch deletes | `--force-with-lease` on your own branch; push branches by name; leave remote branches alone. |
| `git reset --hard`, discarding all changes (`checkout .`, `restore .`, `switch -f`, `--discard-changes`) | `git stash push -u` first, then `git reset --keep <ref>`. |
| `git clean`, `git branch -D`, dropping stashes, history rewrites | Move untracked files to `_to_delete/`; `git branch -d`; leave stashes; add a new commit. |
| `git worktree remove` or a real `prune`, `mv` on a worktree | The `worktree` skill: `git worktree move` into `_archive/`. |
| `rm -r` outside build folders and temp | `bin/trash.py <paths>`: dated `_to_delete/`, a manifest, `--restore`. A lone `rm -r` of plain literal paths is rewritten to it; anything with shell syntax in it is denied instead. |
| `find -delete`, `find -exec rm`, bulk or pattern moves out of a repo | List the matches, show them to the user, then `bin/trash.py --approved`. |
| `DROP`, `TRUNCATE`, `ALTER ... DROP COLUMN` in SQL clients, heredocs and SQL MCP tools | Rename to `_to_delete_<date>_<name>`. |
| Reading `.env` files (cat, grep, rg, awk, sed, source, cp, globs like `.env*`) | Read `.env.example` or check variable names. |
| Writes, deletes and moves in `protected_dirs`, or of a parent of a protected path entry | Prove the change on a scratch copy; the user decides. |
| Schema changes to a `protected_supabase` project outside `scripts/deploy` | Use the repo's deploy script. |
| Applying learning proposals directly | Leave them for the user and say how many wait. |
| Spawning a subagent on a model in `gated_models` | Not denied: Claude Code asks you first. |
| `pr_review.py --owner-go` with words you did not write in the session | Not denied in Claude Code: it asks you first. Codex cannot ask, so it is denied. Words that are only part of your sentence are denied with a request to quote the whole of it. |
| A plain `git push` that puts the head of an open PR onto a branch in `pr_gate.branches` | Merge it with `gh pr merge <pr>` once the review passes, or on your order with `pr_review.py <pr> --owner-go "<your words>"`. |
| `gh pr merge` without required reviews or outage/test evidence, merging through `gh api` | Run `pr_review.py <pr> auto`, read its results, then `gh pr merge`. |
| Committing in a worktree whose `.agent-lane` names the other tool | Leave the change uncommitted and write a handoff note. |

Write paths the guard cannot resolve as one known word are held whenever protected folders are configured. Known unquoted paths pass only when their exact value is one nonempty word without shell whitespace or globs and IFS has not changed. A `$TMPDIR` or `$(mktemp ...)` spelling alone does not prove a delete is outside protected data; use a literal verified temp path instead.

Two more hooks guard the instruction files. The budget hook denies edits that add log entries to an instruction file or push it past its line budget: the rulebook 120 lines, each adapter 60, a repo's AGENTS.md 150, a CLAUDE.md that imports AGENTS.md 40, each `.claude/rules` file 80. The Stop hook pushes back once when a turn ends by handing work to you that the agent could do. It stays quiet about open tasks while Claude Code reports background work or a scheduled wake-up, because the turn is pausing, not ending. It also pushes back once on a closing question that marks the agent's own pick ("my pick", "(Recommended)", "I'd go with X. Is that fine?"). The question-box hook does the same for `AskUserQuestion` and the desktop app's next-step box: it denies a box that puts the agent's own pick or next step to you. A box about something only you decide passes (deleting data the agent did not create, spend over your limit, a message sent as you, a first public launch, creative direction, taking a running service down), and so does an ask that begins "Needs you:" and any box in plan mode.

When the PR gate covers a repository and branch, the installed GitHub connector hooks direct immediate merges to the shell gate with the inspected head SHA. Scheduling auto-merge through the Codex GitHub connector is blocked for repositories covered by the gate, since the base and head can change before it runs. Codex may ask you to trust the new hooks after syncing.

A guard exception prints a denial and logs to `local/learning/hook-errors.log`. A timeout or killed guard process can still let the call through because the outer hook uses `|| true`. Neither layer covers commands run inside scripts (`bash x.sh`, `python -c`), MCP tools outside the SQL and GitHub merge matchers, or hosted tools outside the local hooks. The hooks stop accidents, not a determined agent: an agent with shell access can edit `local/config.json` or `local/AGENTS.md` like any other file, so review what your agents change there.

## The learning loop

```
 sessions (Claude Code, Codex)
   | corrections, interrupts, denied commands, /learn <lesson>
   v
 local/learning/inbox/*.jsonl          capture: raw, local, never loaded into a session
   | /learn review: mine transcripts, build a bundle
   v
 curator (Opus, high) -------------->  local/learning/proposals/<date>.md   (at most 7)
   |
 you: yes / no / edit
   v
 bin/apply.py                          exact one-bullet edits, budget check, ledger, commit in local/
   v
 local/AGENTS.md  (or local/claude.md, local/codex.md)
   | install.sh --sync
   v
 ~/.claude/CLAUDE.md, ~/.codex/AGENTS.md      the next session runs with the lesson
```

Hooks capture corrections in both tools without being asked. `/learn review` mines new signals, the curator drafts at most seven proposals with the evidence, a test for when each rule should and should not fire, and a review date. You answer yes, no or an edited wording in one message. Agents cannot run `apply.py` themselves; the skill hands you the one command. `/learn prune` runs monthly and proposes removing rules that stopped earning their line. The ledger in `local/learning/ledger.md` records every decision, so a rejected rule does not come back without new evidence.

## Config reference

`local/config.json` is yours. Keys that start with `_` are ignored. Hooks read the file on every run. Keys that shape generated files (`protected_dirs` deny rules, `permission_mode`, `auto_mode_environment`, `codex`) take effect after `bash install.sh --sync`.

| Key | Default | Meaning |
|---|---|---|
| `user_name` | `""` | How instructions and hook messages address you. Empty reads as "the user". |
| `projects_root` | `""` | The folder holding your repos. The pre-commit hook is installed there and `/worktree` puts worktrees there. Empty switches both off and worktrees go next to their repo. |
| `protected_dirs` | `[]` | Read-only data. A bare name (`client-exports`) matches that folder name anywhere; a path (`~/clients/acme/data`) also protects its parent folders from moves and deletes. Include path entries for actual locations and symlink aliases you use. |
| `protected_supabase` | `{}` | Supabase project ref mapped to a one-line note. Schema changes are denied unless they go through `scripts/deploy`. |
| `gated_models` | `["fable"]` | Subagent models that need your yes. Claude Code asks you before spawning one, the `advisor` agent included. |
| `stop_hook` | `true` | The Stop hook pushes back once when a turn ends by handing work to you. |
| `question_hook` | `true` | Deny a question box that puts the agent's own pick or next step to you. Boxes about what only you decide pass. |
| `sync_on_start` | `false` | Off by default. When `true`, a session start brings the kit checkout up to GitHub in the background and runs `install.sh --sync` (see Updating). |
| `icloud_warning` | `true` | macOS: warn when a repo sits in iCloud-synced Desktop or Documents. |
| `spend_limit_usd` | `5` | What an agent may spend per action without asking. Used in the messages. |
| `permission_mode` | `""` | Claude's `defaultMode` to set: `auto`, `acceptEdits` or `bypassPermissions`. Empty leaves yours alone. |
| `auto_mode_environment` | `[]` | Extra lines for Claude's auto mode environment, such as your GitHub user and deploy targets. |
| `pr_gate.enabled` | `true` | Turn the merge gate on or off. |
| `pr_gate.branches` | `["main", "master", "production"]` | Base branches that count as deploy branches. |
| `pr_gate.repos` | `"*"` | `"*"` for every repo, or a list of `"owner/repo"`. |
| `pr_gate.reviewers` | `[]` | GitHub logins whose verdict comments count. Empty means your signed-in gh user. |
| `pr_gate.trust_codex_bot` | `false` | Count a review by Codex's GitHub app on the head commit as the Codex verdict. |
| `pr_gate.allow_single_on_unavailable` | `false` | Allow one real PASS plus passing full tests when the other provider is confirmed unavailable. A BLOCK still holds. |
| `pr_gate.required_reviews` | `2` | `2` wants a PASS from both Claude and Codex. `1` wants one, from the vendor that did not write the PR: a head branch that starts with `codex/` is reviewed by Claude, any other by Codex. Any other value keeps `2`. |
| `pr_gate.test_commands` | `{}` | GitHub repo name to full test command argument array, for example `{"acme/shop": ["python3", "-m", "unittest", "discover", "-s", "tests"]}`. Required for the outage fallback. |
| `routing.claude_week_limit_pct` | `80` | Weekly usage cap for routing either provider. |
| `advice.gemini_fallback` | `false` | Let implicit Codex advice requests use configured Gemini when Claude is confirmed unavailable. |
| `codex.models` | `{}` | Role (`explorer`, `worker`, `verifier`, `reviewer`, or the Claude names `Explore`, `worker`, `verifier`, `reviewer`) to Codex model name. Empty means no model line, so Codex uses its default. |
| `codex.pin_memories_off` | `false` | Write `memories = false` into Codex's config. Only done while no Codex process runs; on Python without tomllib only in simple files, otherwise it says how to set it by hand. Uninstall undoes it. |

## Updating

```
cd ~/agent-core-kit
git pull
bash install.sh --sync
```

`--sync` rebuilds the generated files and copies the kit's agents, skills and hooks. It leaves your rulebook and config alone; it only updates `local/install-state.json` and, once, `local/.gitignore`. `bash install.sh --check` lists any drift between the kit and what is installed.

To have this done for you, set `"sync_on_start": true` in `local/config.json`. A session start then brings the kit checkout up to GitHub in the background (fast-forward only) and runs `--sync`, but never while tracked files in the checkout have uncommitted edits: it holds the install back and says so once a day. When it cannot update, the next session says one line with the reason, and one more when GitHub has been out of reach for over a day. `python3 bin/catch_up.py --first-time` reconciles a checkout that has local edits or commits: it archives them under `backups/` and on a `backup/local-<time>` branch, moves the checkout to `main`, and prints undo commands, needed only if you want the old edits back (also saved in the backup's `REPORT.txt`). Your rulebook and config in `local/` are not touched; the catch-up writes only its own status file there. On a clone that was never installed it updates the files and leaves the first install to you.

Codex files other than its `AGENTS.md` (agents, hooks, rules, the memories pin) are written only while no Codex process is running, and the desktop app counts. If Codex is open, `--sync` says which files are waiting; quit Codex and run it again. Codex asks you to trust changed hooks again in `/hooks`.

Rule lines added to the template since your install reach an existing rulebook only when you copy them into `local/AGENTS.md`. The latest additions are:

- the `Needs you:` block that replaces the numbered checklist for anything only you can do (under "Act first");
- an agent's own recommendation is taken, not asked (under "Act first");
- live facts and "working" claims come from a read in the same turn (under "Done means verified");
- one watcher for pending background runs, and no chat reply to a check that brings nothing new (under the "How to talk to" section);
- checks you are handed only read and print, and asks name things as you see them (under the "How to talk to" section).

## Uninstall and restore

- `bash install.sh --uninstall` takes the kit's hooks and permission rules out of `~/.claude/settings.json` and `~/.codex/hooks.json`, and moves the generated `CLAUDE.md` and `AGENTS.md`, the kit's agents, hooks, skills and Codex rules into `local/backups/<timestamp>-uninstall/`. It then puts back what install changed: your own `CLAUDE.md` and `AGENTS.md` (through symlinks), `defaultMode`, the ask rules a bypass setup dropped, the model, env and `cleanupPeriodDays` values the kit set, the Codex memories pin, and anything `--clean-slate` moved aside. A value you changed yourself since install is kept and named. Nothing is deleted. `local/` and the kit folder stay. The Codex plugin for Claude Code stays installed; remove it with `claude plugin uninstall codex@openai-codex --scope user`.
- `bash install.sh --restore <name>` puts back the files from `local/backups/<name>/`. The first install's backup holds what it replaced, such as your own `CLAUDE.md` and `settings.json`. An uninstall backup restores the kit. What was in place before a restore goes into a `<timestamp>-before-restore` backup, so a restore can be undone.

## Privacy

`local/` stays on your machine. The kit's `.gitignore` excludes it, and it is its own git repo: keep it off public remotes. The learning inbox holds the text of prompts the hooks flagged as corrections, and review bundles quote them, so treat those folders like your shell history; `local/.gitignore` keeps them, the backups, the install state and the hook log out of `local/`'s commits. Mining reads Claude Code and Codex transcripts and never changes them. `pr_review.py` redacts secret-like strings (tokens, keys, private key blocks) from a review before posting it as a PR comment. Nothing in the kit sends data anywhere by itself; the curator reads signals inside a normal Claude session when you run `/learn review`, and it is told never to quote captured text in a proposal.

## Licence

Apache-2.0. See `LICENSE` and `NOTICE`.

`vendor/codex-plugin-cc` is OpenAI's Codex plugin for Claude Code (Apache-2.0, with its own `LICENSE` and `NOTICE`), pinned at commit `db52e28f4d9ded852ab3942cea316258ae4ef346`. The kit changes four things in it:

1. `agents/codex-rescue.md`: "Proactively" and the "Do not wait for the user" line are removed, so Claude only hands work to Codex when asked.
2. Rescue is read-only unless the request carries `--write`. The change is in the agent, in `commands/rescue.md` and in two lines of `skills/codex-cli-runtime/SKILL.md` that defaulted to write.
3. `commands/rescue.md` and `commands/setup.md` get `disable-model-invocation: true`, so only you can start them.
4. `commands/setup.md` loses `Bash(npm:*)` and the install block, so the plugin never installs Codex itself.
