# Test how agents build with Citry

This harness compares documentation entry points and a small consumer skill.
Each trial gives an agent (Codex, or Claude Code with `--agent claude`) an
application task in a fresh Docker container. The application directory is a
host volume, so its files remain available after the agent exits. The host
records the prompt, timing, events, and grades. Claude Code trials also run
behind their own network filter, with token caps and a check of what Claude
Code loaded; see [Run Claude Code](#run-claude-code).

The [September 2026 public record](results/2026-09-agent-docs/README.md)
contains 40 completed runs, their exact prompts, selected measurements and
grades, and instructions for repeating the procedure. It reports results
across three tasks and two models, with the limits of that comparison.

The agent image contains public packages and tools. Its build context is only
[`image/`](image/), with an explicit file allowlist. Citry's checkout,
contributor instructions, reference solutions, other trials, and graders are
absent from the agent container. Only the trial's `workspace/` is bind-mounted.
The selected skill is copied there for the two skill conditions.

## Build and verify

Requirements: Docker with a running Linux engine and host Python 3.10.0 or later.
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

`verify` makes no model calls and uses disposable fake credentials. It tests
the actual container mounts, login-before-timing order, timeout cleanup,
positive reference solutions, and failing unfinished submissions. It also
checks that submission files cannot replace pytest or load their own pytest
configuration. For Claude Code it checks the network filter, the token caps,
the start-event check, the transcript records and parallel runs (see
[What `verify` proves](#what-verify-proves)); the network check needs
internet access. Docker checks run on demand, keeping image builds and
browser startup out of ordinary repository checks.

## Authenticate before starting the stopwatch

This section is about Codex; Claude Code logs in with a token instead (see
[Log in with a subscription token](#log-in-with-a-subscription-token)).
The default Codex login uses a device code. Open the displayed URL in your browser
and complete login before preparing or running trials:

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

## Run one trial

This section runs Codex, the default agent. Choose an available model explicitly. Its identifier is passed unchanged to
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

Claude Code runs headless (`claude --print` with stream-json output) inside
the same trial image. Its version is pinned in
[`image/Dockerfile`](image/Dockerfile). Each attempt starts with nothing from
your own Claude Code setup, reaches the network only through a filter, and
stops at a time or token cap. No step below calls a model until you run
`run` or `execute`.

### Log in with a subscription token

Create a long-lived token on your own machine, then give it to the harness
on standard input:

```sh
claude setup-token
python run.py login --agent claude
```

`login` asks for the token without echoing it, or reads it from a pipe. It
saves the token to `~/.config/citry-agent-eval/claude-oauth-token` with mode
600, or under `$XDG_CONFIG_HOME` when that is set (`--token-file` picks
another path outside this repository). Every
trial reads that file and refuses one that other users can read.

The token reaches a trial only as the `CLAUDE_CODE_OAUTH_TOKEN` variable of
the one `claude` process: the harness puts it in the Docker client's
environment and passes `docker exec -e CLAUDE_CODE_OAUTH_TOKEN`, so it is
not in any command line, record, or `docker inspect` output. The command
also removes `ANTHROPIC_API_KEY` and the other API-key and provider
variables, because Claude Code would use an API key in preference to the
login. The token does not refresh, so it is never written back, and
parallel attempts can share it.

### Prepare and run an attempt

```sh
python run.py prepare --agent claude --case cards --arm llms \
  --model claude-sonnet-5-5 --effort medium --timeout 900
python run.py run runs/cards-llms-RUN_ID
python run.py grade runs/cards-llms-RUN_ID
```

Pass a full model name, not an alias such as `sonnet`: the start-event
check compares it with the model Claude Code reports. `--effort` takes
`low`, `medium`, `high`, `xhigh` or `max`. The `skill` and `skill-auto` arms
install a Codex skill directory, so Claude Code attempts use the other arms.

`plan` takes the same options. `execute --parallel N` runs up to N Claude
Code attempts at once (the default is 1). Each attempt uses 2 CPUs and 4 GB
of memory, so choose N for your machine. Codex trials always run one at a
time, because Codex refreshes its login after each trial.

### What each attempt starts with

| Setting | Value |
|---|---|
| Configuration directory | A new `CLAUDE_CONFIG_DIR` in the container's in-memory home; nothing from your `~/.claude` |
| Settings | A managed settings file written by the harness, mounted read-only at `/etc/claude-code/` |
| Tools | `Bash`, `Edit`, `Glob`, `Grep`, `NotebookEdit`, `Read`, `WebFetch`, `Write` (`--tools`) |
| Removed tools | The sub-agent tool (`Agent`, also called `Task`) and `WebSearch`, also denied by name |
| Permissions | `dontAsk`: any tool call no allow rule names is refused |
| WebFetch | Allowed only for the stack's documentation hosts |
| MCP servers | None: `--strict-mcp-config` with an empty configuration; claude.ai connectors off |
| Plugins and skills | None: built-in plugins switched off, `--disable-slash-commands`, account skill and plugin sync off |
| Memory and history | Auto memory off; `--no-session-persistence` |
| Hooks | Off; rules, hooks and MCP servers from any other settings file are ignored |
| Telemetry | Telemetry, error reporting, auto-update and other non-essential traffic off |

`--setting-sources project` is needed so Claude Code reads the starter's
`CLAUDE.md`. It also reads a `.claude/settings.json` in the workspace, but
the managed settings make Claude Code ignore that file's permission rules,
hooks and MCP servers.

### Network

The trial container joins a Docker network created for that attempt with
no route to the internet, no outside DNS and no access to the host. A proxy
container on the same network (mitmproxy 12.3.1 with
[`proxy/egress_addon.py`](proxy/egress_addon.py)) is its only way out. The
proxy allows:

| Host | How |
|---|---|
| `api.anthropic.com` | Passed through still encrypted, so the proxy never sees the token |
| Citry stack: `citry.dev`, `docs.python.org` | Decrypted and checked per request |
| Django stack: `docs.djangoproject.com`, `htmx.org`, `alpinejs.dev`, `django-htmx.readthedocs.io`, `docs.python.org` | Decrypted and checked per request |

Every current case is a Citry case. The proxy decrypts documentation
traffic because `docs.python.org` and `docs.djangoproject.com` share a
content delivery network with `raw.githubusercontent.com`, and that network
picks the site from the `Host` header: a request to an allowed name with
`Host: raw.githubusercontent.com` would otherwise read GitHub. The proxy
creates a certificate authority for each attempt, the trial trusts it
through `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE` and similar variables, and
the proxy refuses any request whose TLS server name or `Host` header is not
the host the client connected to. Plain HTTP and ports other than 443 are
refused. `api.anthropic.com` refuses requests for other sites, which is why
it can stay encrypted. The proxy logs every decision, with the full URL for
decrypted requests, to `proxy/proxy.jsonl`.

Which layer covers what:

| Traffic | Allowed by | Everything else stopped by |
|---|---|---|
| Model calls | Proxy tunnel to `api.anthropic.com` | Proxy |
| WebFetch | Allow rules `WebFetch(domain:HOST)`; the fetch runs in the container and goes through the proxy | Claude Code permissions, then the proxy |
| Commands the agent runs (`curl`, `pip`, `git`, `npm`) | Proxy only | Proxy and the network with no route |
| WebSearch | Nothing: removed and denied | Claude Code tool list; it runs on Anthropic's servers, where no container filter could reach it |
| claude.ai connectors and synced skills | Nothing | Settings and variables, then the start-event check |

According to its code, Claude Code 2.1.327 fetches WebFetch pages from the
machine it runs on and then sends the text to a small model for a summary,
so the proxy log shows each documentation host it reads. The first real
attempt confirms this in its proxy log. The harness turns off WebFetch's
preflight, which would otherwise send each domain to `api.anthropic.com`
for a safety check.

### Start-event check

The first event Claude Code prints is a `system` `init` event listing the
session's tools, MCP servers, slash commands, skills, plugins, agents and
model. The harness compares every init event with
[`claude_allowlist.json`](claude_allowlist.json) as it arrives. Any name
that is not on the list, another model, a login other than the token
(`apiKeySource` other than `none`), or another Claude Code version marks the
attempt `contaminated`: the harness stops it at once, keeps its records,
reports the findings in `start_event_findings`, and refuses to grade it.
An attempt that ends without an init event is also contaminated. A batch
stops after a contaminated attempt, because the cause usually affects every
attempt.

A chosen tool that does not load is not contamination, but changes what the
agent can do, so the record lists it in `start_event_missing_tools`. Claude
Code turns WebFetch on only after it reads the account's policy from
`api.anthropic.com`, so WebFetch is missing when that request fails.

The allowlist was written by running the pinned Claude Code in the trial
image with a fake token and a proxy that refuses every host, and copying
what its init event listed. The five agents it lists are built in; with the
sub-agent tool removed, none can run. When you change the pinned version,
repeat that and update the file; `verify` runs the same check.

### Caps

Each attempt has a wall-clock cap (`--timeout`, 900 seconds by default) and
two token caps read from the stream as it arrives:

- `--max-input-tokens` (12,000,000 by default) counts input including cached
  input: `input_tokens + cache_creation_input_tokens +
  cache_read_input_tokens` of every model response.
- `--max-output-tokens` (150,000 by default) counts `output_tokens`.

Claude Code prints one `assistant` event per content block and repeats the
response's usage on each, so the harness counts each message id once. When
a cap is reached, the harness stops the container and records the status
(`timeout` or `token_cap`) and `cap_fired` (`time`, `input_tokens` or
`output_tokens`). The check runs after each event, so the totals can pass a
cap by one response. A cap reached on the last response still counts as
reached. Calls Claude Code makes on the side, such as WebFetch summaries,
are not in the stream, so the caps do not count them. The final `result`
event reports usage per model, which the record keeps as `model_usage`.

### Finished rule

`finished` is true only when all of these hold:

1. The attempt ended on its own (status `completed`), before any cap.
2. The final `result` event has subtype `success` and `is_error` false.
3. The final message is not empty and matches none of the patterns in
   `UNFINISHED_PATTERNS` in [`claude_code.py`](claude_code.py), such as
   "not yet implemented", "remaining work", "ran out of time" or "TODO".

The pattern list is fixed in code and errs toward calling an attempt
unfinished. The record keeps the phrase that matched in
`unfinished_statement`.

### Records

Each Claude Code attempt keeps, besides the files listed in
[Read results](#read-results):

- `events.jsonl`: the full stream-json transcript, and `stderr.log`;
- `init.json`: the first init event;
- `proxy/proxy.jsonl`: every proxy decision; `proxy/stdout.log` holds the
  proxy's own messages;
- `claude-config/`: the managed settings and MCP configuration;
- `trust/`: the attempt's proxy certificate and certificate bundle;
- in `run.json`: Claude Code version, model, effort, image and proxy image
  IDs, prompt hash, timings, caps and `cap_fired`, `usage` (counted from the
  stream), `model_usage` and `result_usage` (reported at the end),
  `start_event_findings`, `start_event_missing_tools`, tool-call counts,
  `finished`, and `proxy_hosts` (decisions per host).

The harness removes the token from the transcript, `stderr.log` and the
proxy logs, together with anything shaped like an Anthropic token
(`sk-ant-...`). It also searches the workspace and sets
`token_in_workspace` (with a warning) if the agent wrote the token there.
Keep run directories private: they hold full transcripts.

### What `verify` proves

`verify` runs these Claude Code checks without a model call. A fake
`claude` executable checks what it receives and prints a made-up stream:

- The trial has only its workspace, the read-only managed settings and the
  read-only certificate directory mounted; its configuration directory and
  home start empty; it is on its own network.
- The token arrives in the `claude` process, an API key set in the image
  does not, and the token is missing from every file outside the workspace
  even though the fake prints it in a tool result and on stderr.
- From inside the trial, `https://docs.python.org/` works, while
  `https://github.com/` fails with and without the proxy, a
  `Host: raw.githubusercontent.com` request to an allowed host is refused,
  and direct connections to an outside address and to the host machine fail.
- An output token cap stops the container within seconds and records
  `output_tokens`; the time cap records `time`.
- An init event with an extra MCP server stops the attempt as
  `contaminated`, and `grade` refuses it.
- Two attempts run at once with one token, and both are graded.

The pinned Claude Code itself then runs with a fake token behind a proxy
that refuses every host. Its init event must pass the start-event check,
and the proxy log must show that it asked only for `api.anthropic.com` and
was refused, so nothing reached Anthropic.

### Known limits

- The agent runs as the same user as Claude Code, so it can read the token
  from Claude Code's process. It can send it only to the allowed hosts; a
  documentation request would appear, without the token, in the proxy log.
- The proxy cannot see inside the `api.anthropic.com` tunnel.
- Claude Code can fetch policy and managed settings for the account from
  `api.anthropic.com`. The start-event check sees what those change in the
  tool, MCP, plugin and skill lists, but not changes to permission rules.
- The documentation hosts serve their live pages, which can change between
  attempts.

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
real model calls using the authenticated account. A timeout remains in the
results; an authentication or harness error stops the batch for inspection.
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

All conditions may discover other public documentation. The comparison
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
  image ID, status, wall time, and token usage when emitted by Codex;
- `container.json` and `versions.json`: actual mounts and installed tools;
- `events.jsonl`, `stderr.log`, and `final.md`: raw events, diagnostics, and
  the final agent message;
- `grade/`: test output, JUnit details, and the recorded behavioral result.

An exit code of zero means Codex finished, not that the application passed.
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

A Claude Code trial also leaves a proxy container `citry-eval-ID-proxy`, a
Docker network `citry-eval-ID-net`, and a lock directory `.running` inside
its run directory. Remove the two containers first, then the network.

The default `runs/` directory is Git-ignored. If using `--out` elsewhere,
choose a private directory outside version control. Credentials can be
removed after all trials stop with:

```sh
docker volume rm citry-agent-eval-auth
```
