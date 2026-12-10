# AGENTS.md — the rules an agent needs

The consumer contract for OilWatch, for any agent driving its CLI or MCP server.
`user-guide.md` §14 is the full brief; this file is the part that changes
behaviour, so it is worth reading even when nothing else is. The full tool
reference — every flag and return shape — is in `README.md`, along with the
verified counts and what this tool deliberately does not do.

## What you can call

**Over MCP — ten tools.** Reads: `list_suppliers`, `current_prices`, `cheapest`,
`purchases`, `status`, `refresh_status`. Write a file and return its path:
`chart`, `time_series_chart`. Costs minutes: `refresh_prices`. Reaches the
network: `update_brent`.

**How those tools are reached: a stdio child, spawned on demand.** A client starts
`python -m oilwatch.mcp_server --stdio` when it first needs a tool and the child
dies with the session, so nothing runs in between. The module's *default* transport
is `streamable-http` instead (`MCP_HOST`, default `127.0.0.1`; `MCP_PORT`, default
`8000`), for a client that dials a URL rather than spawning a process — worth
knowing because a spawned child that misses its init budget can take a whole
harness down with a child-cleanup rejection, while an HTTP server cannot: only a
spawned child has an authority to lose. The app runs in this WSL checkout, so
`oil-mcp-up [minutes]` starts the HTTP server *here*, with this checkout's own
`.venv/bin/python`, and schedules its own stop; `oil-mcp-down` stops it now, and
nothing is left running in between. It binds `127.0.0.1` by default, which is what a
client on this box dials; pass `MCP_HOST=0.0.0.0` when the client is across the VM
boundary, where WSL2 forwards a Windows-side localhost to a listener that is not
loopback-only. Both scripts are version-controlled at the repo root
(`oil-mcp-up.sh`, `oil-mcp-down.sh`) and installed by `install-wsl-helpers.sh` as
symlinks, so the installed name always serves this checkout. They are LF-pinned:
edited from the Windows side they come back CRLF and the shebang stops executing,
which is why `tests/test_wsl_helpers.py` pins the bytes.

**Through the CLI — twenty-two commands**, as `oilwatch <command>` or
`python -m oilwatch.cli <command>`: `init`, `discover`, `suppliers`, `duplicates`,
`quote`,
`quote-all`, `cheapest`, `current-prices`, `status`, `chart`, `time-series`,
`update-brent`,
`import-spreadsheet`, `record-purchase`, `purchases`, `schedule`, `api-discover`,
`register`, `login`, `submit-requests`, `monitor-email`, `login-email`.
`current-prices` is the CLI form of the `current_prices` read — the per-supplier
rows, with the effective price after any code; `cheapest` is the winner alone and
`status` carries no priced rows at all.
`oilwatch --help` gives the flags; `README.md` is the reference.

A few of these have consequences beyond this machine, so call them
deliberately: `quote-all` and `refresh_prices` drive real browsers,
`submit-requests` puts the owner's details in a supplier's form — or, with
`--by-email`, in a message sent from the owner's own mailbox —
`monitor-email` reads the mailbox and deletes what it processes, and
`record-purchase` is the owner's own act.

## Reading prices

- **"What are prices today?" means refresh, then read.** Nothing refreshes on a
  timer — a refresh is an explicit act: `refresh_prices` over MCP, or
  `oilwatch quote-all --browser`.
- **A quote stands for at most one day** — a ceiling, not an average. A thin read,
  or one naming `excluded_suppliers`, is a stale snapshot rather than a scrape
  failure — and each excluded row carries `reason: outside_window`, so a supplier
  the window dropped cannot be read as one that was disqualified.
- **An emailed copy of a quote is not a second price.** Several suppliers' tools
  email the quote they have just generated, so a mailbox sweep stores a row dated
  seconds from the direct read of that same quote. Where an email lands within a
  minute of a read of the same supplier, the read is the price — no one prices an
  enquiry by hand that fast. A supplier reachable only by email has no read to
  compare against, so its row is unaffected, and the copy stays on record either
  way: this chooses between two rows, it discards neither.
