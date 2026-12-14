# Personal agents hackathon

Context for any session in this folder. Written 2026-12-13 from the docs of the three host tools. Anything marked "not confirmed" was not verified; check it before relying on it.

## The event

Sunday 2026-12-13, San Francisco, Frontier Tower. Cohosted by Notte, smol machines and traceroot; powered by BuilderBase. The hosts' founders and engineers are in the room, so they are the likely judges.

The brief, as given:

> Spend a Sunday in San Francisco building a personal agent that handles real errands: paying a bill, canceling a gym membership, or disputing an unwanted charge. Then use its traces to make the next run better. Build with a browser from Notte, an isolated microVM from smol machines, and traces and evals from traceroot.

What an entry has to show:

1. A real errand done on the web by an agent.
2. All three tools, each used for what it is for.
3. A second run that is measurably better because of the first run's traces.

## What the owner wants

- Not one of the brief's three example errands (bill, gym cancellation, charge dispute).
- Not the gym-coach app from the other project. This is a fresh build.
- Easy to demo live, and useful to a real person.
- Runs in a browser on sites that do not ban or block agents.
- Uses all three tools.
- Decide and build; do not present option pages. Ask in the thread only when blocked.
- Claude runs on the Max subscription (Claude Agent SDK with the subscription token), not API credits.
- Secrets (API keys) are collected through the secure secret card, never pasted in chat or written into files that get committed.
- No git repo yet; the owner will set it up.

## Idea on the table (proposed, not yet confirmed by the owner)

**Found money.** A person gives a name and the states they have lived in. Agents search each state's unclaimed-property site in parallel, list what is owed, and fill in the claim up to the final submit button, which the person presses.

- Why useful: the state administrators' association (NAUPA) estimates about one in seven Americans has unclaimed property; states returned $4.49 billion in fiscal 2024 (figures via news reports citing NAUPA).
- Why not banned: these are free public government searches. `claimit.ca.gov` loaded for an automated fetch and its robots file blocks only `/mor` and `/docs/`.
- Avoid `missingmoney.com`: it returned 403 to an automated fetch and sits behind Cloudflare.
- Demo: a judge types their own name; the screen shows one live browser per state; a table of matches appears; then version one of the agent against version two on the same dataset (score, steps, time).
- Improvement loop: every state's site differs. The first run on a new state fumbles, the trace shows where, a lesson for that site is saved, the next run reads it.

Not confirmed for this idea:

- Whether California's search form shows a CAPTCHA (the page is drawn by script; the fetch could not see it).
- California's online claim (eClaim) limit: the Controller's releases say $5,000 in one place and $1,000 in another.
- Each site's terms on automated use. Keep it to one person searching their own name.
- Common names return other people's property; the person must confirm the address on each match.

Alternatives considered:

