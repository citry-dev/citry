# Test how agents build with Citry

This harness compares documentation entry points and a small consumer skill.
Each trial gives an agent (Codex, or Claude Code with `--agent claude`) an
application task in a fresh Docker container. The application directory is a
host volume, so its files remain available after the agent exits. The host
records the prompt, timing, events, and grades. Claude Code trials also run
behind their own network filter, with token caps and a check of what Claude
Code loaded at startup; see [Run Claude Code](#run-claude-code).

The first round of the
[AI-agent benchmark](../../docs/design/ai_development_benchmarks.md#first-round)
also runs here: Claude Code adds a feature to a small Django app (a
starter), built once with Django templates and once with Citry, and hidden
browser checks count the requirements it breaks. See
[Run the first round](#run-the-first-round).

The [September 2026 public record](results/2026-09-agent-docs/README.md)
contains 40 completed runs, their exact prompts, selected measurements and
grades, and instructions for repeating the procedure. It reports results
across three tasks and two models, with the limits of that comparison.

The agent image contains public packages and tools. Its build context is only
[`image/`](image/), with an explicit file allowlist. Citry's checkout,
contributor instructions, reference solutions, other trials, and graders are
absent from the agent container. Only the trial's `workspace/` is shared with
the host as a writable mount. The selected skill is copied there for the two
skill conditions. A Claude Code trial also gets three read-only mounts,
described under
[Settings each trial gets](#settings-each-trial-gets).

## Build and verify

Requirements: Docker with a running Linux engine and host Python 3.10.0 or
later. Claude Code trials also need a Claude subscription, and Claude Code on
your own machine to create the login token.
The image contains Python 3.12.14, Node 22.23.4, Codex CLI 0.153.4, Claude Code
2.1.327, Citry 0.4.6, FastAPI, pytest, and Playwright with Chromium. The
complete Python dependency closure is pinned in
[`image/requirements.lock`](image/requirements.lock). `build` also builds a
small proxy image from [`proxy/`](proxy/), which Claude Code trials use to
reach the network. Prepared trials record the immutable image IDs. Rebuilding
can update Debian packages, so use one image ID throughout a comparison.

From this directory:

```sh
python run.py build
python run.py verify
```

`build` builds the September image, the proxy image and the first round's
three images (see [Build the stack images](#build-the-stack-images)), and
`verify` needs all of them. `--only` takes one or more of `cases`, `proxy`
and `stacks` to build fewer.

`verify` makes no model calls and uses disposable fake credentials. It tests
the actual container mounts, login-before-timing order, timeout cleanup,
positive reference solutions, and failing unfinished submissions. It also
checks that submission files cannot replace pytest or load their own pytest
configuration. For Claude Code it checks the network filter, the token caps,
the check of what Claude Code loads at startup, the transcript records and
parallel runs (see
[What `verify` proves](#what-verify-proves)); the network check needs
internet access. Docker checks run on demand, keeping image builds and
browser startup out of ordinary repository checks.

## Log in to Codex

Log in before preparing or running trials, so login never counts toward a
trial's time. The default Codex login uses a device code. Open the displayed
URL in your browser and complete login. Claude Code logs in with a token
instead; see [Log in to Claude Code](#log-in-to-claude-code).

```sh
python run.py login
```

If you prefer entering a container yourself:

```sh
python run.py login --method shell
codex -c 'cli_auth_credentials_store="file"' login --device-auth
exit
```

You can also copy one existing credential file. This mounts only that file in
a temporary helper container; it does not mount your Codex profile:

```sh
python run.py login --auth-file "$HOME/.codex/auth.json"
```

For API-key authentication, pipe the key through standard input:

```sh
printenv OPENAI_API_KEY | python run.py login --method api-key
```

Login state lives in the Docker volume `citry-agent-eval-auth`, outside the
application outputs. Each trial receives only `auth.json` in a fresh private
Codex volume. After the container stops, refreshed credentials are copied
back and the private volume is removed. Configurations, histories, memories,
and personal skills are not copied. Trials run sequentially to avoid competing
refresh-token writes and shared CPU contention.

Credentials are accessible to Codex and its processes inside that trial.
Treat raw transcripts and generated files as private: the harness keeps auth
out of its own logs, but cannot guarantee that agent-written output contains
no sensitive data. Grading containers receive no credentials.

Device login may need enabling in account settings. See the official
[headless authentication guidance](https://learn.chatgpt.com/docs/auth).
The harness does not authenticate or start a model call during build,
verification, or preparation.

## Run one Codex trial

Codex is the default agent. Choose an available model explicitly. Its identifier is passed unchanged to
Codex; the harness does not select a model based on your personal profile.

```sh
python run.py prepare --case cards --arm llms \
  --model YOUR_MODEL --effort high --timeout 900
```

The command prints the new run directory. Inspect its `prompt.md` and
`run.json`, then pass that directory to the following commands:

```sh
python run.py run runs/cards-llms-RUN_ID
python run.py grade runs/cards-llms-RUN_ID
```

Replace the example directory with the actual printed path. Preparation and
authentication finish before timing begins. The measured interval starts
immediately before launching `docker exec ... codex exec` and ends after
confirmed container removal. It includes Codex startup, model and tool work,
and the short Docker shutdown overhead. It excludes image setup, login,
Git initialization, transcript processing, and grading. On timeout, the
container and its background processes are terminated.

Every trial has two CPUs, 4 GB RAM, a 512-process limit, and a read-only image.
The workspace, temporary files, and private Codex volume are writable. A Codex
agent has public network access and live web search. Public upstream cloning
and searching for evaluation solutions are prohibited in the common prompt;
that is an instruction, not a network filter. No host ports or Docker socket
are exposed. Standard Docker networking can still reach accessible network
services, so this is filesystem isolation rather than an internet allowlist.

The baseline includes Codex's bundled capabilities. It excludes locally
installed personal or repository capabilities. Agent delegation is disabled
in every trial to keep execution conditions consistent.

## Run Claude Code

Claude Code runs headless (`claude --print`), printing one JSON event per
line (its stream-json format), inside the same trial image. Its version is
pinned in [`image/Dockerfile`](image/Dockerfile). Each trial starts with
nothing from your own Claude Code setup, reaches the network only through a
filter, and stops at a time or token cap. No step below calls a model until
you run `python run.py run` or `python run.py execute`.

### Log in to Claude Code

Create a long-lived token on your own machine, then paste it into `login`:

```sh
claude setup-token
python run.py login --agent claude
```

`login` asks for the token without echoing it, or reads it from a pipe. It
saves the token to `~/.config/citry-agent-eval/claude-oauth-token` with mode
600, or under `$XDG_CONFIG_HOME` when that is set. `--token-file` picks
another path outside this repository; pass the same `--token-file` to `run`
and `execute`. A trial stops before creating any container when the file is
missing, empty, a symbolic link, or open to other users.

The token reaches a trial only as the `CLAUDE_CODE_OAUTH_TOKEN` variable of
the one `claude` process: the harness puts it in the Docker client's
environment and passes `docker exec -e CLAUDE_CODE_OAUTH_TOKEN`, so it is
not in any command line, record, or `docker inspect` output. The `claude`
command also runs with `ANTHROPIC_API_KEY` and the other API-key and
provider variables removed, because Claude Code prefers an API key over the
login. The token does not refresh, so it is never written back, and
parallel trials can share it.

### Run a Claude Code trial

```sh
python run.py prepare --agent claude --case cards --arm llms \
  --model claude-sonnet-5-5 --effort medium --timeout 900
python run.py run runs/cards-llms-RUN_ID
python run.py grade runs/cards-llms-RUN_ID
```

`run` starts real model calls. They count against your subscription's usage
limits, up to the token caps below.

`prepare` refuses:

- A model alias such as `sonnet`. The start-event check compares the model
  Claude Code reports with this value, so pass a full name.
- An effort outside `low`, `medium`, `high`, `xhigh` and `max`.
- The `skill` and `skill-auto` arms, which install a Codex skill directory
  that Claude Code trials do not load.
- A cap or timeout that is not positive.
- A starter with a `.claude` directory (see
  [Settings each trial gets](#settings-each-trial-gets)).

`plan` takes the same options. `execute --parallel N` runs up to N Claude
Code trials at once (the default is 1). Each trial uses 2 CPUs and 4 GB of
memory, plus 1 CPU and 512 MB for its proxy, so choose N for your machine.
`--parallel` above 1 refuses a plan that has any Codex trial, because Codex
refreshes its login after each trial and parallel trials would overwrite it.

| Status | Meaning | What `execute` does |
|---|---|---|
| `completed` | Claude Code ended on its own and printed a final `result` event | Grades it |
| `timeout` | The time cap stopped it | Grades it |
| `token_cap` | A token cap stopped it | Grades it |
| `contaminated` | The [start-event check](#start-event-check) found something not on the allowlist | Does not grade it, and stops the batch |
| `incomplete` | Claude Code ended without a `result` event | Does not grade it, and stops the batch |
| `agent_error` | Claude Code exited with an error, for example at a usage limit | Does not grade it, and stops the batch |
| `interrupted` | You pressed Ctrl-C | Does not grade it, and stops the batch |
| `preflight_error`, `harness_error` | Docker or the harness failed | Does not grade it, and stops the batch |
| `cleanup_error` | Docker could not remove the container, proxy or network | Does not grade it, and stops the batch |

### Time and token caps

The time cap (`--timeout`, 900 seconds by default) starts right before
`docker exec` launches Claude Code, after the proxy, certificates and Git
setup are ready. `elapsed_seconds` ends after the container is removed.

Two token caps are read from the stream as each event arrives:

- `--max-input-tokens` (12,000,000 by default) counts input including cached
  input: `input_tokens + cache_creation_input_tokens +
  cache_read_input_tokens` of every model response.
- `--max-output-tokens` (150,000 by default) counts `output_tokens`.

Claude Code prints one `assistant` event per content block and repeats the
response's usage on each, so the harness counts each message id once.
Claude Code prints each `assistant` event before the response's final
output count is known, so the harness also passes
`--include-partial-messages` and reads the output count from the raw
`message_delta` events.

When a cap is reached, the harness stops the container and records the status
(`timeout` or `token_cap`) and `cap_fired` (`time`, `input_tokens` or
`output_tokens`). The check runs after each event, so the totals can pass a
cap by one response. A cap reached on the last response still counts as
reached. Calls Claude Code makes on the side, such as WebFetch summaries,
are not in the stream, so the caps do not count them. The final `result`
event reports usage per model, which the record keeps as `model_usage`.

### What counts as finished

`finished` records whether the agent itself said it completed the task,
separately from grading. It is true only when all of these hold:

1. The trial ended on its own (status `completed`), before any cap.
2. The final `result` event has subtype `success` and `is_error` false.
3. The final message is not empty and matches none of the patterns in
   `UNFINISHED_PATTERNS` in [`claude_code.py`](claude_code.py), such as
   "not yet implemented", "remaining work", "ran out of time" or "TODO".
   A match does not count when "no", "nothing", "none", "zero" or
   "without" comes up to three words before it in the same clause, so
   "No remaining issues" is finished.

The pattern list is fixed in code and errs toward calling a trial
unfinished. The record keeps the phrase that matched in
`unfinished_statement`.

### Files a trial keeps

Each Claude Code trial keeps, besides the files listed in
[Read results](#read-results):

- `events.jsonl`: the stream-json transcript. Every event is kept except
  the raw content deltas (`content_block_*`), which split text and tool
  input into pieces a few characters long, small enough to hide the token
  from redaction. The complete `assistant` events carry the same content;
  only a response cut off by a cap or timeout loses its unfinished part.
  `transcript_deltas_left_out` in `run.json` counts the deltas left out;
- `stderr.log`: Claude Code's error output;
- `init.json`: the first init event;
- `proxy/proxy.jsonl`: every proxy decision; `proxy/stdout.log` holds the
  proxy's own messages;
- `claude-config/`: the managed settings and MCP configuration;
- `trust/`: the trial's proxy certificate and certificate bundle;
- in `run.json`: Claude Code version, model, effort, image and proxy image
  IDs, prompt hash, timings, caps and `cap_fired`, `usage` (counted from the
  stream), `model_usage`, `result_usage`, `total_cost_usd`, `num_turns` and
  `result_subtype` (from the final `result` event), `start_event_findings`,
  `start_event_missing_tools`, tool-call counts, `finished`, and
  `proxy_hosts` (decisions per host).

`total_cost_usd` is the price Claude Code reports at API rates; on a
subscription nothing is charged per call.

The harness removes the token
from the transcript, `stderr.log` and the proxy logs, together with anything
shaped like an Anthropic token (`sk-ant-...`). It removes literal copies
only: a copy the agent reverses or encodes stays. It also searches the
workspace and sets `token_in_workspace` (with a warning) if the agent wrote
the token there. Keep run directories private: they hold full transcripts.

### Settings each trial gets

A stack is the framework a starter or case is written for (Citry or
Django); every September case uses Citry. Claude Code reads a managed
settings file from `/etc/claude-code/`: a policy file that no other
settings file can override. The harness writes it
for each trial and mounts it read-only, beside a read-only directory with
the proxy certificate.

| Setting | Value |
|---|---|
| Configuration directory | A new `CLAUDE_CONFIG_DIR` in the container's in-memory home; nothing from your `~/.claude` |
| Tools | `Bash`, `Edit`, `Glob`, `Grep`, `NotebookEdit`, `Read`, `WebFetch`, `Write` (`--tools`) |
| Removed tools | The sub-agent tool (`Agent`, also called `Task`) and `WebSearch`, also denied by name |
| Permissions | `dontAsk`: any tool call no allow rule names is refused |
| WebFetch | Allowed only for the stack's documentation hosts |
| MCP servers | None: `--strict-mcp-config` with an empty configuration; claude.ai connectors off |
| Plugins and skills | None: built-in plugins switched off, `--disable-slash-commands`, account skill and plugin sync off |
| Memory and history | Auto memory off; `--no-session-persistence` |
| Project settings | None: an empty read-only directory is mounted over `/workspace/.claude` |
| Hooks | Off; permission rules, hooks and MCP servers from any other settings file are ignored |
| Telemetry | Telemetry, error reporting, auto-update and other non-essential traffic off |

`--setting-sources project` lets Claude Code read a `CLAUDE.md` in the
workspace. Both first-round starters ship one that holds only
`@AGENTS.md`; the September cases have none. That source would also read
`.claude/settings.json`, whose `env` block could point Claude Code at
another API address, so the trial
mounts an empty read-only directory at `/workspace/.claude`: neither the
starter nor the agent can put a settings file there. `prepare` refuses a
starter that has a `.claude` directory.

### Allowed hosts

The trial container joins a Docker network created for that trial, with no
route to the internet, no outside DNS and no access to the host. A proxy
container on the same network (mitmproxy 12.3.1 with
[`proxy/egress_addon.py`](proxy/egress_addon.py)) is its only way out:

| Host | How the proxy handles it |
|---|---|
| `api.anthropic.com` | Forwarded without decrypting, so the proxy never sees the token |
| Both stacks: `docs.python.org`, `playwright.dev`, `pytest-django.readthedocs.io` | Decrypted and checked per request |
| Citry stack: `citry.dev`, `vuejs.org`, `docs.djangoproject.com` | Decrypted and checked per request |
| Django stack: `docs.djangoproject.com`, `htmx.org`, `alpinejs.dev`, `django-htmx.readthedocs.io`, `django-filter.readthedocs.io` | Decrypted and checked per request |

Each first-round starter's `AGENTS.md` links only hosts on its own list,
and a test checks that. Both starters are Django projects and both link
the Django, Playwright and pytest-django docs, so both may reach them.

Why the proxy decrypts documentation traffic: `docs.python.org` and
`docs.djangoproject.com` share a content delivery network with
`raw.githubusercontent.com`, and that network picks the site from the
`Host` header. A request to an allowed name with
`Host: raw.githubusercontent.com` would otherwise read GitHub. The proxy
creates a certificate authority for each trial, and the trial trusts it
through `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE` and similar variables.

The proxy refuses, with HTTP 403 and the text "Blocked by the egress
proxy.":

- a connection to any host or port not listed above (only port 443 is
  allowed);
- a decrypted request whose TLS server name (the site name the client
  sends when it opens the encrypted connection), `Host` header, or full URL
  in the request line names another host than the one the client connected
  to;
- plain HTTP.

A TLS ClientHello (the first message of an encrypted connection) that
arrives in pieces, such as one byte at a time, is read once complete. The
proxy never passes a connection on unread.

`api.anthropic.com` refuses requests meant for other sites (checked by hand
when the host list was written), which is why it can stay encrypted. The
proxy writes every decision to `proxy/proxy.jsonl`, with the URL (up to
2,000 characters) for decrypted requests and a `reason` such as
`not-listed` or `host-header-mismatch` for refusals. Each kind of traffic
is limited by these layers:

- **Model calls** reach only `api.anthropic.com`, which the proxy forwards
  without decrypting.
- **WebFetch** works only for hosts named in an allow rule
  `WebFetch(domain:HOST)`, and the fetch then goes through the proxy, which
  stops any other host as well.
- **Commands the agent runs** (`curl`, `pip`, `git`, `npm`) are limited by
  the proxy and the network with no route.
- **WebSearch** is removed and denied. It runs on Anthropic's servers, so no
  container filter could limit it.
- **claude.ai connectors and synced skills** are switched off by settings
  and variables, and the start-event check catches any that still load.

WebFetch runs inside the container, so each documentation host it reads
appears in `proxy/proxy.jsonl`; check this in the log of your first real
trial. It then sends the page text to a small model for a summary. The
harness turns off WebFetch's preflight, which would otherwise send each
domain to `api.anthropic.com` for a safety check.

### Start-event check

The first event Claude Code prints is a `system` `init` event listing the
session's tools, MCP servers, slash commands, skills, plugins, agents and
model. The harness compares every init event with
[`claude_allowlist.json`](claude_allowlist.json) as it arrives. Any of these
marks the trial `contaminated`:

- a name in one of those lists that the allowlist lacks;
- a model other than `--model`;
- a Claude Code version other than the pinned one;
- `apiKeySource` other than `none` (Claude Code reports `none` when it logs
  in with the token, and the name of the variable when it uses an API key);
- a permission mode or output style other than the allowed one;
- a working directory other than `/workspace`, or telemetry left on.

The harness then stops the trial at once, keeps its records, reports the
findings in `start_event_findings`, and refuses to grade it. A trial that
ends on its own without an init event is also `contaminated`. A batch stops
after a contaminated trial, because the cause usually affects every trial.

A chosen tool that does not load is not contamination, but changes what the
agent can do, so the record lists it in `start_event_missing_tools`. Claude
Code turns WebFetch on only after it reads the account's policy from
`api.anthropic.com`, so WebFetch is missing when that request fails.

The allowlist was written by running the pinned Claude Code in the trial
image with a fake token behind a proxy that refuses every host, and copying
the lists from its init event. The five agents it lists are built in; with
the sub-agent tool removed, none can run. To update the file for a new
version, change the version in the Dockerfile and in the file's
`claude_code_version`, rebuild the image, and run `verify`. Its check of
the real Claude Code fails and lists each name the file lacks; add the
names you expect.

### What `verify` proves

`verify` runs these Claude Code checks without a model call. A fake
`claude` executable checks what it receives and prints a made-up stream:

- The trial has only its workspace, the read-only managed settings, the
  empty read-only `/workspace/.claude` and the read-only certificate
  directory mounted; it cannot write a project settings file; its
  configuration directory starts empty and its home holds only the
  harness's Git settings; it is on its own network.
- The token arrives in the `claude` process, an API key set in the image
  does not, and the token is missing from every file outside the workspace
  even though the fake prints it in a tool result, on stderr, and split
  across text deltas.
- From inside the trial, `https://docs.python.org/` works, while
  `https://github.com/` fails with and without the proxy, a
  `Host: raw.githubusercontent.com` request to an allowed host is refused,
  a request line naming `raw.githubusercontent.com` inside an allowed
  host's tunnel is refused, a ClientHello split after one byte never
  reaches the site, and direct connections to an outside address and to
  the host machine fail.
- An output token cap stops the container within seconds and records
  `output_tokens`, counting from raw `message_delta` events while the
  `assistant` events show only the starting count; the time cap records
  `time`.
- An init event with an extra MCP server stops the trial as
  `contaminated`, and `grade` refuses it.
- Two trials run at once with one token, and both are graded.

The pinned Claude Code itself then runs with a fake token behind a proxy
that refuses `api.anthropic.com` and allows only `docs.python.org`. Its
init event must pass the start-event check, and the proxy log must show
`api.anthropic.com` refused, so nothing reached Anthropic. Claude Code is
also told to download a plugin from `https://docs.python.org/3/` at
startup; the proxy log must show that request decrypted, which proves that
Claude Code's own HTTPS requests go through the proxy and trust its
certificate, as WebFetch's must. WebFetch itself needs a model call, so
check its requests in the proxy log of your first real trial.

For the first round, `verify` builds a fake `claude` on top of each stack
image. Before it changes anything, the fake checks that:

- `CLAUDE.md` holds `@AGENTS.md`, and the project settings source is on
  while `/workspace/.claude` is empty and read-only;
- the workspace has one baseline commit and no change;
- the container has no mounts besides the trial's four;
- the prompt holds the task and names no framework.

It then applies one of the sample case's patches, adds a new text file, a
binary file and an ignored database file, and ends in one of these ways.
Each attempt goes through export, grading and its result row:

- It applies the reference patch and finishes (both stacks): every
  requirement passes, and the patch holds the new and binary files but not
  the database file.
- It applies the list-page-only patch and finishes (Citry stack): exactly
  that requirement fails, in all three tries.
- It applies the reference patch and crashes (Django stack), or hangs until
  the time cap (Citry stack): both are exported and graded in their final
  state. `grade` refuses the crash until `--agent-caused` is given.
- It adds a nested git repository (Citry stack): the export names it in
  its warnings. A file locked from the host side makes a second export of
  a finished attempt fail, and `grade` then refuses the attempt.

Further checks grade patches directly:

- A hidden check that tries the internet and DNS reaches only the app, and
  the app's own container (Citry stack) has no network and only read-only
  mounts.
- A check that hangs past the time limit fails only its own requirement.
- A patch that does not apply fails every requirement, and so does a
  patch that makes every page but the login page answer 500. The unchanged
  starter fails only the task's requirements.
- `preflight` passes, and `check-cases` passes on the sample case.

`verify` cannot show that Claude Code follows `@AGENTS.md`, or that
WebFetch reaches each docs host, without a model call; check both in the
transcript and proxy log of the first real attempt.

### Isolation gaps

- Anything the agent runs can read the token from Claude Code's process
  environment. The only way out is to an allowed host. The proxy log shows
  requests to documentation hosts (with the token replaced by
  `[REDACTED]`), but not requests inside the `api.anthropic.com` tunnel.
- Claude Code can fetch policy and managed settings for the account from
  `api.anthropic.com`. The start-event check sees what those change in the
  tool, MCP, plugin and skill lists, but not changes to permission rules.
- The documentation hosts serve their live pages, which can change between
  trials.

## Run the first round

The first round of the
[benchmark design](../../docs/design/ai_development_benchmarks.md#first-round)
asks whether a coding agent leaves fewer bugs in a Django app whose pages
use Citry than in the same app built with Django templates, htmx and
Alpine.js. The two versions of the app, called starters, live in
[`starters/`](starters/README.md). Each attempt gives Claude Code one
starter and one task. Afterwards, hidden browser checks that the agent
never sees grade the finished app.

A task lists requirements: behaviours it asks for, such as "the project
list shows the footer". Each hidden check proves one requirement. The
values the design fixes before any run (the token caps, the seeds, how many
attempts run in each usage window) are in its
[pre-registration](../../docs/design/ai_development_benchmarks.md#pre-registration),
so the commands below have no defaults for them.

To run a batch, from a directory of private tasks to result rows, first
[log in to Claude Code](#log-in-to-claude-code), then:

```sh
python run.py build --only proxy stacks
python run.py check-cases --cases-dir ~/private/tasks
python run.py schedule --cases-dir ~/private/tasks \
  --case-check runs/check-cases-ID.json --stage pilot \
  --model claude-sonnet-5-5 --effort medium \
  --max-input-tokens 12000000 --max-output-tokens 150000 \
  --attempts-per-task 6 --seed SEED \
  --attempts-per-window N --window-hours 5
python run.py execute runs/plan-ID.json
python run.py report > runs/rows.json
```

`check-cases` and `schedule` print the record and plan paths that the next
command takes; `SEED` and `N` come from the pre-registration. Only
`execute` (through `run`) makes model calls. `--cases-dir sample_cases`
runs every step except `execute` without any private task.
[Judge the first round](#judge-the-first-round) turns the rows into the
result.

### Build the stack images

`build --only stacks` builds three images from
[`stack_image/Dockerfile`](stack_image/Dockerfile):

- `citry-agent-eval-base:local`: Python 3.12, Node.js, Claude Code
  2.1.327, git and ripgrep, Chromium, every package that both starters pin
  at the same version (Django, pytest, Playwright, ruff, pyright and the
  rest), and a separate environment at `/opt/grader` for the hidden checks.
- `citry-agent-eval-django:local` and `citry-agent-eval-citry:local`: the
  base plus the rest of that starter's `requirements.lock`.

The build context is a temporary directory with only the Dockerfile,
[`stack_image/record_versions.py`](stack_image/record_versions.py), both
starters' lock files, the pins the two locks share, and the acceptance
suite's own pins. No starter code and no task enters an image. Each image
writes its packages, its Chromium build and its tool versions to
`/opt/agent-eval/versions.json`, which every attempt copies.

`prepare`, `schedule`, `check-cases`, `preflight` and `grade-patch` check
that both stack images are built on the base image, layer for layer, and
every record keeps the IDs of all three.

The hidden checks run from `/opt/grader`, the same on both sides, so
neither starter's packages can change how the checks run. Its pytest and
Playwright are the versions both starters pin, so the agent's own browser
tests and the hidden checks use the same Chromium.

### Prepare an attempt

`schedule` prepares every attempt of a batch, and `prepare` prepares one:

```sh
python run.py prepare --agent claude --stack django \
  --cases-dir sample_cases --task footer \
  --model claude-sonnet-5-5 --effort medium \
  --max-input-tokens 12000000 --max-output-tokens 150000
```

Each attempt's directory holds:

- `workspace/`: a copy of the files git tracks in `starters/STACK/`, so a
  database or cache left in your checkout stays out. Its `CLAUDE.md` holds
  only `@AGENTS.md`, which Claude Code reads (see
  [Settings each trial gets](#settings-each-trial-gets)).
- `prompt.md`: the fixed instructions in
  [`first_round_prompt.md`](first_round_prompt.md), then the task's
  `task.md`. Both stacks get the same text. Neither the instructions nor
  any `task.md` may name a framework; a test and `prepare` check that.
- `run.json`: the stack, task, model, effort, caps, the three image IDs,
  and the hashes of the prompt, its template, the starter, the task
  directory and the grader. The export and grading copy the starter from
  the checkout again, and stop if it no longer matches its hash: grade
  from the checkout the attempt was prepared in.

The task's hidden checks and patches stay in the task directory. Nothing
from it enters the attempt's directory or the agent's container.

Without `--timeout`, an attempt has the design's 25 minutes. For the first
round, `prepare` and `schedule` refuse to start without
`--max-input-tokens` and `--max-output-tokens`. The caps count tokens as
[Time and token caps](#time-and-token-caps) describes.

When an attempt ends, whether it finished, hit a cap or crashed, `run`
(which `execute` calls) exports the change into `patch/`:

- `changes.patch`: `git diff --binary` of the final workspace against the
  starter, with new, deleted and binary files;
- `files.txt`: each changed file and how it changed;
- `export-warnings.log`: files the export could not read, if any.

The export runs in its own container with no network. It builds a new
repository from the clean starter and stages the agent's files against it,
so it never reads the workspace's `.git`, which the agent could have
rewritten, and the host never runs git on the agent's files. Files that a
`.gitignore` in the final workspace names (the database, caches) stay out,
as they would from a commit. A source file the agent lists in a
`.gitignore` is left out too, so it is not graded, and so are the files of
a folder that holds its own `.git`; `export-warnings.log` names each such
folder. If git cannot read a file, the export fails rather than leave the
file out, and the attempt cannot be graded (see `patch.status` in
`run.json`).

### Grade an attempt

`execute` grades each attempt after it ends; `grade DIR` grades one.

1. A container from the attempt's stack image, which runs only git,
   copies the clean starter, applies the patch with `git apply`, and puts
   back the starter's own `start.sh`, so the agent cannot change how its
   app starts. Every other file is the agent's, including the models,
   migrations and fixture data, since a task can need a new field.
2. A second container from the same image, with no network and no
   writable folder from the host, copies that tree and runs `start.sh`: a
   fresh SQLite database, the migrations, the fixture data, and the server
   on port 8000.
3. The harness asks for `/login/` inside that container until it answers
   200, for up to 120 seconds. An app whose process exits, or that does
   not answer in time, gets two more fresh starts. If none answers, the app
   did not start.
4. A third container from the base image shares the app container's
   network, so the app at `http://127.0.0.1:8000` is the only thing it can
   reach. It runs the task's hidden checks from `/opt/grader` with the
   grader's pytest plugin,
   [`first_round_grader/plugin.py`](first_round_grader/plugin.py), which
   accepts every browser dialog and records each uncaught browser error
   and each page load.
5. Every requirement that failed runs twice more, each time on a freshly
   started app, and fails when it failed in 2 of the 3 tries. A
   requirement that passed in some tries and failed in others is flaky;
   the row lists them.

One run of the checks may take 900 seconds; a check that has not finished
by then fails, and the checks that finished keep their results.

A requirement passes when every check marked with it passed. One more
requirement, `no-uncaught-browser-errors`, fails when any check saw an
uncaught exception or unhandled promise rejection (Playwright's
`pageerror`); console messages do not count. When it fails, the checks
that saw the errors are the ones run again.

The design counts an app that does not start, or where every page fails,
as failing every requirement. So does the harness, for a patch that does
not apply, an app that does not start, and an app where every page the
checks loaded, apart from the login page, answered with an HTTP error. The
row says which (`patch_applied`, `app_started`, `every_page_failed`).

Checks that do not load, a check without exactly one known requirement
marker, or a run that writes no report stop grading with an error. Those
are grader or harness failures, not the agent's.

`execute` grades only the statuses `completed`, `timeout` and `token_cap`.
Any other status may be the agent's doing (a broken command) or the
infrastructure's (a usage limit, an outage), so `execute` stops the batch
and `grade` refuses it. Decide before grading: `grade --agent-caused`
scores it and marks the row, and `rerun` (below) runs it again.

Some statuses are infrastructure failures by the design, so `grade`
refuses them even with `--agent-caused` and they can only be rerun:
`contaminated`, `interrupted` (a person stopped the harness), and the
harness errors `harness_error`, `preflight_error` and `cleanup_error`.
Until the pre-registration lists the log signals that mark an
infrastructure failure, decide the other statuses from the status and
`stderr.log`.

`grade/result.json` holds every try, and `row.json` the attempt's row.

### Read result rows

`report` prints one row per attempt, graded or not:

| Field | What it holds |
|---|---|
| `id`, `task`, `stack`, `model`, `effort` | What ran |
| `stage`, `plan`, `order`, `block`, `repetition`, `seed` | Which batch it belongs to, and where it ran in it |
| `status`, `contaminated` | How the attempt ended (see [Run a Claude Code trial](#run-a-claude-code-trial)) |
| `finished` | The [finished rule](#what-counts-as-finished) |
| `cap_fired` | Which cap stopped it, if any |
| `started_at`, `elapsed_seconds` | When it started and how long it ran |
| `usage` | Tokens per kind |
| `tokens` | All tokens: input, cache reads, cache writes and output |
| `graded` | False when the attempt was stopped, contaminated or not graded yet |
| `patch` | The export: its status, size, hash and warnings |
| `patch_applied`, `app_started`, `every_page_failed` | Whether the patch applied, the app answered, and every page failed |
| `all_failed` | Every requirement failed |
| `requirements` | Pass (true) or fail (false) per requirement |
| `tries` | Each requirement's result in each try |
| `failed`, `flaky` | The requirements that failed, and those that both passed and failed |
| `flake_reruns` | How many extra runs grading needed, 0 to 2 |
| `failed_share` | Failed requirements divided by all requirements; the requirements in one `groups` entry of `case.json` count as one |
| `failed_units`, `units` | The two whole numbers behind `failed_share`, which the analysis divides exactly |
| `rerun_of` | The id of the attempt this one reran |
| `rerun_by`, `rerun_reason` | The rerun that replaced this attempt, and the reason given for it |
| `missing_reason` | The reason given to `run.py missing` for a rerun that failed for an infrastructure reason too |
| `scored_as_agent_caused` | True when a person scored an attempt that ended outside `completed`, `timeout` and `token_cap` |
| `images`, `prompt_sha256`, `case_sha256`, `grader_sha256`, `claude_code_version` | What it ran with |

### Write a case directory

The six tasks, their hidden checks and their patches stay private until
the results are published, so they live outside this repository and are
passed with `--cases-dir`. Each task is one directory:

```text
TASK/
  task.md              the task text, the same for both stacks
  case.json            requirements, groups and known-bad patches
  tests/               the hidden checks (pytest and Playwright)
    conftest.py
    test_*.py
  reference/
    django.patch       a reviewed solution for each stack
    citry.patch
  known-bad/
    django/NAME.patch  patches the checks must reject
    citry/NAME.patch
```

`case.json`:

```json
{
  "requirements": {
    "footer-on-project-list": "The project list shows the footer."
  },
  "groups": [],
  "known_bad": {
    "django": [
      {"patch": "known-bad/django/list-page-only.patch",
       "must_fail": ["footer-on-project-page"]}
    ],
    "citry": [
      {"patch": "known-bad/citry/list-page-only.patch",
       "must_fail": ["footer-on-project-page"]}
    ]
  }
}
```

- Task directory names and requirement ids are lower-case letters, digits
  and hyphens.
- `task.md` names no framework, since both stacks get it.
- `known_bad` needs at least one patch per stack. `must_fail` names
  requirements from the list, or `no-uncaught-browser-errors`.
- `groups` lists requirements that share one root cause; each group counts
  once in `failed_share`.
- Each check carries exactly one `@pytest.mark.requirement("ID")`, and
  each requirement has at least one check.
- The checks read the app's address from `BASE_URL` and must pass when run
  alone on a fresh app, because a failed requirement is run again on its
  own. They leave dialogs and `pageerror` to the grader's plugin.
- Patches are `git diff --binary` output against the starter, as the
  export writes them. `grade-patch --cases-dir DIR --task TASK --stack
  STACK --patch FILE` grades one while you write it.
- No symbolic links anywhere in the directory.

Every command that reads a task directory stops with a message naming the
first rule it breaks.

[`sample_cases/footer/`](sample_cases/footer/) is a public example built
only to test the harness, not one of the six tasks. It asks for a footer
on every page, with a reference and two known-bad patches per stack: one
that adds the footer only to the project list, and one that adds a script
that throws.

### Check cases and starters

`check-cases` grades every task's patches:

- every reference patch must pass every requirement on its stack, with no
  flaky requirement, once with the attempt's 2 CPUs and once with fewer
  (`--slow-cpus`, 0.5 by default), so the checks also pass on a slow
  machine, as the design asks;
- every known-bad patch must fail each requirement it names.

It writes a record with the hashes of the tasks, the starters, the grader
and the image IDs. `schedule` and `execute` refuse to start unless that
record passed for the same tasks, starters, images and grader.

Each time `execute` starts attempts, it first runs `preflight`, which you
can also run on its own:

1. [`starters/test_shared_files.py`](starters/test_shared_files.py): the
   files both starters share are the same, byte for byte.
2. `ruff check` and `ruff format --check` on the
   [acceptance suite](starters/acceptance/README.md), the browser tests
   every starter must pass.
3. The acceptance suite against each starter, started fresh as grading
   starts it, with one new static file added first.

If any of these fails, no attempt starts.

### Order and pace a batch

`schedule` prepares every attempt of a batch at once, without a model
call: `--attempts-per-task` attempts per task on each stack. It shuffles
them with `--seed` in blocks that each hold both stacks of one task, so the
two sides of a task run close in time. Inside each block, the order of the
two stacks is shuffled too. `--stage` (`calibration`, `pilot` or `scored`)
goes into every row.

The runs spread over several of the subscription's usage windows, the
periods after which its usage limit resets. `execute` starts at most
`--attempts-per-window` attempts in any span of `--window-hours`, counted
from each attempt's recorded start, and only whole blocks, so the number
must be a multiple of 2 (a block holds two attempts). Run `execute` again in the next window. When the
budget is used up, it says when the next block can start. A block that a
stopped batch left half done finishes first.

### Rerun a failed attempt

The design gives an attempt that failed for an infrastructure reason (a
usage limit, an outage, a harness crash, a contaminated start) one logged
rerun:

```sh
python run.py rerun runs/ATTEMPT --reason "usage limit reached" \
  --plan runs/plan-ID.json
```

The new attempt has the same settings and images, takes the old one's
place in its block, and records `rerun_of` and the reason. The old
attempt's start still counts against the usage window.

`rerun` refuses an attempt that has not ended, one already graded (the
decision comes before the grade), one that ended `completed`, `timeout`
or `token_cap` (`execute` grades those, so the design scores them), one
that is itself a rerun, and one already rerun. Without `--plan`, the new attempt is in no
plan, and the old start no longer counts against the window. See
[Grade an attempt](#grade-an-attempt) for when to rerun and when to grade
with `--agent-caused`.

If a rerun fails for an infrastructure reason too, the design reports
the attempt as missing. A contaminated rerun, or one that ended with a
harness error, counts as missing without a command. For an `interrupted`
rerun, or one that ended `agent_error` or `incomplete`, decide before
grading: grade it with `--agent-caused` (not for `interrupted`), or
record it as missing with the reason:

```sh
python run.py missing runs/RERUN --reason "provider outage"
```

`missing` refuses an attempt that is not a rerun, one that has not
ended, one that ended `completed`, `timeout` or `token_cap`, and one
already graded; `grade` refuses a rerun reported missing.

### Judge the first round

[`first_round_analysis.py`](first_round_analysis.py) applies the
design's [win rule](../../docs/design/ai_development_benchmarks.md#what-counts-as-a-win)
and [calibration rule](../../docs/design/ai_development_benchmarks.md#calibration-picks-the-models)
to the rows `report` prints. It uses only Python's standard library and
makes no model or Docker calls.

A setting is one model at one effort level, written `MODEL/EFFORT`. The
headline setting is the one whose result the round reports; calibration
picks it. Run `calibration` on the calibration rows and `verdict` on the
scored rows:

```sh
python first_round_analysis.py calibration runs/rows.json \
  --out runs/calibration
python first_round_analysis.py verdict runs/rows.json \
  --out runs/result --headline claude-sonnet-5-5/medium \
  --seed PERMUTATION_SEED --tasks TASK ... --attempts-per-task 6
```

`PERMUTATION_SEED`, the task names and the attempt count come from the
pre-registration. Each command writes `analysis.json`,
with every number the rules read, and `summary.md`, the same result as
tables.

`calibration` reads the rows whose `stage` is `calibration`; `verdict`
reads `scored` rows, or `pilot` rows with `--stage pilot`. Two options
choose among a stage's rows:

- `--plan plan-ID` (repeatable) keeps only rows whose `plan` matches.
- `--leave-out plan-ID:TASK` (repeatable) drops one task's rows from one
  plan.

The design voids a task when the audit finds a grader bug, runs it
again, and reports the headline both ways. With the first run in
`plan-A` and the second in `plan-B`, `--plan plan-A` gives the original
headline and `--leave-out plan-A:TASK` the corrected one. Without one
of these options, the script stops when one task's attempts were graded
with different task, grader, image or starter hashes. A `--leave-out`
that matches no row stops it too, so a mistyped plan cannot leave the
rows in.

#### How the script counts attempts

The design plans a fixed number of attempts per task and side, 6 in the
scored runs; the script calls each one a place. Before computing
anything it fills each place:

- A graded attempt is scored.
- An attempt that `rerun` replaced was an infrastructure failure. Its
  graded rerun is scored in its place. The report counts reruns per
  side, by the reason given and by the status the replaced attempt ended
  with, and counts contaminated attempts separately.
- A rerun that counts as missing (see
  [Rerun a failed attempt](#rerun-a-failed-attempt)) leaves its place
  missing, and so does a place that `--tasks` and `--attempts-per-task`
  expect but no row holds. The scored stage needs both options, so a
  task that never ran counts as missing instead of vanishing.

The script stops with a message, instead of guessing, for an attempt
that has not ended, is not graded yet, still waits for a decision
(grade, rerun, or `missing`), ended `completed`, `timeout` or
`token_cap` but was rerun or reported missing, or was graded although
it ended with an infrastructure status or was reported missing.

#### What decides the outcome

`verdict` judges each setting on its own and never combines settings. A
setting gets `no result` when more than 10% of its places are missing,
or when a task has no scored attempt on one side, since the
task-averaged mean needs a mean for every task. Otherwise the design's
four rules decide, in each direction:

1. The side's mean is at least 30% lower than the other side's, and at
   least 5 points lower.
2. The one-sided permutation test gives p < 0.05. The test shuffles
   which side each attempt belongs to, within each task, and counts how
   often the shuffled gap is at least as large as the real one.
3. The side's mean is strictly lower on at least 3 tasks.
4. Rule 1 still holds with any one task left out.

When all four hold for Citry, the outcome is `Citry left fewer bugs`,
with `, at a cost` added when the cost check fails: Citry's finish rate
more than 10 points lower than Django's, or its median tokens or median
time more than 25% higher. The same rules with the sides swapped give
the two Django outcomes. Anything else is `no demonstrated difference`.

The rules compare exact fractions, so a mean exactly 30% lower, or
exactly 5 points lower, meets that threshold. The permutation test runs
the design's 10,000 shuffles from `--seed`, so the same rows and seed
always give the same p. The thresholds the design fixes are constants
at the top of the script.

#### The fields of `analysis.json`

For each setting:

| Field | What it holds |
|---|---|
| `outcome`, `reason` | The design's outcome, and why a setting got `no result` |
| `attempts` | Places, scored attempts, missing attempts, and the missing share |
| `sides.*.infrastructure_reruns`, `rerun_original_statuses`, `contaminated`, `missing_causes` | What each side lost before scoring, and why |
| `sides.*.did_not_start` | Attempts whose patch did not apply, whose app did not start, or where every page failed; each counts as every requirement failed |
| `sides.*.clean` | Attempts that passed every requirement |
| `sides.*.flake` | Requirement results that passed in some tries and failed in others, and their share of all requirement results |
| `sides.*.spread`, `per_task.*.*.spread` | The distribution of failed shares: mean, sample standard deviation, quartiles, smallest and largest, and how many attempts had each share |
| `means` | Each side's task-averaged mean: attempts averaged within a task, then the tasks averaged |
| `per_task` | Each task's mean per side, and Django's minus Citry's |
| `permutation` | Draws, seed, how many shuffles reached the real gap in each direction, and p |
| `leave_one_out` | Each side's mean with one task left out, and whether rule 1 still holds |
| `cost` | Finish rate, median tokens and median time per side, over its scored attempts |
| `directions.citry`, `directions.django` | Rules 1 to 4 and the cost check with that side as the one with fewer bugs; `rests_on_one_task` is true when rules 1 to 3 hold and rule 4 does not |

At the top level, `headline_outcome` is the headline setting's outcome,
`settings_disagree` is true when another setting's outcome differs (the
headline result stands as it is), `filters` records `--plan` and
`--leave-out`, and `provenance` holds the SHA-256 of the script and of
each input file. With `--stage pilot`, `pilot` says whether at least 10
of the headline setting's attempts passed every requirement (the design
then adds every reserve requirement), and whether more than 10% of the
attempts reached the token cap.

#### Calibration

`calibration` gives each setting's clean rate: the share of its scored
attempts that passed every requirement, pooled over both sides, with the
clean and scored counts per side beside it. `pick.rule` names the step
of the design's rule that decided, with `pick.headline` and
`pick.second`; when the rule picks no pair, `pick.action` says what the
design does next. `--ladder` takes the settings weakest first; without
it the script uses the design's ladder, its four settings from weakest
to strongest. It stops when a
ladder setting has no scored attempt or a row's setting is not on the
ladder. `token_cap` says whether more than 10% of the attempts at the
two chosen settings reached the token cap.

## Prepare the pilot or a larger comparison

The default plan has two tasks, two conditions, and two repetitions, shuffled
with a recorded seed. Preparing it makes eight application directories and
a plan file without starting any agents:

```sh
python run.py plan --model YOUR_MODEL --seed 17
```

Execute the printed plan path to run and grade its trials sequentially:

```sh
python run.py execute runs/plan-PLAN_ID.json
```

The default per-trial limit is 900 seconds. Eight trials can therefore use
up to about two hours of agent time, plus setup and grading. `execute` starts
real model calls using the authenticated account. A timeout or a token cap
remains in the results and is graded; any other status, such as an
authentication or harness error or a `contaminated` Claude Code trial, stops
the batch for inspection.
Trials cannot be resumed or silently overwritten. Prepare a fresh trial for
a retry and retain the failed record.

To compare all entry points and instruction forms explicitly:

```sh
python run.py plan --model YOUR_MODEL --cases cards browser \
  --arms homepage llms full guidance skill inline skill-auto \
  --repetitions 2 --seed 17
```

This larger plan has 28 trials. It is optional; use the pilot to decide which
comparisons are worth running. Keep `events` for a later task if you revise
the skill after seeing pilot results.

| Condition | What differs from the shared task prompt |
|---|---|
| `homepage` | A pointer to `https://citry.dev/` |
| `llms` | A pointer to `https://citry.dev/llms.txt` |
| `full` | A pointer to `https://citry.dev/llms-full.txt` |
| `guidance` | The index plus a short instruction to fetch relevant pages, check the version, and verify the result |
| `skill` | The index plus an explicitly invoked `citry-consumer` skill |
| `inline` | The index plus the exact skill body pasted into the prompt |
| `skill-auto` | The index with the skill installed for automatic discovery |

In a Codex trial, every condition may discover other public documentation.
A Claude Code trial reaches only the hosts under
[Allowed hosts](#allowed-hosts). The comparison
measures the starting instruction, not exclusive access to a particular URL.
The skill is an experimental candidate, not an established best practice.
Its body is the single source for the `inline` condition.

## Tasks and grading

| Case | Required behavior | Automated checks |
|---|---|---|
| `cards` | Typed product cards with slots, safe text, prices, and fallback content | 6 |
| `browser` | Two independent Alpine counters served by FastAPI | 3 |
| `events` | Plan selection through Python Citry Events and rendered updates | 3 |

The task files state entrypoints and selectors so agents know the observable
contract. Grading uses fresh containers with no outbound network, a read-only
submission, and graders mounted only after the agent container is gone.
The host requires the expected number of successful tests in JUnit output.
Unfinished starters are negative controls; references establish that the
tasks are solvable with the installed public package.

Automated behavioral success does not prove every requested implementation
choice. Review source for the checks described in
[`grading/README.md`](grading/README.md), particularly reusable components
and typed Python Events. Grading is designed for ordinary coding agents,
not hostile code attempting to tamper with its evaluator from inside a
submitted application. The agent receives no hidden-test feedback during a
timed trial.

## Read results

```sh
python run.py report > runs/report.json
```

Each trial keeps:

- `workspace/`: the agent's application, tests, and initial Git commit;
- `prompt.md` and `run.json`: exact instructions, input hashes, model, effort,
  image ID, status, wall time, and token usage when the agent reports it;
- `container.json` and `versions.json`: actual mounts and installed tools;
- `events.jsonl`, `stderr.log`, and `final.md`: raw events, diagnostics, and
  the final agent message;
- `grade/`: test output, JUnit details, and the recorded behavioral result.

An exit code of zero means the agent finished, not that the application
passed.
Missing usage is unknown, not zero cost. Compare failures and timeouts alongside
successful runs; do not calculate efficiency only for successes. The harness
records total agent time, not time to the first working implementation. Review
the transcript to classify retrieval failures, truncation, invented APIs,
skill activation, and verification attempts. It does not infer those judgments
from keyword counts or convert tokens into a monetary estimate.

This first setup tests **live public documentation** with a fixed package.
The task prompts state Citry 0.4.6, but root documentation can evolve. Use the
trial's UTC start and finish times and the retrieved URLs visible in its
transcript when investigating a mismatch.
Do not describe these runs as a frozen-documentation experiment. A controlled
documentation snapshot would require a separate serving and retrieval setup.

Compare matched tasks under the same model, effort, image, and time limit.
The pilot diagnoses failures; it does not establish statistical significance.
If guidance fixes repeated failures, validate it on a task not used to tune it
before deciding to maintain a dedicated skill.

## Recover from an interrupted harness

An ordinary timeout or Ctrl-C stops the trial container and saves its status.
If the host process or Docker daemon dies abruptly, inspect the recorded ID
and remove that trial's `citry-eval-ID` container before grading or retrying.
Its private credential volume is `citry-eval-ID-home`. The host lock is
`runs/.active/owner` and contains the owning trial ID. Clear that lock only
after confirming its container has stopped. Log in again if refreshed
credentials could not be saved. Preserve the incomplete result and prepare
a new trial; it is not a valid completed sample.

A Claude Code trial also leaves a proxy container, a network and a lock.
`ID` is the trial's `id` in `run.json`, such as `cards-llms-1a2b3c4d5e`.
Remove the trial container `citry-eval-ID` and the proxy container
`citry-eval-ID-proxy`, then the network `citry-eval-ID-net`. Delete the run
directory's `.running` folder only after both containers are gone, and
prepare a fresh trial instead of running that directory again.

The default `runs/` directory is Git-ignored. If using `--out` elsewhere,
choose a private directory outside version control. Credentials can be
removed after all trials stop with:

```sh
docker volume rm citry-agent-eval-auth
```