- **Never loop `refresh_prices`.** It takes 1–3 minutes. If it times out, read
  `current_prices` and check `observed_at` instead of re-running, because a re-run
  launches browsers again. Its `refresh` block says whether a sweep is **still
  running** (`in_progress`, with `started_by` and `seconds_ago`), has finished, or
  started and never reported back (`stale`) — so you never have to guess, and a
  `refresh_prices` while one is running starts nothing.
- **If you expect to outlive the call, pass `background=true`.** It returns a
  `job_id` at once and runs the sweep as its own detached process; read
  `refresh_status(job_id)` for `state`, `done` of `total`, and the `results`. A
  `stale: true` there means the worker is gone — treat it as failed rather than
  waiting.
- **Always give the ordering link, the discount code, the `observed_at` date and
  the basis** (£/litre inc. 5% VAT, 1000 L) next to a price. Prefer a row's
  `order_page` when it carries one; `website` is often only a marketing page.
- **Fueltool is a UK-average benchmark, not a supplier.** Never present it as the
  winner.

## Normal, not a fault

- `manual_action_required` **with contact details** is expected, not a failure.
- A **partial result is normal**: `refresh_prices` fails per supplier.
- The **Scottish Fuels sign-in is intermittent.** It fails identically from the
  CLI, so it is not an MCP problem.

## What a row's `status` can be

A quote row's `status` is a closed set of three, and a consumer branches on it:
**`ok`** (a price was read), **`manual_action_required`** (no price the app can
read — the supplier is contactable instead) and **`error`** (the attempt itself
raised). `price_per_liter` and `total_price` are `null` for everything except
`ok`. Do not confuse it with a supplier row's `status`
(`active`/`inactive`/`manual_review`) or with the result of a form submission,
which uses `submitted` (the page acknowledged it and the ask is on record),
`unconfirmed` (it did not, so nothing was written to `quote_requests` and it will
not appear in `awaiting_reply`), `pending` and so on.

## When a price is missing, read its `reason`

Every row that is not `ok` carries a machine-readable `reason` beside the prose in
`notes`, so a gap can be explained without parsing English:

- `no_quote_page` — no web quote exists at all: ask by email.
- `quote_by_request` — a quote page exists, but it answers a **person**: it takes
  the details and replies, so there is no price to read. Say this, and not "no
  quote page" — the two send a reader to different places.
- `browser_required` — this path cannot price the supplier and browser automation
  can: quote it with a browser rather than by hand.
- `no_price_found` — the page answered and carried no price; `site_error` is the
  other one, where the attempt raised. Which of the two says whether to retry or
  to look at the connector.
- `login_not_confirmed` — an authenticated portal did not sign in.
- `captcha` — a bot check stopped the flow.
- `site_error` — the attempt raised: a timeout, an HTTP error, or a parse failure.
- `null` — unclassified, not "no reason": no connector returns it for a new
  result any more, so a row carrying it is older than the day the reasons were
  filled in, and says nothing about the supplier.

## Who is being asked, and where

The supplier register is **`config/suppliers.json`**, which is version controlled
— unlike `config/settings.json`, which is gitignored. That file holds the owner's
personal values and operational settings (address, postcode, credentials, the
freshness window, the order quantity) but no supplier policy. The register holds
the suppliers, the domains never to treat as one, and each supplier's
`quote_request` saying whether it is asked by form; where there is no form, an
address on the record is what the app writes to. So it, and not the code, is the
list of suppliers this install chases: read it before saying who is or is not
being asked.

A row's **`order_page`** is where a quote is actually requested; its `website` is
often only a marketing page. Priced rows also carry **`kind`**
(`supplier`/`benchmark`), **`order_channel`** (`web`, `email`, `benchmark`,
`none`) and a **`contact`** of `{phone, email, url}`, so
"who can I buy from, and how?" is answered by fields rather than by reading notes.
Use `contact.url` — the ordering page when there is one — and treat a `kind` of
`benchmark` as a figure (Fueltool), never a winner to report.

**"Are we waiting on a reply?" is `awaiting_reply` in `status` — a different
question from "is a price missing".** `no_quote_suppliers` names the last ask that
came back empty; `awaiting_reply` names the asks still owed an answer, oldest
first, each with the `channel` it was made by. A supplier replies by hand, so an
ask that was never written down is indistinguishable from one still being
considered, in the database as much as in an empty mailbox.

