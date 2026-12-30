# beautyWard (`beaw`)

A Tokyo-Night themed terminal UI for browsing a Bitwarden vault.
It wraps the official `bw` CLI (`bw list items`, `bw list folders`, `bw status`)
and turns the JSON into a searchable, filterable table with a detail view,
preview pane, live TOTP codes, one-key clipboard copy, local password-health
checks, CRUD and a built-in password generator.

```
beautyWard  ·  you@example.com  ·  UNLOCKED  ·  26 items  ·  4 folders
┌ search name, user, url, notes… ( / )┐            26 shown  ·  sort: name
├──────────────┬──────┬──────────────┬──────────────┬──────────────┬────────
│ All items     26   │ TYPE │ NAME           │ USER / DETAIL │ URL / EXTRA    │ FOLDER
│ ★ Favorites    7   │ LOGIN│ AWS Console    │ admin         │ console.aws…   │ Work
│ TYPES             │ ★LOGIN│ Banking login  │ DE12 3456 6789│ banking.exa…   │ Finance
│ Logins          15 │ LOGIN│ GitHub         │ octocat       │ github.com +1  │ Work
│ …                 │      │                │               │                │
```

## Install

```bash
python -m venv .venv
.venv/bin/pip install -e .          # installs the `beaw` / `beautyward` scripts
.venv/bin/beaw --demo               # try it without a vault
```

Requires Python ≥ 3.10 and the Bitwarden CLI (`bw`) on `$PATH` for real vaults.

## Usage

```bash
beaw                        # ask for the master password, then list the vault
beaw --session $BW_SESSION  # reuse an existing bw session key
beaw --demo                 # built-in sample vault (no bw needed)
beaw --check                # print `bw status` and exit (0 = unlocked)
beaw --bw-bin /usr/bin/bw   # explicit path to the bw executable
beaw --version

# UI / behaviour flags (override the config file and environment)
beaw --theme colorblind --ascii --readonly
beaw --preview on --auto-lock 10 --clipboard-clear 15 --sync-interval 60
beaw --backend serve --serve-url http://127.0.0.1:8087

# headless helpers
beaw --health               # local health report, no premium needed
beaw --health --json        # machine-readable report (never contains secrets)
beaw --generate             # 20-character password
beaw --generate passphrase --words 6 --separator _
```

`--session` defaults to `$BEAW_SESSION`, then `$BW_SESSION`.
`bw` itself can be located through `$BEAW_BW_BIN`.

| variable | meaning |
| --- | --- |
| `BEAW_SESSION` / `BW_SESSION` | reuse an existing `bw` session key |
| `BEAW_BW_BIN` | path to the `bw` executable |
| `BEAW_CONFIG` | config file path (default `$XDG_CONFIG_HOME/beautyward/config.toml`) |
| `BEAW_SYNC_INTERVAL` | seconds between automatic `bw sync`s (default `30`; `0` / `off` disables the timer) |
| `BEAW_AUTO_LOCK_MINUTES` | lock the vault after this many idle minutes (default `15`; `0` disables) |
| `BEAW_CLIPBOARD_CLEAR` | clear the clipboard after this many seconds (default `20`; `0` disables) |
| `BEAW_PREVIEW` | `auto` (default) · `on` · `off` |
| `BEAW_THEME` | `tokyo-night` (default) · `high-contrast` · `colorblind` |
| `BEAW_ASCII` | `1` / `true` uses ASCII-only glyphs |
| `BEAW_READONLY` | `1` / `true` disables add / edit / delete / restore |
| `BEAW_BACKEND` | `cli` (default) · `serve` |
| `BEAW_SERVE_URL` | URL of a running `bw serve` (default `http://127.0.0.1:8087`) |
| `BEAW_DNS` | `auto` (default) · `ipv4first` · `system` — see below |
| `BEAW_MASTER_PASSWORD` | used internally to pass the password to `bw`; also read by headless `--health`/`serve` unlock when no session is available |
| `BEAW_NATIVE` | `1` (default) uses the optional Rust extension when built; `0` / `false` / `no` / `off` forces the pure-Python fallback |

