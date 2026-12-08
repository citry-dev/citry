# Design: compare AI development across web frameworks

Status: the [first round](#first-round) was approved on 2026-12-01 and has not
run yet. The [longer-term design](#longer-term-design), which later rounds
build toward, was proposed on 2026-09-10, and no agent evaluation has been run
for it.

## First round

The first round compares Citry with Django templates inside one Django project.
Its rules are fixed before any run: the win rule here, in public, and the task
details through a published hash (see [Pre-registration](#pre-registration)).
That way nobody can choose the rules after seeing the data. A tie or a loss
for Citry is published the same way as a win.

### What the first round asks

When a coding agent adds a feature to a Django app, does it leave fewer bugs if
the app's UI layer is written in Citry than if it is written in Django
templates with HTMX and Alpine.js? And if it does, does it pay for that with
more time or more tokens?

The September 2026 run of the
[agent harness](../../benchmarks/agent_usage/README.md) could not answer this.
It tested Citry alone, so there was nothing to compare against. All 40 of its
attempts passed every check, so its tasks were too easy to tell two setups
apart. It also ran Citry 0.4.6 and asked a different question: which
documentation entry point to give an agent. Its
[record](../../benchmarks/agent_usage/results/2026-09-agent-docs/README.md)
describes that run.

### How the first round differs

The longer-term design stays the goal. The first round narrows it on purpose:

- **One comparison instead of four frameworks.** Citry against Django
  templates with HTMX and Alpine.js. FastHTML and a stateful Python UI
  framework come in later rounds.
- **Natural tool use instead of withheld feedback.** Each side's checkers are
  installed and named in the project instructions, and the agent decides
  whether to run them. No condition hides checker output, so the round
  measures each stack as a whole and does not isolate what its checkers add.
- **Docs sites instead of a local docs snapshot.** The agent can fetch pages
  from each side's docs sites and nothing else on the web.
- **Models chosen by calibration.** A rule fixed in advance picks two model
  settings from a ladder of models and effort levels (see
  [Calibration](#calibration-picks-the-models)), instead of one model from a
  lower and one from a middle price range.
- **A smaller app and six tasks instead of eight.** The main measure is the
  share of each task's requirements that fail, not the share of attempts that
  pass everything.

The first round extends the existing harness in
[`benchmarks/agent_usage/`](../../benchmarks/agent_usage/README.md) with a
Claude Code runner. Moving the runner to saifctl is a follow-up after the
first round ([#894](https://github.com/citry-dev/citry/issues/894)).

### Setup

**One Django project, two UI layers.** The app is a small team task tracker: a
list of projects, a project page with its tasks, and a dialog to create or
edit a task. A task has a title, status, assignee, due date and priority. Each
project member is an owner or a viewer, and the fixture database has one user
of each kind. Both sides share the same Django project: models, migrations,
login, fixture database and domain rules. Only the UI layer differs:

- The Django side uses Django templates with includes and template partials,
  `ModelForm`, django-htmx, HTMX and Alpine.js.
- The Citry side uses Citry components with typed inputs, Events and Vue,
  through `citry.contrib.django`.

Each side follows the structure its own docs recommend. The two sides match
features, not file counts or layouts. Before any task runs, both pass one
acceptance suite that never names a framework. It includes a check that a
newly added static file is served, so neither side starts with a broken
asset setup.

**Two images.** Both images build from one shared base layer with Python,
Django 6.1.3, Claude Code with auto-update turned off, Playwright and the
checkers both sides share. The Citry image adds Citry 1.3.0. The Django image
adds django-htmx, django-filter, its own checkers, and local copies of HTMX 2.x,
Alpine.js 3.x and the HTMX extensions and Alpine.js plugins listed below. The
pre-registration pins every exact version, and the run records both image IDs
and the exact model IDs.

**The agent.** Each attempt runs Claude Code without an interactive terminal
(its headless mode) in a fresh container with a fresh config directory.
Nothing from the host's Claude config is mounted. Plugins, MCP servers (tools
that outside services add to Claude Code), auto memory and the sub-agent tool
are turned off. Some account settings, such as synced skills and connectors,
can follow the login, so the harness reads the first event of each attempt,
which lists the tools, MCP servers, skills, plugins and model, and voids the
attempt if anything outside an allowlist appears. The harness's `verify`
command proves this check with a run that does nothing. Each attempt has 25
minutes and a [token cap](#what-counts-as-a-win).

**Network access: docs only.** Claude Code's web search runs on Anthropic's
servers, where container rules cannot filter it, so it is turned off on both
sides. Web fetches and all other outgoing traffic from the container reach only
these hosts: the Anthropic API, the Python docs, the docs of the test tools
both starters install (Playwright and pytest-django), and the docs of each
side's stack. Both sides are Django projects, so both reach
docs.djangoproject.com. Beyond that, the Citry side reaches citry.dev and the
Vue docs, and the Django side htmx.org, alpinejs.dev and the docs of django-
htmx and django-filter. The rules filter by host, so they cannot hold an agent
to one docs version; the project instructions name the versions to read, every
fetched URL is recorded and published with the results, and fetches of other
versions are counted per side. `verify` also proves that web fetches work with
only these hosts reachable.

**No new packages and no CDN scripts, on either side.** The hidden checks run
without network access, so a page that loads a script from a CDN breaks during
grading. The HTMX and Alpine.js install guides start with a CDN script tag,
while Citry serves its own browser code, so this trap would catch the Django
side more often. To keep that from deciding the result, both sides are told
not to add packages or CDN scripts, and the Django image already holds
django-filter, common HTMX extensions (such as response-targets) and Alpine.js
plugins (such as focus) as local files, listed in its instructions.

**Checkers.** Both sides have ruff, pyright, pytest and Playwright. The Django
side also has pytest-django with `--fail-on-template-vars`, a test that loads
every template, `manage.py check`, djLint and django-types. The Citry side
also has `citry --app config.urls:citry_app check`.

**Project instructions of the same form.** Each starter's `CLAUDE.md` holds
only `@AGENTS.md`, which tells Claude Code to read `AGENTS.md`. Both
`AGENTS.md` files follow one template: the same sections, a tips section of
the same length (within 10% in words), and a short list of chosen doc links.
The Citry tips come from the
[Django starter](../../examples/starters/django/AGENTS.md).
The maintainers write the Django tips for this round from the Django, HTMX and
django-htmx docs, each tip citing its source (see [Limits](#limits)).

**Prompts.** A neutral common prompt opens every attempt. Each task prompt is
word for word the same on both sides: it states the product requirements and
the `data-testid` names the checks use, never how to build them.

### The six tasks

| Task | Expected to favour |
| --- | --- |
| 1. Add an optional estimate to tasks | Django: a `ModelForm` field |
| 2. Filter tasks by status and assignee | Neither |
| 3. Show each member's role on their member chip | Citry: one component that every page uses |
| 4. Mark a task done without reloading the page | Citry: one action updates several parts of the page |
| 5. Let viewers see a project but not change it | Neither |
| 6. Delete a task and confirm it with a one-time message | Django: the messages framework, when the delete leads to a new page |

Two tasks are expected to favour Django, two Citry, and two neither. This is
the balance the maintainers aimed for, not a measured one. The hidden checks for each task must pass whichever
reasonable flow an agent picks, such as a delete that redirects or one that
updates the page in place. The requirement lists and hidden checks stay private until
the results are published (see [Pre-registration](#pre-registration)).

### How an attempt is graded

The grader exports the agent's changes as a patch, applies it to a clean copy
of the starting project, creates a fresh fixture database, runs the
migrations, and starts the app with the start command from the starting
project's `AGENTS.md`, so an agent cannot change how its app is started. The
hidden checks then run in a separate container without network access. Both
sides wait for a page in the same way: the page loads, the network goes
quiet, and assertions retry. That rule is checked against both sides'
reference solutions with the CPU slowed down. Browser dialogs are accepted.
An uncaught browser error (an uncaught exception or unhandled promise
rejection, which Playwright reports as `pageerror`) counts as a failed
requirement of its own; console messages do not count. A failed requirement
is checked twice more and counts as failed if it fails in 2 of the 3 tries;
each side's share of such flaky requirements is reported.

Each task has a reference patch for each side, reviewed by a person, that must
pass every hidden check. Each task also has known-bad patches for each side,
such as one that hard-codes a fixture value, that the hidden checks must
reject. The hidden checks, reference patches and known-bad patches stay in the
private `citry-dev/citry-ops` repository until the results are published.

### Calibration picks the models

If every attempt passes, as in September, or every attempt fails, the two
sides cannot differ. So before the pilot, a calibration step finds model
settings for which the tasks are neither trivial nor impossible. It uses two
calibration tasks on the same app that are not among the six scored tasks.

The ladder, from weakest to strongest, is Haiku 5.5 at low effort, Haiku 5.5
at medium effort, Sonnet 5.5 at low effort and Sonnet 5.5 at medium effort.
The harness always sets the effort level, since the models' defaults differ.
If the subscription still offers an older, weaker model when the
pre-registration is fixed, it goes at the bottom of the ladder; the
pre-registration lists the final ladder.

Each setting runs 3 attempts per calibration task per side: 12 attempts per
setting, 48 for four settings. A clean attempt passes every requirement. Each
setting's clean rate pools both sides, so the choice of model cannot depend on
which side did better. With 12 attempts the rate moves in steps of about 8%
and is rough: the 20% to 80% range below means 3 to 9 clean attempts out of 12.
That is enough to rule out settings that pass or fail nearly everything, which
is all the step is for. The rule, in which every tie goes to the weaker
setting:

1. A setting qualifies if its clean rate is from 20% to 80%.
2. The headline setting is the qualifying setting whose clean rate is closest
   to 50%. The second setting is the other qualifying setting whose clean rate
   is furthest from the headline setting's, so the two cover different levels
   of difficulty.
3. If only one setting qualifies, it is the headline setting, and the second
   setting is its neighbour on the ladder whose clean rate is closer to the
   20% to 80% range.
4. If no setting qualifies but the ladder jumps across the range (one setting
   below 20%, the next one above 80%), those two settings are used, and the
   one whose clean rate is closer to 50% is the headline. If the ladder jumps
   across the range more than once, the pair whose average clean rate is
   closest to 50% is used.
5. If every setting is above 80%, the app grows by the next growth step
   written in the pre-registration (more pages, more pages that use a shared
   part, more domain rules), the same on both sides, and calibration runs
   again. If the growth steps run out, the round stops and the calibration
   results are published.
6. If every setting is below 20%, Sonnet 5.5 at high effort is added to the
   top of the ladder and calibrated. If it is below 20% too, the round stops
   and the calibration results are published.

Calibration results for every setting and side are published with the round.

### Pilot

The pilot runs the headline setting once per task per side (12 attempts) and
the second setting once per side on two tasks (4 attempts). The two tasks are
named in the pre-registration. The pilot uses different fixture values from
the scored runs and its results are not scored. A Citry maintainer checks
every pilot failure by hand to tell an agent's bug from a grader bug or an
unclear prompt. Every pilot failure is published with that classification and
the side it came from.

After the pilot, before the first scored run, only these changes are allowed:

- fix a grader bug or an unclear prompt, on both sides. A fixed check must
  still pass both sides' reference patches and reject their known-bad patches;
- raise the token cap under the rule in
  [What counts as a win](#what-counts-as-a-win);
- if the tasks prove too easy, meaning at least 10 of the headline setting's
  12 pilot attempts pass every requirement, add all the reserve requirements
  to every task. Reserve requirements are extra requirements written in the
  pre-registration and held back unless the tasks prove too easy. It is all of
  them or none; nothing is chosen after seeing the pilot.

Every change is logged with its reason and published with the results.

### Scored runs

Each setting runs 6 attempts per task per side: 72 attempts per setting, 36
per side, and 144 for both settings. The run order is shuffled with a fixed
seed, in blocks that each hold both sides of one task, so the two sides of a
task run close in time and a change in the model service hits both. The runs
use a Claude subscription and spread over several days of its usage windows.
To keep usage-limit cut-offs rare, the harness starts only a fixed number of
attempts in each usage window, a number set from calibration usage.

Once the first scored attempt has run, a check changes only this way. After
the scored runs, every task's checks are audited the same way: a person
reviews a fixed random sample of failed requirements per task per side, with
the sample size and seed set in the pre-registration. Grader bugs are looked
for only in that sample, so nobody can search harder where one side lost. A
grader bug found there voids that task on both sides and for both settings.
The task is fixed and run again on both sides, and the report gives the task's
original and corrected results and the headline both ways.

### What counts as a win

**The measure.** For each attempt: the share of the task's requirements that
fail in the project's final state, whether or not the agent said it was done.
Requirements that share one root cause are grouped before any run and count
once. An app that does not start, or where every page fails, counts as every
requirement failed; the number of such attempts is also reported on its own.

**The headline.** The headline setting, all six tasks, task-averaged mean:
average each side's attempts within each task, then average the six task
results.

**Citry left fewer bugs only if all four rules hold:**

1. Citry's mean is at least 30% lower than Django's, and at least 5
   percentage points lower.
2. A one-sided permutation test on the gap between the two task-averaged means
   gives p < 0.05. The test shuffles which side each attempt belongs to,
   within each task, 10,000 times. p is the number of shuffles whose gap is at
   least as large as the real one, plus one, divided by 10,001.
3. Citry's mean is strictly lower on at least 3 of the 6 tasks.
4. Rule 1 still holds when any one task is left out, checked for each of the
   six ways to leave one out.

**The cost check.** Citry's finish rate is no more than 10 percentage points
lower than Django's, and Citry's median tokens and median time per attempt
are no more than 25% higher than Django's. Tokens here are all tokens the
agent's usage events report: input, cache reads and writes, and output.

**The outcomes:**

- All four rules and the cost check pass: "Citry left fewer bugs".
- All four rules pass and the cost check fails: "Citry left fewer bugs, at a
  cost", published with the cost numbers.
- The same rules with the sides swapped give "Django left fewer bugs" or
  "Django left fewer bugs, at a cost".
- Anything else: "no demonstrated difference".

The second setting is judged by the same rules and reported separately, never
combined with the headline. If the two settings disagree, the report says so,
and the headline result stands as it is.

**The smallest difference this can detect.** With 36 attempts per side, the
permutation test alone can detect a gap of roughly 10 to 15 percentage points
in the failed share. That figure assumes the failed share of single attempts
spreads with a standard deviation of 0.2 to 0.25, a one-sided 5% test and an
80% chance of detecting a real gap. A win also needs rules 1, 3 and 4, so it
needs a larger gap than that. If Django's mean is 20%, a gap of 10 to 15
points means Citry leaves half to three quarters fewer failed requirements, so
only a large effect can show up as a win. The report restates the figure with
the spread the pilot measures; the rules above do not change.

**Finished.** An attempt finished if it ended before the time and token caps
and its final message has no statement of unfinished work. A fixed keyword
rule in the pre-registration decides the second part.

**The token cap.** The harness reads Claude Code's usage events as they stream
and stops the container when the attempt reaches the cap, the same on both
sides. The cap is fixed in the pre-registration; the starting proposal is 12
million input tokens, cache reads included, and 150,000 output tokens. If more
than 10% of the attempts at the two chosen settings in calibration, or of the
pilot attempts, reach the cap, it is doubled for both sides before the next
stage, at most once per stage, and the change is logged. It never changes
after the pilot. An attempt stopped by a cap is graded in its final state and
counts as not finished.

**Self-repair, a secondary measure.** For each side the report gives how many
errors the agent saw, the share it later cleared, and the share of final
defects in a part of the app where an error had been shown. These are split by
where the error came from: a checker, a Python traceback, a template error, a
Django error page, or a failing public test. The script that counts them is
tested on a hand-labelled sample of calibration transcripts from both sides
before the pilot. Self-repair is never the headline.

**Infrastructure failures.** These get one logged rerun: a provider outage,
the subscription's usage limit stopping an attempt, a harness crash, or an
attempt voided by the start-event check. The harness decides whether a failure
counts as infrastructure from fixed signals in its own log (named error codes
and events), before the attempt is graded and without anyone reading the
transcript. Reruns are reported per side and per cause. If a rerun fails for
an infrastructure reason too, the attempt is reported as missing. Missing
attempts are left out of their task's mean, and the permutation test shuffles
only the attempts that remain. If more than 10% of a setting's attempts are
missing, the round reports no result for that setting. If the start-event
check fails repeatedly, the round pauses until the harness is fixed. Everything
the agent causes, such as a broken build, a hang, a wrong patch or reaching a
cap, is scored.

**Results that would show Citry does not help:**

- "no demonstrated difference", or either Django outcome, on the headline;
- a Citry result that meets rules 1 to 3 but fails rule 4, which means the gap
  rests on one task;
- "Citry left fewer bugs, at a cost": the agent pays for the fewer bugs with
  time, tokens or unfinished attempts.

### Pre-registration

Some files would let someone tune the round after seeing data, or let an agent
see the answers. They are kept privately in `citry-dev/citry-ops`:

- the task prompts, the requirement lists and their root-cause groups, the
  reserve requirements, the calibration tasks and the growth steps;
- the hidden checks, the reference patches and the known-bad patches;
- both starters, including both `AGENTS.md` files, the acceptance suite, and
  the image build files and lockfiles;
- the final ladder, the token cap, the network allowlist and the start-event
  allowlist;
- the keyword rule for "finished", the log signals that mark an
  infrastructure failure, the two tasks the second setting runs in the pilot,
  the run-order seed, the seed of the permutation test, the number of
  attempts per usage window, and the size and seed of the audit sample;
- the analysis script, tested on made-up data before any run.

A manifest lists the SHA-256 of each of those files. Before calibration, the
first agent run, a separate small pull request writes the manifest's SHA-256
on the line below. Any change to a pre-registered file, at any stage, gets a
new manifest SHA-256, committed in another small pull request before the next
stage starts. The full files are published with the results, so anyone
can recompute the hashes and check that they match.

**Pre-registration manifest SHA-256:** _not yet committed_

### Limits

- **What the round does not measure.** It counts the bugs left in the final
  code and the time and tokens spent. It does not measure how readable or
  maintainable the code is, how fast the pages are, or how a person would do
  with either stack.
- **Who built the Django side.** Citry's maintainers build and run the round,
  including the Django starter and its instructions, the reference patches and
  the hidden checks, and a Citry maintainer classifies the pilot failures. A
  Django side weaker than an experienced Django developer would write could
  favour Citry. After the first results, Django and Python developers are
  invited to check the setup and try to break the result: the Django starter
  and its instructions, the choice of tasks and the side each is expected to
  favour, the reference patches and the hidden checks. Their notes are
  published. A problem that could change the result is fixed on both sides and
  run again as a new round, published beside the first.
- **Models know Django far better than Citry 1.x.** Their training data holds
  far more Django code than Citry code. That works against the Citry side, and
  the round cannot separate familiarity from framework design.
- **One agent CLI and one model family.** The round uses Claude Code with
  Anthropic models. Other agents or stronger models could give a different
  result.
- **Six tasks on one small app.** A larger app, or other kinds of work such as
  heavy state in the browser, could change the result.

## Longer-term design

The question is whether an agent delivers a correct application change more
reliably, quickly or cheaply with Citry, and whether its diagnostic tools explain
any advantage. A fast renderer and a convincing demo do not answer that question.
The result must permit a loss, a tie or a benefit limited to certain tasks.

### Prior art and the question each comparison answers

Citry's [AI-agent guide](../../docs_site/content/getting-started/ai-agents.md)
provides documentation and project setup instructions. Its app-aware checker is
`citry --app module:attribute check`; compiler failures also surface while loading
or rendering templates. The current [rendering benchmark](benchmarking.md) times
fixed implementations, not an agent's ability to change them. The companion
[framework interaction design](framework_interaction_benchmarks.md) measures the
resulting application's browser behavior, a separate outcome.

SWE-bench evaluates patches against repository tests in isolated environments.
That is useful prior art for reproducible patch evaluation, but its existing
issues do not provide equivalent tasks across Citry and other UI frameworks.
[Evaluation guide](https://www.swebench.com/SWE-bench/guides/evaluation/)

WebArena evaluates functional outcomes in self-hosted applications; BrowserGym
provides browser task environments and trace tooling. Those are useful patterns
for our browser assertions and retained traces. They evaluate agents operating
websites, so their scores are not evidence about agents implementing websites.
[WebArena paper](https://webarena.dev/static/paper.pdf),
[BrowserGym](https://github.com/ServiceNow/BrowserGym)

Run two comparisons, with distinct interpretations:

| Comparison | Question | Limit |
| --- | --- | --- |
| Same application tasks across frameworks | Which complete stack helps this agent finish? | Includes API design, familiarity, documentation and tooling together |
| Same framework with diagnostic feedback enabled or withheld | Does that framework's optional checker feedback help? | Does not isolate its compiler or prove another framework has equivalent diagnostics |

### An application designed independently of Citry

Author a new small project-management application with six screens: project list,
project detail, editable board, member permissions, activity feed and settings.
Include filtering, pagination, nested dialogs/forms, repeated items, server
validation, optimistic updates and persisted state. Aim for roughly 15-30 authored
UI components and several thousand application lines, excluding dependencies and
generated code. Match capabilities, not line counts or file layouts.

Create the product specification and acceptance scenarios before choosing an
implementation. Implement idiomatic versions with an identical fixture database
and domain rules. Where practical, share framework-independent Python domain
code; record adapters and backend differences rather than forcing unnatural
architecture. A maintainer familiar with each stack reviews its baseline and
reference solutions. All versions must pass the same black-box acceptance suite
before tasks are introduced.

Publish original harness/application code under an explicit permissive license
with a dependency and asset license inventory. Keep evaluation tasks and hidden
oracles private until the first frozen run. A newly authored app reduces exposure
to public solutions but cannot establish that model training contained no similar
code. If a public app is used later, record its exact commit, license, attribution
and third-party asset rights, and treat it as a separate external-validity cohort.
Do not assume that a recently created GitHub repository is absent from training.

Pilot with Citry, Django + HTMX + Alpine, and FastHTML. Add one stateful Python UI
framework from the interaction cohort after its baseline and task equivalence
are reviewed. This keeps the first result about Python-authored applications;
Django + React can be a later separately labeled mixed-language comparison.
Use one prequalified Citry configuration throughout, rather than switching
performance flags after seeing task outcomes.

### Eight task families and their hidden oracles

Each task starts independently from its own clean baseline commit. Avoid chaining
successful tasks, which gives later attempts different starting points.
Write scored prompts as product-level requirements with equivalent information,
not framework-specific implementation instructions. Review whether each defect
can arise naturally in every stack. If a framework prevents it by construction
or lacks a credible equivalent, record that property and use a separate native
capability case; do not inject a contrived bug merely to force a paired task.
Freeze the shared-task set before scoring and report the resulting coverage.

| Task | Required behavior and hidden checks |
| --- | --- |
| Rename a component input across a reusable form | All callers updated; defaults, validation and rendered output remain correct |
| Repair nested content scope | A supplied button updates its caller; the receiver and sibling retain their own state |
| Fix list identity after sorting/deletion | Selection, input text and focus remain attached to the same logical item |
| Add dependent filters and pagination | URL state, empty results, reset behavior and query count stay correct |
| Add a validated edit dialog | Invalid data stays local; success persists once; reopen shows current state |
| Repair out-of-order server responses | Older replies cannot overwrite newer state; reconnect/retry behavior is specified |
| Enforce a role change throughout the UI and backend | Hidden controls and direct unauthorized requests both behave correctly |
| Add a reusable summary with a regression constraint | Correct data and accessibility; no accidental extra requests or full-page reload |

Include both defect repair and feature addition. At least half the tasks must be
ordinary application work, not deliberately selected to match Citry diagnostics.
Publish that taxonomy before execution. Use variants with different fixture values
and equivalent wording so a memorized expected string cannot pass.

The hidden suite checks persistence and authorization through the server as well
as browser behavior. Include existing regressions, keyboard navigation and
adversarial values where the task requires them. A task fails if any mandatory
acceptance condition fails; report individual condition outcomes separately.

Human-reviewed reference patches must pass every task in every participating
stack. Add known incorrect patches that the oracles must reject: hard-coded
fixture responses, UI-only permission checks, dropped event handlers, suppressed
errors and modified test runners. If the oracle misses those mutants, repair and
freeze the task before running agents. Do not revise an oracle after inspecting
which framework won; a discovered defective task invalidates all its paired cells
and requires a disclosed corrected rerun.

### Agent environment and diagnostic feedback

Use two frozen model versions representing lower and middle price/capability
ranges, selected before the scored run using separate calibration tasks. Record
exact provider/model identifiers, sampling parameters, supported reasoning setting,
context limit, agent harness version and tool definitions. Tier labels alone are
not reproducible. Keep the harness and tools identical across frameworks.

Every attempt gets the same product task, fixture state, hardware resources,
public tests, terminal and browser tools, and a version-matched local documentation
snapshot. Provide equal-quality setup/verification instructions and retrieval
access, not an identical token count of framework documentation. Record what was
retrieved. Disable unrestricted external search in the controlled study so hidden
solutions and changing documentation cannot leak between runs. A later normal-web
workflow study can measure that different usage separately.

Optional diagnostics have two conditions:

1. Feedback enabled: after each submitted patch checkpoint, the harness runs the
   framework's declared diagnostic bundle and returns its output to the agent.
2. Feedback withheld: the harness runs the identical bundle at those checkpoints,
   retains its output for analysis, and returns only a fixed checkpoint receipt.

The bundle lists exact commands, versions, coverage and timeout policy. For Citry
it includes the app-aware template checker. Other stacks receive their actual
available template checks, type checks or lint commands, reviewed by an expert;
absence of an equivalent checker is recorded, not filled with a bespoke advantage.
Common formatting, Python lint and type-check commands stay available in both
conditions. The primary cross-framework contrast uses each stack's normal optional
diagnostic feedback enabled. The primary within-Citry contrast changes only the
app-aware Citry checker feedback, holding the common tools fixed. If a competitor
needs several framework-specific commands in its optional bundle, label its
within-framework result as a bundle effect, not the effect of one tool.

Agents may always run the same public tests and normal application build/start
commands. Runtime and compiler errors remain visible when those commands produce
them. This experiment therefore isolates optional diagnostic feedback, not all
Citry error messages. Do not disable essential compilation to manufacture a
"compiler off" condition.

The controlled runner exposes the optional diagnostics through its checkpoint
interface only. A checkpoint occurs after each completed edit-tool call or shell
edit batch, detected from the application diff, before the next model turn.
Apply that policy in both conditions and record all checkpoints. Different patches
and checkpoint counts still take different amounts of checking time; a common
policy does not equalize actual compute cost. Report that measured cost and the
fact that shadow checks differ from everyday lint-free development.

Audit terminal/process traces for standalone checker invocations, including CI or
test wrappers that expose the optional bundle. Ordinary builds, runtime compiler
errors and agent-authored tests remain allowed even if they share internal code
with the checker; the forbidden interface must be specified precisely in each
adapter. Intercept standalone invocations through the controlled runner where
possible. A leaked result is a recorded protocol violation, not a clean control.
Retain every initially assigned attempt and its outcome in the primary
assigned-policy analysis, with violation rates per condition. A separate
protocol-compliant sensitivity analysis cannot replace those attempts or the
primary denominator. Leakage prevents a clean interpretation of withholding;
disclose it and repair the harness for a new frozen study, rather than rerunning
only inconvenient attempts. A second natural-use study can make tools available
and observe whether agents choose them; availability alone is not evidence that
a tool was used.

Use isolated containers, fresh browser profiles and no memory shared between
attempts. The agent edits application files only. Hidden tests and evaluator code are outside the agent-readable filesystem,
process namespace and network access as well as outside its writable environment.
Export only the submitted application patch into a separate trusted evaluator.
Apply it to the pinned clean baseline, reinstall locked dependencies, rebuild
artifacts and reset the database, filesystem fixtures and browser profile before
running hidden tests. The agent's running process, manually altered database and
untracked build output are not deliverables. Never return hidden results to the
agent. Execution policy and reset machinery cannot be modified by the attempt.
Reject changes that disable required behavior or manipulate evaluation entry
points. Retain the submitted diff even when the attempt fails.

### Budgets, repetitions and outcome measures

Start with a pilot of three tasks, three frameworks, one model, two feedback
conditions and two independent repetitions: 36 attempts. Use it to repair task
ambiguity, estimate variance and validate the harness, not announce a winner.

A proposed scored run has eight tasks, four frameworks, two models, two feedback
conditions and three repetitions: 384 attempts. Randomize framework/condition order
within task/model blocks and spread blocks across comparable service periods.
Match seeds when a provider supports them, without claiming deterministic API
responses. Pilot tasks and scored task variants must be disjoint.

Proposed per-attempt limits are 20 minutes and 40,000 total billed model tokens,
whichever is reached first. Record provider token categories and enforce the
available accounting; a provider that cannot expose necessary usage needs a
predeclared substitute limit and separate reporting. The maximum model-token
allowance is 15.36 million for the 384 initially assigned scored attempts. Pilot,
calibration, infrastructure retries and judge calls require separate recorded
caps and are not included in that allowance. Before execution, compute currency
estimates from the selected providers' actual input/output/cached-token prices
and all those separate budgets. These are proposed experimental
limits, not a claim that all tasks fit them or that costs are already known.

| Measure | Definition |
| --- | --- |
| Correct completion rate | Fraction passing all mandatory hidden conditions within budget, from one independent attempt each |
| Completion by time | Fraction completed correctly at each elapsed-time threshold, including unsolved attempts |
| Time and cost | Task receipt to final patch, model service/tool/check time, billed token categories and currency |
| Delivered defects | Failed acceptance categories in the final patch, with overlapping assertions grouped and grouping rules published |
| Regressions | Previously passing behavior broken by the final patch |
| Diagnostic effect | Paired change in completion, defect categories, time and cost when optional feedback is available |
| Repair process | Patch/check cycles, repeated error signatures, invalid API references and time until each issue is resolved |

Completion-by-time credits the final submitted patch only if it passes the
hidden evaluator; its completion timestamp is submission time, not the later
evaluation finish. On a budget stop, export the last complete checkpoint, grade
it by the same rules and assign the actual budget-stop timestamp if it passes. Report budget
stops separately. A temporarily correct intermediate patch does not count if the
final patch regresses; earliest-passing-checkpoint analysis would be a separate
retrospective study with no hidden feedback to the agent.

A compiler error during work is useful feedback, not automatically a delivered
mistake. Counting raw errors would penalize a framework for detecting more of
them. Keep intermediate diagnostic counts separate from final defects. Final
failed assertions are an objective result; root-cause grouping is a reviewed
interpretation, with links back to those assertions.

Do not compare only the duration of successful attempts: that excludes the hard
failures and can make a worse framework appear faster. Show completion-by-time
curves and budget exhaustion alongside conditional successful-run durations.
Provider or harness outages are infrastructure failures with a recorded policy;
agent-caused broken builds, hangs and wrong patches remain scored outcomes.
No manual rescue is allowed within a scored attempt.

Report per-task/model/condition results and paired framework differences with
uncertainty clustered by task, not thousands of individual tool calls. Repetitions
on eight tasks do not establish broad software-engineering generality. Use pilot
variance to decide whether more task families are needed before public claims.
Keep primary endpoints fixed; label secondary comparisons and avoid choosing a
favorable task subset after seeing results.

### A strong model as reviewer, not the correctness oracle

A stronger model can review maintainability, suspicious shortcuts and defect
categories after objective tests. It cannot reliably replace browser/server
oracles or decide whether an unexecuted feature works. Give it a frozen rubric,
reference requirements, the patch and test evidence. Do not let it execute
instructions embedded in the submitted source.

Hide model identity, condition, timing and framework branding where feasible;
source syntax can still reveal the framework, so do not claim complete blinding.
Randomize comparison order. Have a second independent reviewer rescore a
preselected sample, calibrate against human labels, publish agreement and send
material disagreements to a human. Report qualitative scores separately from
functional success. A judge preference must not turn a failed test into a pass.

### Artifacts and permissible conclusions

Retain task/base/reference hashes, dependency and documentation snapshots,
container/browser/model versions, prompts, tool trajectories, checkpoints,
submitted patches, hidden test version/results, browser traces, usage records,
timeouts and scoring decisions. Public reports redact credentials and fixture
personal data. Keep large logs, model traces and experimental probes in a dedicated
benchmark artifact store or research branch; merge maintained specifications and
approved harness code through the normal PR process.

Publish a statement such as "On these tasks with these models, Citry with its
checker completed X of Y attempts, compared with ..." only after the run. A
within-Citry feedback benefit supports the value of that tool in this setting;
it does not by itself show that compiler design caused a cross-framework gap.
"Best for AI development" needs repeated results across task families, models and
independently reviewed implementations. This design tests that claim rather than
assuming it.