**Two ways to ask, and only two.** `submit-requests` submits the register's quote
forms and records each one (`channel: "form"`); `submit-requests --by-email`
writes to the suppliers that have no form but do carry an address
(`channel: "email"`). Either way a price from that supplier closes the ask.
**The app never rings anyone:** a supplier with no form and no address is left
unasked — reported as such, with no number offered, and kept out of
`awaiting_reply`, because the app did not ask it.

**A supplier's form may ask for the owner's phone number; give it.** `--phone`
exists to fill that field, because the form will not submit without it. That is a
form being filled in, not a supplier being telephoned — do not strip it as
leftover phone-route code.

## Never

- **Never record a purchase from a price.** Recording is the owner's deliberate CLI
  act (`record-purchase`); the `purchases` tool only reads back.
- **Never edit this repository to work around a supplier problem.** Report what the
  tool said and let the owner decide.
- **Never assume `config/settings.json` exists.** It is gitignored, so a fresh
  checkout has only `settings.example.json`, and every command raises
  `FileNotFoundError` naming the missing file until you copy the example and fill
  in the home and postcode. `oilwatch init` cannot run before that — it needs the
  settings to open the database.
- **Never run `monitor-email` to "see what it does".** It records what it reads and
  deletes the messages it processed. `oil-mcp-up`-style idling is harmless; this one
  is not.
- **Never try to fix the gateway crash here.** A stdio child that misses its init
  budget can take the whole OpenClaw gateway down with a child-cleanup rejection;
  that is an OpenClaw defect, tracked upstream, not this repository's problem.

## Traps in the transport

- The tools are served over **stdio, spawned per session**: there is no port to
  check and no server to start. `openclaw mcp probe oilwatch` should report
  **10 tools**.
- The repo path contains a **space**, so a client that word-splits the stdio
  command fails with `spawn .../Projects/Oil ENOENT`; give such a client a
  space-free wrapper. `user-guide.md` §Traps has the working forms.

## Box-sensitive code (Wayne, 2026-12-10)

This repository runs on **either of two machines**, and a session may be on
either. Establish which box you are on *before you act*: `uname -m` decides it
and `hostname` corroborates. It changes between sessions — never infer it from
the checkout you have open. Wayne's full policy text and the four clauses are
in `~/.qwen/memories/practice_standard/box-sensitive-code.md`.

| Box | Dell XPS15-9520 | ASUS ProArt P16 |
| --- | --- | --- |
| Architecture | `x86_64` | `aarch64` |
| Hostname | `XPS15-9520` | `ProArtH7607` |
| CPU | i9-12900HK, 14 cores (6 P + 8 E) | 20 logical (10× X925 + 10× A725) |
| System RAM | 64 GB | 128 GB unified LPDDR5X |

**1. No single-box literal.** Browser driver paths, the MCP listen host and
port (`MCP_HOST` / `MCP_PORT`, default `127.0.0.1:8000`), data and cache roots,
and the Chromium binary `undetected-chromedriver` and `playwright` pick are
machine facts. Resolve them at runtime or from configuration; do not paste a
value that only holds on the box you are on. A wrong literal here fails
**quietly** — a driver that launches no browser, a listener nobody reaches —
not with a crash.

**2. Dependencies must install the host's own build.** `pyproject.toml` is the
only dependency declaration — never add a `requirements.txt` beside it. The
stack carries **OS- and architecture-specific wheels and driver downloads**
(`playwright`, `undetected-chromedriver`, `selenium`, `matplotlib`), so a
resolved version is proof only for the box that resolved it. After building the
environment on a box, prove it **on that box** — import the package and launch
one browser — rather than assuming the other box's cached result carries over.

**3. Each box tends only its own state.** This tool's live data lives on
whichever box runs it (`data/`, the cache, the scheduler's state), and the two
boxes' data are not interchangeable. Inspect and act on the box you are on; the
other box's data, scheduler and runner registrations are not yours to diagnose
or repair from here.

**4. State which box a change was verified on.** A hand-back that says
"verified" names it. Verified on one box and not the other is reported exactly
that way — never as "works".