### Configuration file

Settings can be stored in `$BEAW_CONFIG` or
`$XDG_CONFIG_HOME/beautyward/config.toml` (default
`~/.config/beautyward/config.toml`). Environment variables override the config
file, and command-line flags override both:

```toml
sync_interval = 30
auto_lock_minutes = 15
clipboard_clear_seconds = 20
preview = "auto"          # auto | on | off
theme = "tokyo-night"     # tokyo-night | high-contrast | colorblind
ascii = false
readonly = false
backend = "cli"           # cli | serve
serve_url = "http://127.0.0.1:8087"

[keys]                    # optional per-action key overrides
health = "h"
palette = "ctrl+p"
generator = "g"
# also: focus_search, escape, quit, reload, sync, cycle_sort,
# toggle_preview, lock, add_item, edit_item, delete_item, restore_item,
# copy_username, copy_password, copy_totp, open_item, filter_favorites
```

### Themes and ASCII glyphs

* `tokyo-night` — the original palette.
* `high-contrast` — black background, bright accents for bright/dim terminals.
* `colorblind` — Okabe-Ito inspired colours that avoid red/green ambiguity both
  in the theme and in rich-text status/health/type badges.
* `--ascii` / `ascii = true` replaces `★`, `🔒`, `•`, `·`, `⌄`, `↗`, `→`, `…`
  and spinner frames with ASCII fallbacks.

Themes and ASCII are chosen at startup (`--theme`, `--ascii`, env or config).

### Always in sync

beaw keeps the vault fresh with Bitwarden automatically:

* loads the locally cached vault immediately, then runs `bw sync` in the background;
* syncs right after every unlock and whenever the terminal regains focus;
* repeats `bw sync` every `BEAW_SYNC_INTERVAL` seconds (30 by default);
* shows `syncing…` / `synced HH:MM` / `offline` in the header — click the badge
  (or press `s`) to force a sync;
* never discards the cached vault when a background sync fails: the header
  simply shows `offline` and the next successful sync catches up.

`bw list` is read from the local cache, so syncing works in the background
without blocking search, filtering or the detail view. If data arrives while a
detail modal is open, it is applied as soon as the modal closes.

### Search syntax

The search box (and quick-launch palette) supports free text, field scopes,
negation and fuzzy terms:

| Query | Meaning |
| --- | --- |
| `github` | free text over name, username, folder, urls, notes, fields… |
| `~gthb` | fuzzy subsequence match |
| `-bank` | exclude matches |
| `name:git`, `user:octo`, `url:github.com`, `folder:work`, `notes:backup` | field-scoped |
| `type:login` · `type:note` · `type:card` · `type:identity` | type (aliases accepted) |
| `has:totp` · `has:password` · `has:notes` · `has:url` · `has:folder` · `has:reprompt` · `has:favorite` · `has:attachments` · `has:fields` · `has:history` | attributes |
| `is:favorite` · `is:deleted` · `is:archived` · `is:reused` · `is:weak` · `is:old` · `is:no2fa` · `is:http` | flags / health checks |

Terms are ANDed together, wrapped values can use quotes
(`folder:"Self-hosted"`), and health `is:` terms use the same local analysis as
the vault health report.

### Vault health check (no premium needed)

beaw checks the vault locally from the already-unlocked items — nothing is
sent anywhere, and no Bitwarden premium subscription is required:

* **Repeated passwords** — logins sharing the exact same password are grouped
  together (2 items sharing one password, 3 items sharing another, …);
* **Weak passwords** — short passwords, common patterns such as `password` /
  `123456`, digits-only, low variety and predictable sequences;
* **Old passwords** — not changed for more than 365 days;
* **Missing 2FA** — logins without a stored TOTP secret;
* **Insecure URLs** — logins using plain `http://`.