- **Three quotes:** the agent fills quote forms (movers, internet plans) and a Notte persona's inbox collects the replies. Some sites' terms may not allow an alias contact.
- **Data-broker removal:** opt-out requests on people-search sites, confirmation emails read from a persona inbox. Best fit for Notte personas, but those sites fight automation hardest.
- **Coach does the shopping** (grocery cart from a health coach's plan): rejected by the owner.

## Notte (the browser)

Docs: https://docs.notte.cc/index.md , https://docs.notte.cc/docs/faq , https://www.notte.cc/llms-full.txt , README https://raw.githubusercontent.com/nottelabs/notte/main/README.md

- **Sessions:** cloud Chromium with CDP, stealth, proxies, live view. `NotteClient().Session()`. `session.cdp_url()` works with Playwright, Puppeteer or Selenium.
- **Version trap:** from 1.10 the agent APIs (`notte.Agent`, `client.Agent`, `client.agents`, workflows) are removed. Drive sessions from your own agent through the SDK, the CLI (`brew install notte`, e.g. `notte page goto`) or the MCP server. Old examples need `notte<1.10`.
- **MCP:** the docs index gives a remote URL `https://api.notte.cc/mcp`; the llms-full file shows a local `notte-mcp` on port 8001. The two conflict; check which works.
- **Scrape:** `client.scrape()` returns markdown, or structured output with `response_format` (Pydantic). No session needed.
- **Functions:** a Python file with `run()`, deployed and callable over HTTP or on a cron schedule.
- **Vaults:** store logins and cards; the session fills placeholders so the model never sees the real values.
- **Personas:** a generated email address and optional phone number; code can read the inbox and SMS (`persona.emails(only_unread=True)`, `/personas/{id}/emails`, `/personas/{id}/sms`).
- **Profiles:** `persist: true` keeps cookies and storage across sessions.
- **Anti-bot:** residential US proxy, coherent fingerprint and CAPTCHA solving on by default. Solves reCAPTCHA v2, hCaptcha, Cloudflare Turnstile, press-and-hold, simple text. "Some challenges, and custom CAPTCHA systems, cannot be solved." No published list of unsupported sites; `ERR_TUNNEL_CONNECTION_FAILED` can mean the site is not supported by their proxies.
- **For the demo:** live view via `open_viewer=True` or `viewer_url` (can be put in an iframe). Recordings are on by default (MP4 or HLS after the session closes; links expire after an hour).
- **Limits:** session default 15 minutes, idle 3 minutes; parallel sessions capped by plan (429 over the cap; the number is not stated).
- **Key:** https://console.notte.cc/apikeys , env `NOTTE_API_KEY`. Pricing is credit-based; a free allowance is mentioned but not specified.

## smol machines (the microVM)

Docs: README https://raw.githubusercontent.com/smol-machines/smolvm/main/README.md , SDKs https://github.com/smol-machines/smol , branching https://raw.githubusercontent.com/smol-machines/smolvm/main/docs/branching.md , limits https://raw.githubusercontent.com/smol-machines/smolvm/main/docs/limitations.md

This is `smol-machines/smolvm`, not the unrelated Celesto "SmolVM" on PyPI.

- **Runs locally for free** on macOS Apple silicon (Hypervisor.framework) and Linux with KVM; also a hosted "smol cloud" with the same API ($100 one-time credit for new accounts). Apache-2.0.
- **Install:** `brew install smol-machines/tap/smolvm` or `curl -sSL https://smolmachines.com/install.sh | bash`. SDKs: `npm install smolmachines`, `pip install smolmachines`.
- **Basics (Node):**
  ```ts
  const m = await Machine.create({ image: 'python:3.12-alpine', network: true });
  const r = await m.exec(['python3', '-c', 'print(2 ** 10)']);
  await m.delete();
  ```
  Also `m.writeFile` / `m.readFile`. Images are OCI, so Docker Hub images run directly. Defaults: 4 vCPUs, half the host's RAM up to 8 GiB. Boots in under a second (their claim).
- **Network is off by default;** `--net` turns it on. Outbound allowlist: `--allow-host`, `--allow-host-pattern`, `--allow-cidr`, editable while running. `ping` does not work without `--net-backend virtio-net`.
- **Secrets:** `--credential name=ENV@host` lets guest code use a credential through a placeholder.
- **Branching (the distinctive feature):** a branch is a live copy-on-write child with the source's processes, memory and disk. The source must be started `--branchable` (`branchable: true` in the SDK).
  - CLI: `smolvm machine branch --from source --name child`; many at once: `--count 8 --name-prefix worker --parallel 8`; `--freeze-source` lets many children share one checkpoint.
  - Node: `const b = await source.branch('b1'); await b.exec([...])`.
  - "Typically under 200 ms" (their figure, conditions not stated).
  - Checkpoint to a file: `smolvm machine checkpoint --name agent -o agent.checkpoint`; restore with `machine create --from <file>`; rewind with `--at '~N'`.
- **Agent framework integrations:** none named in the docs read. Example folders include `headless-browser` and `python`.

## traceroot (traces and evals)

Docs live at https://traceroot.ai/docs (the `docs.traceroot.ai` host does not resolve). Index: https://traceroot.ai/llms.txt . README https://github.com/traceroot-ai/traceroot

- **Tracing:** model calls, tool calls, inputs and outputs, latency, tokens, cost.
- **Instrument (Python):** `pip install traceroot`, then `traceroot.initialize(integrations=[Integration.CLAUDE_AGENT_SDK])`; custom spans with `@observe(name=..., type="agent")`. Env: `TRACEROOT_API_KEY`, `TRACEROOT_HOST_URL`.
- **Instrument (TypeScript):** `npm install @traceroot-ai/traceroot`, `TraceRoot.initialize({ instrumentModules: { claudeAgentSDK } })`, wrap with `observe({ name, type: 'agent' }, fn)`.
- **Claude Agent SDK integration** captures query spans, subagents, tool calls and token usage: https://traceroot.ai/docs/integrations/claude-agent-sdk.md . Other integrations include Anthropic, OpenAI, LangChain, Pydantic AI, Vercel AI SDK.
- **Offline evals:** `Dataset("name", key=...)`, `ds.add(input, expected=...)`, a `task` function, scorer functions (code scorers and `llm_judge`), then `evaluate(name=..., dataset=ds, task=task, scorers=[...], candidate_version=..., local=True)`; drop `local=True` to report to traceroot. https://traceroot.ai/docs/evals/get-started.md
- **CLI:** `traceroot evals run` (exit code 18 on regression, `--upload`), `traceroot evals runs get`, `traceroot traces list --since 1h`, `traces get <id> --fields full`, `traces export`, `traceroot sql "<query>"`, all with `--json`. Auth: `traceroot login` or the API key.
- **Reading traces from an agent:** the CLI above, read-only SQL, or the hosted MCP server. This is how the agent learns from its past runs.
- **Detectors:** LLM-judge checks on live traces that flag failing runs. **Signals** (clustering flagged traces) are under the enterprise licence.
- **Not found in the docs read:** a call that turns a specific failed trace into a dataset case. Cases are added in code (`ds.add`, `save`/`load` JSONL, `push()`), so do that step ourselves from the trace export.
- **Hosting:** cloud at `app.traceroot.ai`; free tier 50k events a month, 15-day retention, 100 detector runs a month. Self-host with `make prod-lite`.

## How the three fit together

- The agent is the Claude Agent SDK, traced by traceroot's integration.
- It runs inside a smol microVM on the laptop: one prepared, branchable VM, then one branch per site. The outbound allowlist limits it to the target sites, Notte and the model, so a person's details stay inside.
- Each branch drives one Notte cloud session (SDK, CLI or MCP); the live-view links go on screen.
- After each run: export the trace, score it against the dataset, save a per-site lesson, and have the next run read the lessons first.

Keys needed: `NOTTE_API_KEY`, `TRACEROOT_API_KEY`. smol needs none locally.