Open the report with `h` or by clicking `health NN` in the top-right quick
stats. It shows an overall score, every group of repeated passwords and each
finding; click any item to open its detail view, or press `f` / `w` or click
`show in table` to jump straight to that check in the main table (with escape
returning to all items). The sidebar also has a **HEALTH** section with live
counts for `Reused passwords`, `Weak passwords`, `Old passwords`,
`Missing 2FA` and `Insecure URLs`.

The same analysis runs without the TUI:
`beaw --health` prints a text report and `beaw --health --json` prints JSON.
It uses `--session`/`$BW_SESSION` when available, otherwise tries
`BEAW_MASTER_PASSWORD`, and works with `--demo` offline.

Passwords are compared and scored in memory only — the report shows the
number of items sharing a password and its length, never the password itself.
The built-in demo vault includes reused and weak examples.

### Archive and archived passwords (Bitwarden Premium)

Archiving is a Bitwarden Premium feature. beaw maps it onto the official
archive endpoints (`bw archive item …` / `POST /archive/item/…` in `bw serve`):

* press `b` on the selected active item to archive it; in the **Archive**
  filter (`7` or the sidebar entry) `b` or `u` moves it back to the active
  vault;
* archived items are shown in their own **Archive** view, marked with the
  archive glyph in the table, preview and detail view, and are ignored by the
  health report and active-item counters;
* if the account/CLI does not support archiving, beaw keeps working normally
  and explains that Bitwarden Premium and the archive feature flag are
  required instead of failing the whole vault;
* archived items load in the background after the active vault is already
  usable, so a slow archive query never delays startup or sync.

Password changes also keep the previous passwords in the item's archived
password history (the same `passwordHistory` field Bitwarden stores). The
detail view shows how many archived passwords exist and reveals them only
after pressing `r`. With `--demo`, two archived items are included.

### Preview pane

The `auto` preview mode shows a compact, secret-free preview on the right on
wide terminals (160 columns or more) and stays hidden on smaller ones. Toggle
it manually with `v` (`--preview on|off` forces it). The preview shows name,
type, folder, username, masked password, URLs, 2FA status, card/identity
summary, notes and modification date — never a real password.

### Quick-launch palette (`Ctrl+P`)

Press `Ctrl+P` to fuzzy-find any active item by name, username, url, folder or
notes. It accepts the full search syntax above (for example `type:login
has:totp`, `is:weak`, `-family`, `~gthb` or multiple ANDed terms), `↑`/`↓` move
through matches, `Enter` opens the selected item, and `Esc` closes the palette.

### Add, edit, delete and restore

In the main view (unless read-only mode is active or a modal is open):

* `a` — add a login / secure note / card / identity (name, type, folder,
  username, password, URL, TOTP, notes, favorite, re-prompt). The edit form has
  a **Generate** button that fills the password field locally.
* `e` — edit the selected item; existing fields are prefilled and preserved.
  Additional URLs, their match rules and the archived password history survive
  edits, and login-only inputs are hidden for notes, cards and identities.
* `d` / `Delete` — move the selected item to Trash after confirmation. In the
  Trash filter the same key permanently deletes after a stronger confirmation.
* `u` — restore the selected trashed item (`Trash` filter → select → `u`).

Changes are written through `bw create/edit/delete/restore item` (or the
equivalent `bw serve` endpoints) and the table reloads from the vault. With
`--demo` the same actions mutate an in-memory copy so everything can be tried
without touching a real vault. In read-only mode (`--readonly`,
`BEAW_READONLY=1`, `readonly = true`) the header shows a `READ-ONLY` badge and
all write actions are blocked with a notification.

### Password / passphrase generator

Press `g` to open the local generator (uses Python's `secrets` module; it does
not call `bw generate` and never sends anything anywhere):

* **Password** mode: length, uppercase/lowercase/digits/symbols, avoid
  ambiguous characters;
* **Passphrase** mode: word count, separator, capitalization, trailing number;
* generated values are masked until revealed with `r`; `g` regenerates,
  `c` copies (with clipboard auto-clear), `Enter` (on the focused **Use**
  button) copies and closes; the strength label and estimated entropy update
  live. Length is clamped to 8–128 characters and passphrase length to 3–12
  words (the input field shows the effective value); unchecking every
  character class shows an inline error instead of generating nothing.

Headless generation is available too: `beaw --generate [password|passphrase]`
with `--length`, `--words`, `--separator`, `--no-upper`, `--no-lower`,
`--no-digits`, `--no-symbols`, `--avoid-ambiguous`, `--no-capitalize`,
`--no-number`.

### Auto-lock, clipboard clearing and read-only mode

* **Auto-lock** — after `auto_lock_minutes` (default 15) with no keyboard or
  mouse activity, beaw wipes vault data from memory, runs `bw lock`, clears the
  clipboard and shows the unlock screen again. Modals pause the idle timer;
  demo mode, manual `l`, and `0` (disabled) are handled sensibly.
* **Clipboard auto-clear** — every copy (username, password, TOTP, generated
  value; from the main table or the detail/generator dialogs) is copied with
  OSC 52 / system helpers and then cleared after `clipboard_clear_seconds`
  (default 20, `0` disables). Recopying resets the timer and stale timers
  cannot wipe a newer copy.
* **Read-only mode** — blocks add/edit/delete/restore while still allowing
  browsing, copying, health checks and the generator.

### `bw serve` backend

With `--backend serve` (or `backend = "serve"`), beaw talks to a local
`bw serve` HTTP API instead of spawning a `bw` process per request. If no
server is listening at `serve_url` (`http://127.0.0.1:8087` by default), beaw
can start a private `bw serve --hostname 127.0.0.1 --port …` process and stops
it on exit. The server keeps the session unlocked itself; `/unlock`, `/lock`,
`/sync`, item/folder CRUD and restore are mapped onto the same client
interface as the CLI backend. Requests are wrapped in `{"success": …,
"data": …}` and a locked server raises the normal lock/Unlock flow.

### Mouse support

Everything important is clickable as well as keyboard-driven:

| Mouse action | Effect |
| --- | --- |
| click a sidebar entry | select that filter |
| click a column header (`TYPE`, `NAME`, `USER`, `URL`, `FOLDER`) | sort by that column (`★` header toggles favorites) |
| double-click a row (or click it again) | open the item detail view |
| click the status-bar hint | open the selected item |
| click `sort: …`, `health NN` or `sync` in the top-right stats | cycle sort / open health report / force sync |
| click a `HEALTH` entry in the sidebar | filter the table by that health check |
| click an item or `show in table` inside the health report | open the item / apply the check to the main table |
| mouse wheel over the table, sidebar or detail body | scroll |
| click a key hint or URL in the detail view | run that action / open the URL |
| click the eye button (`Show` / `Hide`) on the unlock dialog | reveal or mask the master password while typing |
| click buttons on unlock / error / detail / edit / confirm / generator dialogs | Unlock, Cancel, Retry, Demo, Close, Save, Generate… |

### "Cannot reach the Bitwarden server"

`bw` needs the server even to *list* a vault, so a network hiccup shows up as
`FetchError: … Unable to fetch ServerConfig`. beaw retries once by itself and
then opens an error screen with **Retry / Demo vault / Quit** — it will not ask
for your master password again for a problem the password cannot fix.

One known cause is a broken IPv6 route: the host resolves an AAAA record that
never connects and `bw` (Node) picks it before IPv4. beaw probes the server
address once at startup and, when IPv6 is unreachable, asks bw to resolve IPv4
first. Override with `BEAW_DNS=ipv4first` (always) or `BEAW_DNS=system` (never).

### Key bindings

| Key | Action |
| --- | --- |
| `/` | focus the search box (searches name, username, url, notes, folder) |
| `esc` | clear search / filter, close a screen |
| `q` | quit |
| `1`…`6` | quick filters: all · favorites · logins · notes · cards · identities |
| `f` | toggle the favorites filter |
| `o` | cycle sort: name → type → recently modified |
| `h` | open the vault health check (reused / weak / old passwords, 2FA, http) |
| `ctrl+p` | quick-launch palette (fuzzy search / open an item) |
| `v` | toggle the preview pane |
| `g` | open the password / passphrase generator |
| `a` / `e` | add an item / edit the selected item |
| `d` / `Delete` | move to trash (or permanently delete inside Trash) |
| `u` | restore the selected item from Trash or Archive |
| `b` | archive the selected item (or unarchive it inside Archive) |
| `7` | open the Archive filter (premium accounts) |
| `l` | lock the vault immediately |
| `r` / `s` | reload the local cache / force an immediate `bw sync` |
| `enter` | open the detail view of the selected item |
| `tab` / `shift+tab` | move focus between sidebar, table and search |
| `y` / `p` / `t` | copy username / password / current TOTP code |

Inside the detail view:

| Key | Action |
| --- | --- |
| `r` | reveal or re-hide secrets (passwords, card numbers, hidden fields) |
| `c` / `p` / `t` | copy username / password / 2FA code |
| `u` | open the item's URL in the browser |
| `f` | toggle the favorite flag (saved through the active backend) |
| `esc` / `q` | close |

Inside the edit form, use `Tab`/click to move between fields, `Ctrl+S` (or
`Enter` in a text input) to save and `Esc` to cancel. Inside the generator `r`
reveals, `g` regenerates, `c` copies, `Enter` copies and closes. Inside the
quick-launch palette type to filter, `↑`/`↓` move and `Enter` opens.

TOTP codes are computed locally from the item's `otpauth://` URI and refresh
in place every second — `bw get totp` is never called. Malformed TOTP URIs or
TOTP parameters are shown as `invalid otpauth uri` instead of crashing the
detail view.

## Security notes

* The master password is handed to `bw` through
  `--passwordenv BEAW_MASTER_PASSWORD`, so it never appears in the process
  command line and is never written to disk by this app.
* Decryption is done by `bw` itself; `beaw` only reads the JSON it prints.
* Copying uses Textual's OSC 52 escape (works over SSH) with a fallback to
  `wl-copy`, `xclip`, `xsel`, `pbcopy` or `clip.exe`; clipboard content is
  cleared after `clipboard_clear_seconds`.
* Passwords and TOTP secrets are excluded from object reprs, previews, palette
  results, health reports, JSON exports and all notifications/logs. The edit
  form masks passwords and the detail view masks secrets until `r` is pressed.
* On the unlock screen the master password field has an eye button (`Show` /
  `Hide`) to reveal or mask what you are typing; submitting or a failed
  attempt always clears and re-hides the field. With `--ascii` the icon
  becomes `eye`.

### Optional Rust acceleration

The TUI and I/O stay in Python/Textual, but a small PyO3 extension
(`beautyward._core`, source in `rust_core/src/lib.rs`) can accelerate the hot
CPU loops: fuzzy matching and the cached native search index (filtering +
palette ranking), local health analysis (reuse / weak / old / 2FA / http),
TOTP generation, and password-strength estimation.

Every call site keeps a pure-Python implementation, so beautyward runs fine
from a source checkout without Rust. To build the extension in place:

```bash
.venv/bin/python scripts/build_rust.py   # needs a Rust toolchain; uses cached crates offline
```

The script compiles `rust_core` in release mode, copies the library to
`beautyward/_core<EXT_SUFFIX>` for the active interpreter (`PYO3_PYTHON` can
override it) and works with the default offline Cargo cache. Set
`BEAW_CARGO_OFFLINE=0` if Cargo needs to download missing crates. At runtime
`BEAW_NATIVE=0` (or `false` / `no` / `off`) disables the extension; if it is
missing or fails to import, beautyward silently falls back to Python.

## Development

```bash
.venv/bin/python tests/smoke.py     # headless end-to-end test + SVG screenshots
.venv/bin/python tests/features.py  # auto-sync, mouse, search/render caching
.venv/bin/python tests/health.py    # vault health checks + repeated-password UI
.venv/bin/python tests/advanced.py  # config, themes, search syntax, CRUD, serve, lock...
.venv/bin/python tests/archive.py   # premium archive, password history, fast unlock
.venv/bin/python tests/native.py    # Rust/Python parity, fallback + cache checks
.venv/bin/python tests/native.py --bench  # optional performance numbers
BEAW_SHOTS=/tmp/shots .venv/bin/python tests/smoke.py
.venv/bin/python tests/real_vault.py  # optional: needs a real *locked* vault
```

All test suites can also be run with `BEAW_NATIVE=0` to force the pure-Python
paths.

The smoke test drives the app through search, quick filters, sorting, sidebar
navigation, the detail view (reveal + TOTP) and the unlock/error modals.
`tests/features.py` exercises automatic/periodic/focus sync, offline recovery,
all mouse interactions, cached search indexing, debounced filtering and
parallel `bw` fetching. `tests/health.py` covers password reuse grouping, weak
password heuristics, old/2FA/http findings, score calculation, the health
report modal (including that no password is ever rendered) and sidebar/table
filtering. `tests/advanced.py` covers the generator, query parser/ranker,
config/env/CLI flags, headless health and generation, TOTP/URI validation, the
`bw serve` backend (against a fake HTTP server), vault edge cases (unlocked vs
locked status parsing, failed server start cleanup), preview, palette
semantics, demo CRUD, edit data preservation (extra URLs, password history),
generator edge cases, detail-view favorite toggling, read-only mode, themes,
ASCII glyphs, key overrides, clipboard auto-clear, auto-lock and the
unlock-password eye toggle. `tests/archive.py` covers archive error
translation, password-history handling, background archive loading and the
early unlock prompt. `tests/native.py` compares every Rust path with the
pure-Python fallback (including TOTP/strength/health timestamp edges),
verifies `BEAW_NATIVE` switching and search/health cache invalidation.
`tests/real_vault.py` talks to the installed `bw`, types a deliberately wrong
master password and checks the failure path end to end.

### Performance notes

* `bw status`, `bw list items` and `bw list folders` are run concurrently;
  after an unlock the redundant `bw status` call is skipped. Archive items
  are fetched lazily in the background after active items are already usable.
* Active items are shown immediately and the unlock prompt appears before the
  slower `bw unlock --check` round trip; detail views pre-render masked and
  revealed secret rows so `r` toggles instantly.
* The optional `serve` backend keeps one `bw serve` Node process alive instead
  of starting `bw` for every call.
* Search text is indexed once per item (`Item.search_blob()` is cached),
  typing is debounced (80 ms) and cursor movement never re-filters the vault.
  With the Rust extension, a small LRU of native indexes is reused across
  queries and keyed by the item list, the `Item.reindex()` epoch and the
  health sets the query references (so in-place health updates invalidate
  safely).
* Table cells are cached per item/width and only changed rows are touched;
  a sync that returns identical data does no UI work at all.
* `tests/native.py --bench` reports indicative numbers on 5,000 items: cached
  native search is roughly 2–15× faster depending on the query, TOTP about
  1.6×, password strength about 5–7×, and health roughly 1.1× (report object
  construction and sorting dominate there).

Layout: `beautyward/app.py` (filters, table, workers, CRUD/lock/preview),
`screens.py` (unlock / error / item / health / palette / edit / confirm /
generator modals), `config.py` (config file + env), `themes.py` (palettes),
`glyphs.py` (Unicode/ASCII glyphs), `search.py` (query parser/matcher/ranker),
`generator.py` (local password/passphrase generator + strength), `health.py`
(local password-health analysis), `widgets.py` (header, sidebar, status bar,
preview), `beautyward.css` (theme variables/components), `vault.py` (`bw`
CLI + `bw serve` wrappers), `models.py` (parsing), `totp.py` (RFC 6238
HMAC), `_native.py` (optional `_core` loader / kill switch), `demo.py`
(sample vault), `cli.py` (flags + headless tools), `rust_core/src/lib.rs`
(PyO3 acceleration) and `scripts/build_rust.py` (native build helper).

## License

MIT
