# Media Tool v2 — design and stack decision

Status: agreed direction, implementation in progress on `design-v2`.
Reference prototype: `prototypes/redesign-v2/` (HTML mock + screenshots).
Audience: maintainers implementing M1–M7.

---

## 1. Decisions

| Area | Decision |
|---|---|
| Stack | Python 3.13 + PySide6 6.10 / Qt Widgets. Keep the existing runtime. |
| Multi-use | Session tabs by default; a tab can detach into a real window and merge back. |
| Jobs | One job lane per session. No global concurrency cap. Activity aggregates lanes. |
| Engines | Plugin contracts in `core/`; discovery and trust in `engines/registry.py`. |
| Live Archive | Native Python watcher in-app; `LiveArchive.ps1` stays a standalone CLI. |
| Migration | Strangler: wrap existing engines, add sessions, then restyle screen by screen. |
| WebEngine / QML | Optional, not planned. Only revisited if the Qt Widgets fidelity gate fails. |
| Install size | Preference, not a hard requirement. Idle resource use is the hard requirement. |

The one strict constraint: **no unnecessary resource use while idle.** One process, event-driven
watchers, no polling loops, lazy imports, bounded caches, and no animation running when nothing
is happening.

---

## 2. Stack decision

### Chosen: Python + PySide6 Qt Widgets

- The app already ships 87 modules, ~16.8k lines and 1,078 tests on this stack. The engines,
  the SQLite job store, the plan → run → verify → commit contract and the PyInstaller bundle
  all stay.
- The prototype's look is reproducible in Qt Widgets: flat surfaces, 1 px borders, 6–14 px
  radii, 32–34 px rows, SVG icons, QSS tokens and custom-painted controls.
- No new runtime dependency, no embedded browser, no extra process per window.
- Packaging stays PyInstaller directory bundle, currently ~Qt Essentials only.

### Optional alternatives (kept open)

| Option | When it would make sense | Cost |
|---|---|---|
| Qt WebEngine shell | If pixel parity with the HTML mock becomes a product requirement | +~100 MB, extra process, more idle RAM |
| Qt Quick / QML | If spring-driven motion and 120 Hz interactions become central | Full UI rewrite, new runtime, new test strategy |

Neither is planned. The style lab and the fidelity gate below decide whether Widgets is enough.
The strict idle rule applies to both: an embedded WebEngine view that keeps a renderer alive
while idle would fail the budget.

### Language boundaries

- **Python** — app, shell, sessions, job store, engine adapters.
- **JSON** — engine manifests (`*.engine.json`), job specs, bridge protocol.
- **PowerShell** — existing scripts in `C:\Users\LENOVO\scripts`, unchanged.
- **Any language** — external engines that speak the manifest + JSONL bridge.

The HTML/CSS/JS in `prototypes/` is a design artifact only. It does not ship.

---

## 3. Goals and non-goals

### Goals

1. A session-first UI that does not feel like a 2010s file utility.
2. Several workspaces open at once, each with its own job.
3. Add an engine (script or native) without editing core UI code.
4. Keep the existing safety contract: read-only planning, immutable job spec, `.part` writes,
   hash verification, atomic no-replace commit, journal.
5. Stay responsive and quiet when idle.

### Non-goals

- A marketplace, auto-update, or network engine downloads.
- Sandboxing PowerShell. Scripts are arbitrary code; the app shows permissions and pins hashes.
- Re-implementing FFmpeg, 7-Zip, Tesseract or the existing engines.
- Mobile or web builds.

---

## 4. Architecture

### 4.1 Process and window model

```
AppContext (one per process)
├── Settings / Theme tokens / Icons
├── JobStore (SQLite, WAL, one writer per transaction)
├── EngineRegistry
├── WorkspaceManager
│   ├── Window A (QMainWindow)
│   │   ├── Tab 1 ── Home, Session "Images" ── JobLane, Session "Video" ── JobLane
│   │   └── Tab 2 ── Home, Session "Images" ── JobLane
│   └── Window B (QMainWindow)
│       └── Tab 3 ── Home, Session "Live Archive" ── ServiceLane
└── ActivityHub (read-only aggregation for the strip and drawer)
```

- One process. A second launch forwards its paths over `QLocalServer` to the running instance.
- A **Tab** is a workspace, not an engine. It starts on Home and may hold one session per
  engine. Two tabs may both hold Video; switching engines inside a tab keeps the other drafts
  and lanes alive. Closing a tab closes every session it holds.
- A **Session** owns view state only: engine id, inputs, settings draft, plan, filters,
  scroll and selection. Jobs are global rows tagged with `session_id`.
- A **JobLane** is a per-session queue and runner. Starting work in one tab never waits on
  another. There is no global semaphore.
- **Activity** is a projection over all lanes: running, queued, done, failed, services.
  It never throttles anything; it reports. Collapsed, it is one row of active session
  chips plus a run summary. Expanded, it is a task drawer with one row per running,
  queued and recently finished job, filtered by engine. A finished row lingers for a
  few seconds and then removes itself; the expiry timer is armed only while such a row
  exists, so an idle window still ticks nothing. Idle engines stay in the tab bar, not
  in a list. A tab badge sums its sessions; a dot marks a busy session that is not the
  one on screen.
- Closing a tab with a running job offers *Keep running* (the whole tab, with its lanes, is
  parked and can be reopened from Activity) or *Cancel*.
- Detaching moves a tab, with every session and lane it holds, into a new top-level window.
  Jobs survive.

### 4.2 Persistence

- SQLite schema 24 adds `tabs` (window key, strip position, ordered session ids, active
  session) and a `tab` column on `sessions`; jobs keep `session_id` and lane position.
  `window_state` still holds window geometry. Schema-23 history migrates by giving every
  saved session its own tab, so no inputs or titles are lost.
- WAL mode, short transactions, one connection per worker thread.
- Session restore: open tabs, window geometry, inputs, settings draft, scroll position and the
  tab each session belonged to. Interrupted jobs restore as interrupted and offer Retry.
- A saved session stores view state only, never a runnable plan: a stale preview can be shown
  again, but every run re-plans against the files as they are now.
- `OwnerLock` (`queue.lock`) stays: one instance, many windows.

### 4.3 Idle behaviour

- No polling. `QFileSystemWatcher` for Live Archive; timers only while a job is active.
- Lazy engine imports; registry reads manifests only, imports entry modules on first use.
- Bounded thumbnail cache (64 MB LRU by default); release decoders when a tab is hidden.
- No continuous animations. The live dot is static unless a watcher is actually receiving events.
- Hidden tabs keep state but no paint timers.

---

## 5. Engine system

### 5.1 Kinds

| Kind | Lifecycle | Examples |
|---|---|---|
| `batch` | probe → validate → plan → run per item → finish | images, video, audio, documents, archives, rename, folders |
| `watcher` | validate → start → events → stop | Live Archive |
| `tool` | one-shot utility view | dependency check, folder inspector |

### 5.2 Manifest

A built-in engine is a package under `media_tool/engines/builtin/<id>/` with `manifest.json`.
A script engine is a `*.engine.json` sidecar next to the script.

```json
{
  "api": 1,
  "id": "live_archive",
  "name": "Live Archive",
  "version": "1.0.0",
  "kind": "watcher",
  "runtime": "native",
  "entry": "media_tool.engines.builtin.live_archive",
  "accepts": ["folder"],
  "produces": ["archive"],
  "permissions": ["fs.read", "fs.write", "process.spawn:7z"],
  "settings": {
    "watch_folder": {"type": "folder", "required": true},
    "destination": {"type": "folder", "required": true},
    "archive_name": {"type": "text", "default": "Inbox"},
    "archive_format": {"type": "choice", "options": ["zip", "cbz", "7z"], "default": "zip"},
    "archive_level": {"type": "number", "default": 0, "min": 0, "max": 9},
    "limit_mb": {"type": "number", "default": 0, "min": 0},
    "password": {"type": "password", "secret": true},
    "keep_originals": {"type": "boolean", "default": true},
    "skip_existing": {"type": "boolean", "default": true},
    "settle_seconds": {"type": "number", "default": 2, "min": 1, "max": 60}
  }
}
```

Rules:

- `api` must match the registry's supported version.
- `id` is unique across all roots; the first root wins and the conflict is reported.
- `accepts` / `produces` drive workflow compatibility (`produces ∩ accepts`).
- `settings` drives a generic form; built-ins may ship a richer `ui.py`. The types are `text`,
  `number` (`min`, `max`), `boolean`, `choice` (`options`), `folder`, `file` and `password`
  (`secret: true`). A password value is persisted only as a session handle.
- `permissions` are shown in plain language before first run.
- Script engines are hash-pinned (SHA-256). A changed script shows *Engine changed — review
  permissions* before it runs.

### 5.3 Python protocols

```python
class BatchEngine(Protocol):
    def validate(self, settings: Mapping) -> list[Issue]: ...
    def plan(self, inputs: Sequence[FileRecord], settings: Mapping, ctx: PlanContext) -> Plan: ...
    def run(self, item: PlanItem, ctx: RunContext) -> ItemResult: ...

class WatcherEngine(Protocol):
    def validate(self, settings: Mapping) -> list[Issue]: ...
    def start(self, settings: Mapping, ctx: ServiceContext) -> None: ...
    def stop(self, ctx: ServiceContext) -> None: ...
```

`RunContext` exposes `progress`, `log`, `cancelled`, `temp_dir`, `emit`. `JobContext` adds the
shared `store` for job-level engines. `ServiceContext` adds `set_state("watching"|"paused"|"error")`
and `set_stats(...)`.

### 5.4 Script bridge

JSON Lines over stdin/stdout, one supervised child process per planning call, one per item run,
or one long-lived child per watcher session. Planning is stateless: the host sends the inputs and
gets a plan back, then stops the child.

```
host → script   {"type":"config","api":1,"settings":{...}}
                {"type":"secret","name":"password","value":"..."}   # never argv, never env
                {"type":"plan","inputs":[{path,size,media_type,…}],"settings":{...}}
                {"type":"run","item":{source,target,size,note,data},"settings":{...}}
                {"type":"stop"}

script → host   {"type":"planned","items":[{source,target,size,note,data}],
                 "issues":[…],"summary":"…","estimated_bytes":0}
                {"type":"issues","issues":[{message,severity,path,code}]}
                {"type":"state","value":"watching"}
                {"type":"progress","done":3,"total":10,"label":"…"}
                {"type":"stats","stats":{...}}
                {"type":"event","event":"archived","data":{...}}
                {"type":"log","level":"info","message":"..."}
                {"type":"result","ok":true,"target":"…","bytes_written":0,"message":"…"}
```

- The bridge resolves a stored `private_values` handle only while writing the `secret` message;
  a handle saved by an earlier launch that is no longer in memory is an error that asks for the
  password again, never an empty password.
- Windows children start with `CREATE_NO_WINDOW`; stop is a graceful message, then process-tree
  termination after 3 s (`process_tree.py` provides kill-on-close).
- Passwords travel over stdin only. Never argv, environment, logs or history.
- A job freezes `engine`, `manifest`, `fingerprint`, `source`, `target` and public settings.
  `run_stored_spec` re-reads the manifest; a fingerprint mismatch refuses the item and asks for a
  fresh preview.
- A small `MediaTool.Bridge.psm1` provides `Read-MtConfig`, `Write-MtEvent`, `Write-MtProgress`,
  `Write-MtPlanned` and `Write-MtResult` for PowerShell engines.
- The screens draw a manifest's `settings` generically (`screens/schema.py`): boolean → switch,
  choice → select, bounded integer → slider, number → field, folder/file → field with a browse
  button, text → field, password → masked field that stores only a handle. Defaults, coercion and
  range validation live in `engines/schema.py`, shared by the form, the bridge and built-ins.

### 5.5 Registry

`media_tool/engines/registry.py` scans, in order:

1. `media_tool/engines/builtin/`
2. `engines/` next to the executable
3. `%APPDATA%\MediaTool\engines`
4. user-added script folders (for example `C:\Users\LENOVO\scripts`)

It validates the manifest, resolves the entry, records a status (`ready`, `disabled`, `broken`)
with a diagnostic, and never raises into startup. Duplicate ids keep the first and report the
conflict. `reload()` is explicit; no background filesystem scanning.

`engines/samples/` is an opt-in folder with two worked script engines (Checksums, Inventory) and
the PowerShell bridge module. It is not scanned by default: *Engines & plugins → Add sample
engines* adds it in one click, *Add engine folder…* adds any folder of `*.engine.json` sidecars,
and the manager lists every extra root with a Remove button. The choice persists in
`engines.json` next to the job store together with disabled ids and per-engine drafts. Secret
settings persist only as handles.

### 5.6 Built-in adapters (M1)

The seven built-ins are packages under `engines/builtin/<id>/`. Each ships a `manifest.json` and
a `create_engine(record)` factory. `engines/loader.py` imports the module on first use, checks the
returned id and protocol for the manifest's kind, and caches the object per registry. A broken
import becomes an `EngineLoadError`, never a startup crash.

| Id | Operation | Plan source | Run bridge |
|---|---|---|---|
| `images` | `images` | `images.plan_images` | `run_image` |
| `video` | `video` | `video.plan_video` | `run_video` |
| `audio` | `audio` | `audio.plan_audio` | `run_audio` |
| `documents` | `documents` | `documents.plan_documents` | `run_document` |
| `archives` | `archives` | `zip_plan.plan_archives` | `run_archive` |
| `rename` | `rename` | `renaming.plan_rename` | `renaming.execute_rename_job` |
| `folders` | `flatten` | `folders.scan_folder` + `folder_moves.plan_flatten` | `folder_moves.execute_flatten_job` |

Rules that keep the wrapper honest:

- Setting names are `PlanRequest` field names for the batch engines that share its request
  (images through rename). Tests reject a manifest that invents a setting the planner would
  ignore. `folders` has its own four settings (`root`, `include_files`, `collision`,
  `remove_empty`).
- Manifest defaults are applied before planning, so `images` defaults to WebP even though
  `PlanRequest` defaults to JPG.
- A legacy `OperationPlan` maps to a core `Plan`: actionable rows become `PlanItem`s, skipped or
  unchanged rows become warnings, and invalid/incompatible/conflict rows become errors that make
  the plan non-runnable.
- Rename and folder flattening freeze an entire batch. They produce one core item carrying every
  frozen spec plus a per-entry preview, so the legacy all-or-nothing executor keeps its ordering
  and undo records.
- Single-item runners get an in-memory store shim (`engines/builtin/_support.py`). Job-level
  engines use `ctx.store` when the host supplies a `JobContext`; otherwise they use a disposable
  SQLite store under `ctx.temp_dir`. M2 replaces that fallback with the shared session store.
- No adapter throttles, sleeps or polls. Planning is synchronous; running obeys only cancellation
  and the user's own queue.

---

## 6. Design system

### 6.1 Principles

- Flat surfaces, 1 px borders, no gradients except the app mark.
- One accent. Color carries state, not decoration.
- Dense but calm: 32–34 px rows, 12–14 px body text.
- Motion explains change, never decorates. Nothing moves while idle.
- The UI answers "what am I about to do" before "what can this app do".

### 6.2 Color tokens

| Token | Dark | Light |
|---|---|---|
| `bg` | `#0f1114` | `#eef1f5` |
| `surface` | `#171a1e` | `#ffffff` |
| `surface_2` | `#1d2126` | `#f3f6f9` |
| `surface_3` | `#252a31` | `#e8edf2` |
| `border` | `#282e35` | `#e0e6ec` |
| `border_2` | `#39414a` | `#cbd4de` |
| `text` | `#e9edf2` | `#12161b` |
| `text_2` | `#a2adba` | `#59636f` |
| `text_3` | `#6d7885` | `#8b96a3` |
| `accent` | `#2dd4bf` | `#0f766e` |
| `accent_ink` | `#04211e` | `#ffffff` |
| `accent_soft` | `rgba(45,212,191,0.12)` | `rgba(13,148,136,0.10)` |
| `accent_line` | `rgba(45,212,191,0.35)` | `rgba(13,148,136,0.30)` |
| `danger` | `#f87171` | `#dc2626` |
| `warn` | `#fbbf24` | `#b45309` |
| `ok` | `#34d399` | `#059669` |
| `info` | `#60a5fa` | `#2563eb` |
| `mark_a` / `mark_b` | `#2dd4bf` / `#0e7490` | `#14b8a6` / `#0f766e` |

Rules: text on `accent` uses `accent_ink`; never place `text_3` below 11 px; focus ring is a
2 px `accent` outline (or a 1 px accent border plus 3 px `accent_soft` halo where outline is
unavailable).

### 6.3 Typography

Family: `Segoe UI Variable Text` → `Segoe UI` → `Inter` → system sans. Mono:
`Cascadia Code` → `JetBrains Mono` → `Consolas`. No bundled fonts.

| Role | Size / weight | Usage |
|---|---|---|
| Title | 15 px / 650 | Session title, sheet title |
| Body | 13 px / 400 | Default |
| Body strong | 13 px / 600 | Row names, values |
| Small | 11.5 px / 400 | Secondary lines, hints |
| Label | 11 px / 700, uppercase, 0.06 em | Section labels |
| Mono | 11.5 px / 400 | Paths, sizes, percentages |
| Badge | 10.5 px / 700 mono | Counts, extension tags |

QSS has no `letter-spacing` or `text-transform`; apply both in code (`QFont.setLetterSpacing`,
uppercase strings).

### 6.4 Spacing, radius, elevation

- Spacing scale: 4, 8, 12, 16, 24, 32. Control height 30–32. Row height 34.
- Radius: 6 controls, 8 chips/segments, 10 cards, 12 sheets, 14 windows.
- Elevation: surfaces + 1 px borders. Shadows only on floating layers (sheet, palette,
  detached window, toast). Never on rows or cards.
- Hit targets: 30 px minimum for icon buttons, 26 px for chips.

### 6.5 Motion

| Interaction | Duration | Curve |
|---|---|---|
| Hover / press | 120 ms | ease-out |
| Expand / collapse | 180 ms | ease-out |
| Sheet, palette | 220 ms | cubic-bezier(.2,.7,.2,1) ≈ OutCubic |
| Progress | 300 ms linear | linear |
| Theme change | none | instant |

No animation while idle. Honour a `reduce motion` setting by setting all durations to 0.

### 6.6 Components

| Component | Spec | States |
|---|---|---|
| Button | h 32, r 8, 12.5/550; primary = accent fill | hover, pressed (1 px down), focus, disabled |
| Ghost button | transparent, text_2 | hover surface_2 |
| Icon button | 30×30, r 8, 16 px icon | hover surface_2, focus ring |
| Chip | h 26, r 7, 11.5 px, 1 px border | default, accent, warn |
| Segmented | track surface_2, r 8, 2 px padding, active surface | active, hover |
| Switch | 36×20, r 99, knob 14 | off, on, focus, disabled |
| Field | label 11.5, control h 32, r 8 | default, focus (accent border + halo), error |
| Combo | as field, chevron right 10 px | open, focus |
| Table | header 30, row 34, no grid, hover surface_2, selected accent_soft | selected, hover, issue |
| Tab | h 32, r 8, active surface_3 + border, 2 px progress line | active, hover, running |
| Activity chip | h 26, r 7, mini bar 54×3, mono % | running, queued, watching, paused |
| Sheet | right, min(560, 92vw), scrim 50% | opening, open |
| Palette | 560 wide, top 14vh, r 14 | open, filtered |
| Toast | top-center 58 px, r 10, auto-dismiss 2.6 s | info, success, error |
| Rail | 52 wide, button 34, active accent_soft + 2 px bar | active, hover |

### 6.7 Layout

```
Titlebar 48   brand · tabs · actions
Rail 52       icon rail (new sessions, engines, settings)
Session head 61
Body          canvas (1fr) · inspector 312
Run bar 54
Activity 38 active chips + run summary
```

Window minimum: 1024×700. At < 1180 px the inspector narrows to 278; the archive grid stacks.

### 6.8 Icons

One stroke set, 1.7 px, 24×24 viewBox, rendered at 14/16/20 px. SVG only, no emoji.
Icons are tinted from tokens at render time.

### 6.9 Accessibility

- Keyboard: `Ctrl+K` palette, `Ctrl+T` new session, `Ctrl+W` close, `Ctrl+Tab` cycle,
  `Alt+1…9` jump, `Esc` closes layers, `Enter` runs the primary action.
- Focus is always visible. Every icon-only button has an accessible name.
- Contrast: body text ≥ 4.5:1, large text ≥ 3:1. Light accent was darkened to `#0f766e`
  for this reason.
- Status is never color-only: add text or an icon.
- Reduced motion setting honoured.

---

## 7. Qt fidelity

### 7.1 Expected

90–95 % of the mock in the client area. Content, spacing, color, type, icons and states map
directly. The style lab measures this with a screenshot diff.

### 7.2 Known gaps

| Mock feature | Qt approach | Impact |
|---|---|---|
| Backdrop blur | flat 50 % scrim | invisible in practice |
| Box shadows | `QGraphicsDropShadowEffect` on 3–4 floating widgets only | low cost |
| CSS transitions | `QPropertyAnimation` per property | same feel, more code |
| CSS variables | tokens → generated QSS | none |
| `letter-spacing`, `text-transform` | QFont / uppercase strings | none |
| Overlay scrollbars | styled 10 px bars | minor |
| Tabs in the title bar | frameless window + custom chrome | see 7.3 |

### 7.3 Window chrome

Phase 1: native Windows frame, custom tab row as the first client row. Robust, 2 days.
Phase 2: frameless window with custom drag, resize, maximize and Windows 11 snap. 1–2 weeks,
kept behind a setting with native as fallback.

The style lab uses a native frame and grabs the client area for comparison, so the tab row
can be evaluated without committing to custom chrome.

### 7.4 Fidelity gate

- Reference shots: `prototypes/redesign-v2/shots/` at 1440×900 and 1024×760.
- Lab renders the same states offscreen and writes a diff + side-by-side image.
- Gate: structural geometry checks must pass; **structure difference ≤ 2 %** of the content
  area. "Structure" means changed pixels outside text/icon ink, so browser and Qt font
  rasterisation do not count against the design. Raw pixel difference is still reported.
- The comparison runs three sizes/themes; all three pass. See 7.5.

### 7.5 Style lab (M0.5)

The lab is real Qt code, not a mock-up: `src/media_tool/lab/` composes the Images session from
`design/primitives.py` and `design/shell.py` with the same tokens the production shell will use.

```powershell
# interactive, with theme toggle
python -m media_tool.lab

# render one screenshot
.venv\Scripts\python.exe -m media_tool.lab --screenshot out.png --theme dark --size 1440x900

# render + compare with the prototype (writes <name>-side.png, <name>-diff.png, <name>.json)
.venv\Scripts\python.exe scripts\capture_design_lab.py --theme dark `
  --ref prototypes\redesign-v2\shots\01-images-dark.png --out artifacts\lab\dark-1440.png

# geometry + render tests
.venv\Scripts\python.exe -m pytest tests\test_style_lab.py -q
```

Measured results (1 px = 1 CSS px, offscreen, `QT_SCALE_FACTOR=1`):

| Render | Reference | Structure diff | Raw diff | Text ink share |
|---|---|---|---|---|
| 1440×900 dark | `01-images-dark.png` | **0.11 %** | 4.88 % | 14.3 % |
| 1440×900 light | `08-images-light.png` | **0.23 %** | 4.80 % | 14.1 % |
| 1024×760 dark | `09-narrow-1024.png` | **0.19 %** | 7.64 % | 20.1 % |

The raw difference is almost entirely glyph rasterisation: Chromium advances glyphs
fractionally, Qt's font engine rounds them, so words drift by a few pixels inside otherwise
identical boxes. The diff images show layout, borders, fills and icons aligning (all remaining
marks are text). Common causes are documented rather than chased further, because the fix
would be a different text renderer, not a design change.

Two responsive rules came out of the calibration and are implemented: the inspector narrows
to 278 px below 1180 px wide (the prototype has no other reflow), and windows at or below
800 px tall use the compact session head (53 px) and drop zone (62 px, 34 px icon).

The lab deliberately renders a plain client-area widget (no native frame) so screenshots match
the browser 1:1. Production starts with the native frame plus the tab row as its first client
row, per 7.3.

---

## 8. Performance budget

| Metric | Target |
|---|---|
| Idle CPU, 3 tabs, no job | < 0.5 % average over 60 s |
| Idle RSS, 3 tabs | < 100 MB |
| Extra tab | < 8 MB |
| Startup to first paint | ≤ current + 15 % |
| Watch folder idle | 0 polls; OS events only |
| Cache | 64 MB thumbnails, LRU |

Measurement: existing `--benchmark-ready` hook plus a 60 s idle sampler in CI on Windows.
Any timer that fires while idle is a defect.

---

## 9. Migration

| Milestone | Deliverable |
|---|---|
| M0 | This document, baselines, reference shots |
| M0.5 | Style lab: tokens + Images session in Qt + screenshot diff harness — **done**, see 7.5 |
| M1 | `core/` contracts, `engines/registry.py`, wrap the seven built-in engines, contract tests — **done**, see 5.6 and `tests/test_builtin_adapters.py` |
| M2 | AppContext, Session, JobLane, TabHost, detach, Activity, single-instance IPC, schema 23 — **done** (Python lane layer), see 9.1 |
| M3 | New shell: titlebar, rail, Home, run bar, inspector, sheet, palette; Images, Video, Audio, Documents, Archives, Rename and Folders screens — **done**, see 9.2 |
| M4 | Engine manager, schema forms, script bridge, sample engines — **done**, see 9.4 |
| M5 | Live Archive watcher: safety, UI, journal — **done** (tray deferred), see 9.5 |
| M6 | Accessibility; performance |
| M7 | Full test pass, packaged smoke, measurements, release |

M2 delivers the multi-use feeling before the repaint. The existing `Workspace` stays as a
compatibility facade while screens migrate.

### 9.1 M2 session layer (as built)

The session layer is additive: `--v2` opens `sessions.window.SessionShell`, while the classic
window is untouched. Modules, all under `src/media_tool/sessions/`:

| Module | Responsibility |
|---|---|
| `state.py` | `SessionState` (frozen) and tolerant JSON decode; duplicates dropped, broken rows skipped |
| `workspace.py` | tab and session ids, titles, tab membership/order, window keys, detach/attach, persistence |
| `lane.py` | `JobLane`: one condition-driven worker per busiest tab; jobs run in submission order |
| `hub.py` | `ActivityHub` and immutable `Activity` snapshots for the strip and drawer |
| `window.py` | `SessionWindow`, `SessionShell`, tab row, collapsible Activity drawer, detach, close policy |
| `ipc.py` | `SingleInstance` local socket; a second launch forwards paths and exits |

Rules the code enforces:

- A lane thread exists only while that lane has queued work; it exits when the queue drains.
  No semaphore, no pause flag, no timer. Three tabs may run three jobs at once.
- Every lane opens its own `Store` connection in its worker thread, so SQLite never sees a
  connection cross threads.
- The Activity drawer is read-only. It paints from lane snapshots and never gates work.
  Collapsed it shows only working sessions plus the summary. Expanded it lists running,
  queued and just-finished tasks with engine filter tabs; idle engines are still left to
  the tab bar. Clicking a chip or row expands the drawer, selects that engine's filter
  and reveals the owning tab, so a chip is never a dead-looking click target.
- Closing a busy tab offers *Keep running* (default keeps the lane alive with the tab hidden;
  the Activity chip reopens it), *Cancel jobs*, or cancel the close.
- Closing the main window is quitting: tabs are saved and return next launch. Closing one tab
  (or a detached window) forgets that session's row.
- Detach hands the same `SessionView` (and its lane) to a new `SessionWindow`; the job keeps
  running and the tab's `session_id` stays stable.
- Restored tabs keep inputs and settings, but their preview summary is a label only. The run
  button re-plans.

See `tests/test_sessions.py` (32 tests) for the contract: schema 22→24 migration keeps rows,
schema-23 sessions are grouped into one tab each, a tab holds one session per engine while the
same engine may run in another tab, two lanes run concurrently, cancel keeps later jobs, a real
copy job runs through the shared store, detach survives a running job, quitting keeps tabs and
their grouping, IPC forwards paths and closes the peer as receipt.

Launch the preview with `python run.py --v2 [paths…]`. All seven engine screens now live in the
new shell, but the classic window stays the default until the release switch in M7. `--v2` also
honours `--theme light`, `--screenshot` and `--exit-after-ms`, which the screenshot harnesses use.

### 9.2 M3 engine screens (as built)

M3 replaces the placeholder pane with real screens, engine by engine. This increment covers all
seven engine screens — Images, Video, Audio, Documents, Archives, Rename and Folders — plus the
chrome every screen shares. `PlaceholderScreen` remains only as the factory's fallback for an
engine id that has no layout.

| Module | Responsibility |
|---|---|
| `screens/__init__.py` | `make_screen(view)`: one branch per engine, everything else falls back |
| `screens/base.py` | `PlanTask` (one short-lived `QThread` per plan), core-input translation, header-only dimensions, decimal sizes |
| `screens/images.py` | Head, drop zone, input table, inspector groups, run bar, plan sheet |
| `screens/video.py` | Same shell for Video: container/codec/action, quality or size target, resize, tracks, FFmpeg plan sheet |
| `screens/audio.py` | Same shell for Audio: task/format/processing, tracks, VBR or bitrate, trim/split/join, fades, levels, tags and cover |
| `screens/documents.py` | Same shell for Documents: task/format, pages/split/ranges, rotate/DPI/quality/paper, metadata, passwords, optimize and OCR |
| `screens/archives.py` | Same shell for Archives: format/mode, name, contents rules, compression, encryption and destination |
| `screens/rename.py` | Same shell for Rename: style, prefix/start/numbering, separators, input pattern, conflicts and in-place preview |
| `screens/folders.py` | Same shell for Folders: one root, a parent table with entry counts, all/selected scope, loose files, conflicts, empty-parent cleanup and a one-level batch |
| `screens/home.py` | A tab's start page: this tab's engines, live lane counts, engine cards, drop target |
| `screens/placeholder.py` | Fallback screen for an engine id that has no layout |
| `screens/sheet.py` | In-window sheet (plan preview, engine list, messages) with a theme-aware scrim |
| `screens/palette.py` | Ctrl+K palette over tabs, engines and actions |

Rules the screens follow:

- The session owns the draft. Every control writes through `view.remember(settings=…)`; a theme
  switch rebuilds the pane from `SessionState`, and nothing runnable is stored.
- `_selection_known` is view-only and is stripped by `without_ui_keys` before an engine sees the
  settings map.
- Planning happens only on Preview or Start, on a worker thread. The sheet shows the frozen plan
  first; Start enqueues exactly those specs through the tab's lane, so preview and run cannot disagree.
- New inputs (dropped files, a scanned folder) are selected by default; removing one never
  re-selects the remainder. All/Images/Issues filters are view-only.
- Images maps one-to-one onto its manifest: WebP/JPEG/PNG, quality, resize mode with fit/percent
  fields, EXIF and profile switches, destination, delete original with delete permanently,
  unique-name conflict, reset.
- Video maps one-to-one onto its manifest too: Convert/Remux, MP4/MKV/WebM, H.264/H.265/VP9,
  Quality (CRF) or target size in MB/MiB, speed, resize, audio/subtitle track selection,
  omitted-track consent, destination and conflict rules. Incompatible container/codec pairs are
  disabled, VP9 cannot use a size target, H.265/VP9 quality is chosen from their four valid CRF
  levels — the preset list prints the value each codec really uses (H.265 32/28/24/20, VP9
  40/32/26/20, H.264 28/23/20/18) while the stored key stays one of the four shared planner
  keys — and Remux disables everything that would re-encode without discarding the draft: the
  stored session keeps target size and resize, while only the copy sent to the planner is reduced
  to quality/keep-original. Durations fill in from the frozen plan and the size budget is fixed
  at plan time, so the table never spawns a background probe. The `video_allow_omissions` setting
  is now declared in the manifest, so a user who accepts an explicit Review can actually start
  those plans instead of being stuck on the sheet. Target units are MB/MiB (decimal/binary),
  matching the compression engine rather than the older manifest's unused MB/GB.
- Audio maps one-to-one onto its manifest and accepts video sources too, because extracting a
  track is the same operation as converting one: Convert / extract, Trim, Split, Join,
  Tags & cover, Volume and Normalize; MP3/M4A/FLAC/WAV/Opus; encode or stream copy; VBR quality
  or bitrate; sample rate, channels and audio tracks; fade in/out; gain, LUFS target and true
  peak; tag fields and artwork. The task, not the user, decides copy versus encode where the
  engine requires it (Tags copies, Volume/Normalize encode), and the Processing select is
  disabled with a short note while that holds. Copy hides the encoding group and the fades but
  keeps their draft; switching back to Convert restores it exactly. Copy editing is offered
  only for MP3/M4A, because the planner supports packet-accurate trim/split/join for those two
  containers. Task-specific groups hide instead of leaving empty headers, so Tags and Volume do
  not show an inert Edit form. Durations fill in from whole-track plans (Convert, Volume,
  Normalize, Tags) and are deliberately left as — for Trim/Split/Join, where a spec's duration
  describes one output rather than the source.
- Documents maps onto its manifest and mirrors the legacy form's task visibility: Merge, Split,
  Extract, Reorder, Remove, Rotate, Images to PDF, PDF to images, Extract text, Optimize,
  Metadata, Protect, OCR and Office to PDF. Format follows the task (render → PNG/JPEG, text →
  TXT, OCR → PDF/TXT, everything else → PDF), and controls the task cannot use hide rather than
  leaving an empty group, so a draft survives switching away and back. Pages, split mode and
  ranges, rotation, DPI, JPEG quality, paper and margins appear only where the planner reads
  them; metadata fields show only in Edit, and the output password and confirmation only when
  Protect is set to “Set / change password”. Metadata and protection are reduced to “keep” in
  the copy sent to the engine for tasks whose planner rejects them (merge, render, text, OCR,
  Office), while the visible draft keeps the user's choice. Passwords are stored as
  `private_values` handles, never as text: the token resolves through `documents.secrets_for()`,
  a cleared field forgets the handle, and an expired handle after a restart produces the
  engine's own “re-enter the password” error. The manifest now offers PDF/PNG/JPEG/TXT so the
  render and text tasks can validate, and Documents accepts images as engine inputs for
  Images-to-PDF and image OCR. The Pages column is filled only from whole-page specs (merge
  inputs without a page selection, single-input rotate/optimize/metadata/protect/text/OCR), so a
  split, extract or render subset never claims to be the source's length.
- Archives maps onto its manifest: one combined archive or one per input, ZIP/CBZ/7z, a
  combined archive name, compression level, hidden files/folders, empty folders and exclusion
  patterns, encryption, and destination/conflict rules. A third Mode, “Live archive (watch
  folder)”, is a door rather than a saved batch mode: choosing it opens the Live Archive watcher
  in the same tab and leaves the tab's batch choice untouched, so returning to Archives never
  bounces back to the watcher. A folder is an archive root rather than a scan request, so
  dropping or adding a folder keeps the folder itself, exactly as the legacy form did. CBZ hides
  the encryption group and the empty-folder switch, shows the page-number
  switch, and is reduced to unencrypted/no-encrypted-names/no-empty-folders in the copy sent to
  the planner, while the visible draft keeps every choice. The number of files per selected root
  fills the Contents column from the frozen manifest (entries are counted by their root ordinal),
  and a descendant already covered by a selected folder stays "—" instead of pretending to be a
  separate root. Archive passwords follow the same rule as Documents: `private_values` handles
  live in the view-only `_archive_password_token` key, are stripped before the engine sees the
  settings, and are exchanged for the archive runner's own handle only when a plan starts. A
  missing 7-Zip shows a warning when 7z or encryption is chosen; the planner's own error still
  wins if it is ignored.
- Rename maps onto its manifest: Sequential prefix, Random names or Clean separators; prefix,
  start number and digit padding; the replacement separator; an input-only pattern filter; and
  the conflict policy. The style decides which fields stay visible — sequence shows prefix,
  start and numbering, random shows the prefix (and an optional stable seed), clean shows only
  the separator — while the hidden drafts stay in the session, so switching styles restores
  them. The New name column is filled from the frozen plan preview and stays "—" until then,
  because only the planner knows about ordering, collisions and skipped inputs. Start enqueues
  the previewed batch, and when that tab's job reaches a terminal state the screen adopts the
  committed names as its own inputs and selection without polling; only succeeded items move,
  so a rolled back or skipped batch leaves the old paths in place. Contents, extension and
  folder switches are shown disabled rather than omitted, because rename never touches them.
- Folders is a one-root workspace: the tab holds the folder itself, and the table lists its
  immediate children as the parents flattening can empty, not as engine inputs. Entry counts
  come from one directory read; the Moves up column and the run-bar estimate stay "—" until a
  frozen plan says what actually moves. Unchecking a row in All parent folders switches the
  scope to Selected folders with every other parent kept, because the click means "exclude this
  one", not "lose my selection"; re-checking it adds it back in folder order. The root is
  replaced by choosing or dropping another folder, while a dropped file never replaces it.
  Start enqueues the previewed batch, and the tab rescans when that job reaches a terminal
  state, adopting the flattened listing without polling. Contents and same-volume switches are
  shown disabled, because flattening never rewrites bytes and refuses cross-volume moves.
- `ordered_selection` keeps the stored selection in input order on all seven screens. A Python
  set has no stable order, so the earlier tuple-of-set writes could reopen a tab with the same
  files ticked in a different order; the selection is now deterministic across restarts.
- Segmented controls paint the chosen option in the accent with accent ink, exactly like the
  primary button, and fall back to a muted surface when disabled. Selects ignore the wheel while
  their list is closed, so scrolling the inspector can no longer rewrite a setting by accident;
  an open list still scrolls normally. Every row in the popup keeps one uniform surface, whatever
  the field holds: only the row under the pointer is tinted, because a band on the current choice
  made the open list change shape as the value changed and could band a stale row. The popup keeps
  the field's width instead of widening to its longest label, so it cannot hang past the right
  edge of the window; the list's size hint carries that width, so the popup is built at the right
  size and a click still lands on the row it points at.
- Range sliders jump to the clicked value and then drag from the pointer, instead of stepping by
  the page increment; the wheel over a slider is passed to the inspector, because scrolling the
  form must never retune a setting.
- A switch row's note wraps inside the inspector. Notes used to set a minimum width wider than
  the 312 px panel, which pushed fields and their popups past the window's right edge; wrapping
  keeps every form inside the panel.
- A group drops the 12 px gap under a field when a coupling rule hides that field, and gives
  the trailing visible field the prototype's 2 px margin, so a hidden office note or unused row
  never leaves a hole between the visible groups.
- The inspector narrows 312→278 px below 940 px window width; the head goes 59→53 and the drop
  zone 74→62 in the same step, matching the prototype's compact metric. It scrolls when a form
  is taller than the window (the prototype's `overflow:auto`), so Output is always reachable.
- Chrome: title-bar search/detach/theme/settings, rail with a Home entry, `Ctrl+K` palette,
  `Ctrl+T/W/Shift+D/H`, and engine/settings sheets. Overlays are recreated with the theme.

Verified by hand and in `tests/test_screens.py`: a two-image plan previews, starts, converts to
WebP through the shared store, writes both targets and clears the tab badge; the same flow runs
in light and dark, wide and narrow, and survives a theme switch with the draft intact. A real
small clip previews through the Video planner, fills its duration, starts through the same lane,
and lands as a verified MP4; container/codec coupling, remux, target size and track/resize drafts
are covered separately. A real sine track previews through the Audio planner, fills its duration,
starts through the lane and lands as an MP3 with a job row for the tab; Audio task coupling,
copy-draft preservation, tag/cover drafts across a rebuild, selection/removal and the
MP3/M4A-only copy rule are covered separately. Two real PDFs preview through the Documents
planner, fill their page counts, merge through the lane and land as a verified PDF; Documents
task coupling (render/office/images-to-PDF), format lists per task, metadata drafts across a
rebuild, password-token handling and selection/removal are covered separately. A real folder and
two files preview through the Archives planner, fill their per-root file counts from the frozen
manifest, start through the lane and land as a ZIP containing the folder tree and both files;
format/mode coupling, CBZ page rules, encryption-token handling, drafts across a rebuild and
selection/removal are covered separately. Two real files preview through the Rename planner
with sequence names, start through the lane, and both the files on disk and the tab's inputs
adopt the committed names; style coupling, example names, drafts across a rebuild,
selection/removal and pattern skipping are covered separately. A real root with two parents
previews through the Folders planner, starts through the lane, and leaves the entries one
level up with the emptied parents removed; all/selected scope, root replacement, drafts
across a rebuild and the sheet's `Parent/entry → entry` labels are covered separately.
Tab-strip overflow, slider click mapping and the popup hover row are covered by
`tests/test_shell_widgets.py`.

Probe shots in `artifacts/m3/`: `video-screen.png` (wide, dark), `video-screen-light.png`,
`video-screen-narrow.png`, `video-plan.png` (frozen plan sheet), `video-remux.png` and
`video-target.png`; `audio-screen.png`, `audio-screen-light.png`, `audio-screen-narrow.png`,
`audio-plan.png`, `audio-split.png`, `audio-tags.png` and `audio-normalize.png`;
`documents-screen.png`, `documents-screen-light.png`, `documents-screen-narrow.png`,
`documents-plan.png`, `documents-sheet.png`, `documents-split.png`, `documents-protect.png`,
`documents-security.png`, `documents-metadata.png` and `documents-render.png`;
`archives-screen.png`, `archives-screen-light.png`, `archives-screen-narrow.png`,
`archives-plan.png`, `archives-sheet.png`, `archives-cbz.png`, `archives-encrypt.png` and
`archives-separate.png`; `rename-screen.png`, `rename-screen-light.png`,
`rename-screen-narrow.png`, `rename-plan.png`, `rename-sheet.png`, `rename-random.png`,
`rename-clean.png` and `rename-pattern.png`; `folders-screen.png`, `folders-screen-light.png`,
`folders-screen-narrow.png`, `folders-plan.png`, `folders-sheet.png` and
`folders-selected.png`.

### 9.3 Tabs as workspaces (as built)

The first M3 tab model held one session per tab. The shipped model is browser-style containers
with one extra rule: a tab may hold one session per engine, so work is never lost by switching.

- `+` opens a Home tab in the current window. The rail's Home entry returns the current tab to
  its start page; it does not switch windows or open anything.
- Picking an engine from Home, the rail, or `Ctrl+K` activates that engine **in the current
  tab**, creating its session on first use. Tabs are not limited by engine: two tabs can both
  run Video, each with its own lane.
- Switching engines inside a tab only changes which page is visible. Inputs, settings,
  selection and a running lane stay with each session; the tab label and icon follow the
  visible session. The badge counts work across the tab and a dot marks a hidden busy session.
- `open_paths` (forwarded launch, clipboard, a drop on Home) fills the active tab when it is on
  Home; when it already shows an engine it opens a new tab, so the current draft is not
  disturbed.
- Closing, detaching and *Keep running* are tab-level operations: they take every engine in the
  tab with them. Activity still reveals the exact session that reported the event.
- Persistence is `TabState` (`id`, `window`, `position`, ordered sessions, active session) plus
  the session's `tab` id. Empty Home tabs survive a restart; sessions saved by schema 23 are
  grouped into one tab each on first load.
- The strip scrolls when the tabs outgrow the title bar: painted chevrons at both ends page
  through the row, the wheel scrolls it, and activating a tab (or resizing the window) scrolls
  just enough to reveal it. `+` stays pinned at the right while the row passes underneath.

The probe shots in `artifacts/m3/` cover a Home tab, two Video tabs, Images and Video sharing a
tab with an Images job reporting while Video is visible, Home listing this tab's engines, and
light/narrow Home.

### 9.4 M4 engine manager, schemas and the script bridge (as built)

M4 makes the engine system usable without touching code: manifests describe their settings, a
script engine can plan and run through the same lane and store as a built-in, and a manager sheet
turns engines on or off and adds folders.

| Module | Responsibility |
|---|---|
| `engines/schema.py` | defaults, coercion, `validate_specs`, secret/public split, display helpers |
| `engines/preferences.py` | `engines.json`: disabled ids, extra roots, per-engine drafts, script fingerprints |
| `engines/bridge.py` | `ScriptEngine`/`ScriptWatcher`, JSON Lines child, interpreters, secrets over stdin |
| `engines/samples/` | Checksums and Inventory script engines, `MediaTool.Bridge.psm1` |
| `screens/engines.py` | manager sheet: status, permissions, settings summary, trust, enable, roots |
| `screens/schema.py` | generic form screen for any batch script engine |

Rules the code enforces:

- A script job is a normal `engine:<id>` adapter in the shared `Store`. Its frozen spec carries
  the manifest path and SHA-256 fingerprint; the runner re-reads the manifest and refuses an item
  whose script changed since planning. Planning is a separate short-lived child, so a preview
  writes nothing and leaves no process behind.
- The manager is the only place that changes enablement. A toggle writes `engines.json`, calls
  `registry.set_disabled(...)`, and rebuilds every window's rail and Home grid synchronously — no
  watcher, timer or polling.
- Disabled engines stay in the registry with status `disabled` so a restored tab can still name
  them; they do not appear on Home or the rail and cannot be opened.
- Extra roots are persisted and rescanned on the next launch. The samples folder is opt-in.
- The schema screen saves the draft to the session and to `engines.json`; a password field keeps
  only the `private_values` handle. Editing it again replaces the handle; the plain text is never
  written, queued or logged.
- `screens/__init__.py` routes a `script` + `batch` record to `SchemaScreen`; native engines keep
  their hand-written screens, and anything else still falls back to the placeholder.

The samples are deliberately small but complete: *Checksums* writes a `.sha256` sidecar per input
through a temporary file, and *Inventory* writes a JSON listing with a required text suffix, a
bounded number (`head_bytes`) and a pretty switch. Both demonstrate the `planned` → `run` →
`result` protocol, progress, and `overwrite` semantics.

The probe shots in `artifacts/m4/` cover the manager sheet (dark and light), a Checksums draft
before and after changing its options, and the Inventory form at narrow width.

### 9.5 M5 Live Archive watcher (as built)

Live Archive is the only `watcher` kind. It is an extra engine on Home rather than one of the
seven rail slots, and the Archives screen's Mode select lists “Live archive (watch folder)” as a
third door: choosing it opens the watcher in the current tab, then the select falls back to that
tab's batch mode so a return never reopens the watcher. Opening it in two tabs gives two
independent watchers sharing one store.

| Module | Responsibility |
|---|---|
| `engines/builtin/live_archive/events.py` | OS events only: `ReadDirectoryChangesW` on Windows, inotify on Linux |
| `engines/builtin/live_archive/queue.py` | settle queue: a file is ready after its quiet window |
| `engines/builtin/live_archive/service.py` | worker thread, batch staging, archive appending, rollover, journal, pause/stop |
| `engines/builtin/live_archive/append.py` | safe append to an existing ZIP/CBZ or 7z, with old-entry and new-entry verification |
| `engines/builtin/live_archive/__init__.py` | `LiveArchiveEngine`: validate/start/stop, snapshot and journal retention |
| `sessions/service.py` | `WatcherLane`: owns the service thread and posts state, stats and journal |
| `screens/live_archive.py` | canvas intake (drop, add, watch folder), current archive, archives, stats, live feed, inspector, run bar |

Rules the code enforces:

- No polling. A stopped watcher has no thread and no timer; the lane starts a child only while
  watching and joins it on stop.
- `limit_mb` is a rollover size, not a skip cap. Settled files are appended to the active
  archive as they arrive; when that archive reaches the limit, the next batch joins the next
  name. Names roll as `Inbox.zip`, `Inbox1.zip`, `Inbox2.zip` (the format follows
  `archive_format`), and `rollovers` counts the archives that reached the limit.
- A staged batch is written when the settle queue empties **or** after it has waited one settle
  window (`max(0.5 s, settle_seconds)`), whichever comes first. Flushing only on an empty queue
  stranded every file behind a continuous stream — a big copy of many videos stages faster than it
  settles, so nothing archived until Stop drained it.
- Appending is copy-on-write: the existing archive is copied to a `.part` file, extended,
  verified and only then swapped in. ZIP keeps the old compressed entries byte-for-byte; 7z
  and encrypted archives append through 7-Zip. A failed append leaves the previous archive
  intact and clears its handled entries so a later event retries the file.
- Every batch is staged in a `.live-append-*` folder beside the archive and removed in a
  `finally`; 7-Zip also writes its own `<file>.tmp` while it updates the `.part` copy. The
  stall above never returned from the append, so neither cleanup ran: stopping the app then
  left `.live-append-*`, `.<name>.<id>.part` and `<name>.tmp` beside the destination. They are
  orphans of that one interrupted run, hold no committed data, and are not created by normal
  archiving.
- A file must stay quiet for `settle_seconds` before it is staged; a further write restarts the
  window. Folders are ignored.
- Pause keeps the OS watcher and the settle queue alive but the worker waits: nothing is archived
  while paused, and resuming flushes the staged batch.
- Stop drains the staged batch with cancellation disabled before joining, so a stop never loses a
  verified file.
- Each batch is appended through the verify-then-swap path above. Stop drains the staged batch
  with cancellation disabled before joining, so a stop never loses a verified file.
- The journal records settled, archived, rollover and failed rows; the feed and the log sheet
  show one row per file by hiding a settled row once that file has an archived or failed row.
  A settled row means the quiet window finished, so it reads "settled · queued for the archive",
  not "waiting to settle". A rollover row names the triggering file as `source` and the filled
  archive in `message`.
- The watcher's `Archives` breadcrumb calls `open_in_tab(tab, "archives")`, reactivating the
  Archives session that opened it — Mode select and draft intact — rather than leaving a dead end.
  The watcher inspector also keeps the same Mode select with Live as its current option; choosing
  a batch mode returns to that Archives session and applies the mode there, so the dropdown is
  never missing after the door.
- The watcher's canvas intake card is the only source control. Its drop line copies dropped or
  picked files into the watch folder (starting the watcher first when stopped, so a start's
  "existing files are history" rule cannot swallow the drop), never overwrites a waiting name,
  and flattens a dropped folder's files into the watch folder, since the watcher never descends.
  The `Watch folder` field and its folder picker sit in the same card, so the panel has no
  `Source` group.
- The canvas below the intake card splits into two equal columns: `Current archive` and
  `Archives` on the left, the three stat cards and `Live feed` on the right. There is no separate
  status card — the header chip and the run bar sentence both state the lane (`Stopped`,
  `Watching`, `Paused`, `Error`), and the run bar's primary button starts, pauses or resumes while
  a `Stop` button appears beside it whenever the lane is running or errored. The columns stack at
  the same narrow breakpoint as before.
- The password is only a `private_values` handle in the session; it is resolved to a 7z token
  while writing and forgotten in a `finally`. Live Archive's Security section is real, not a
  batch-only placeholder: `Encrypt archive` enables the password field, `Encrypt file names`
  follows the 7z rule, and turning encryption off (or switching to CBZ) forgets the handle.
  On Windows the password reaches 7-Zip over a plain stdin pipe with `-sccUTF-8`, so a
  Unicode password survives. Several answers are written up front and the pipe is closed:
  an encrypted-header append asks 7-Zip for the password once to open the archive and again
  to protect the new headers, so answering a single prompt left the second one waiting on a
  pipe forever — the stall that left Live Archive on `Waiting for …` after the first file.
  Closing the write end means a further prompt reads EOF instead of blocking. No console
  process is created, so nothing can flash a window or take the foreground.
- Validation refuses the watched folder itself as the destination, an encrypted CBZ, and
  `Encrypt archive` with no password. A
  destination *below* the watched folder is allowed: the watcher only looks at files directly in
  the watched folder, so archives written into a subfolder never feed back in. Choosing the watched
  folder in the inspector redirects the destination to an `Archives` subfolder instead of refusing
  the choice.
- The Activity strip merges watcher lanes and their pending counts without throttling anything.

The probe shots in `artifacts/m5/` cover dark, paused, activity-log, light and narrow states.
Below roughly 720 px of canvas width the two archive columns stack, so the inspector never covers
the grid.

### 9.6 Settings skeleton (as built)

Every engine inspector follows one fixed slot grammar. The archive family was then tightened
after review so that a control the current choice cannot read leaves the form instead of sitting
there dead.

- **One slot order**: `Task → Source → Format → Options → Security → Output → After →
  Contents → Advanced`. `design/settings.py` maps each group title to its slot, and
  `Inspector.add_group` raises if a later slot follows an earlier one, so a new screen cannot
  drift. A screen may skip a slot; it may never reorder one. `Contents` is the archive family's
  post-output housekeeping slot, so its hidden/empty/exclude rules sit below `Output`.
- **Hide what cannot apply, then reflow (archive family).** A field the current format or mode
  does not read is hidden, and the group closes the gap: `Number pages` exists only for CBZ, the
  password/confirm/show block only while `Encrypt archive` is on, `Encrypt file names` only for
  an encrypted 7z, and the batch `Archive name` only in one-archive mode. The source of an
  archive batch is chosen in the canvas, so the panel begins at `Archive`: batch Archives keeps
  its row drop-zone above the INPUTS table, and Live Archive puts its watch-folder control in its
  own canvas intake card. A dependent control that stays visible is still disabled in place with
  a reason (`design/settings.set_available`), and a section with nothing applicable collapses to
  its 29 px header — that is why `Security` collapses for CBZ rather than disappearing.
- **1-of-N controls reserve one slot.** `FieldSlot` holds every alternative and keeps the tallest
  height, so swapping Fit within ↔ Scale, CRF ↔ preset ↔ target size, quality ↔ bitrate or trim ↔
  split never moves the rows below. Images, Video and Audio use it. The archive family hides
  inapplicable rows and accepts the short reflow as the clearer trade.
- **The changed control stays anchored.** A programmatic mode or format change runs inside
  `Inspector.anchor_scroll(widget)`, which restores the scroll offset relative to the control the
  user just touched. Manual scrolling is untouched.
- **Group headers carry a right-aligned summary** (`Group.set_summary`), so a collapsed section
  still says what it holds (`WebP · 85`, `MP4 · H.264 · Convert`, `All pages`, `Names only`).
  The summary asks for its measured width plus a few pixels and invalidates its geometry when the
  text changes, so a longer summary grows instead of staying clipped under the chevron. The old
  pinned "runs in this tab" note was removed from every engine.
- **Shared archive slots, not identical headers.** Batch Archives mounts
  `Archive → Compression → Security → Output → Contents`; Live Archive mounts `Archive,
  Compression, Security, Output, After archiving, Contents`. Neither panel has a `Source` group:
  the batch drop-zone sits above its INPUTS table, and Live Archive's canvas intake card carries
  the same drop affordance plus the `Watch folder` field and its folder picker. Both still use the
  same slot order, and selecting Live changes the canvas and field availability, not the grammar.
  The inputs table is inset 10 px inside its `TableCard` on all four sides.
- **The watcher intake feeds the watcher.** Live Archive has no inputs list, so its drop-zone
  copies dropped or picked files into the watch folder — the watcher only archives files that
  arrive there. Dropping while stopped starts the watcher first, because a start treats files
  already present as history and would otherwise ignore the drop. A copy never overwrites a file
  already waiting (it becomes `note (2).txt`), and a folder drop flattens every file it contains
  into the watch folder because the watcher never descends.
- **Archive format order is `ZIP, 7z, CBZ`** in both engines and their manifests. CBZ stays last
  because it is the specialised comic target.
- **Originals are a real choice.** Every screen that offers source cleanup uses the same pair:
  `Delete original`, and under it `Delete permanently`. `Delete permanently` only appears while
  `Delete original` is on, and switching `Delete original` off clears and hides it so a later
  re-enable starts restorable. Batch Archives, Live Archive's `After archiving` group, Images and
  Video all run the same verified cleanup pass: it runs only after the output is fully verified and
  committed, removes only included source files, leaves excluded files and folder shells alone, and
  records a per-file ledger. `Delete permanently` skips the Recycle Bin / Trash and unlinks the
  verified source directly, so the output becomes the only copy. If cleanup fails or is cancelled,
  the output stays succeeded and the remaining originals stay where they are with a note; a failed
  permanent delete also leaves the file in place rather than half-removing it. Workflows always keep
  originals, so a workflow step that asks for permanent deletion is rejected. Audio and Documents
  keep their `Delete original` row disabled because neither engine deletes sources. The explicit
  Results cleanup action remains for archives created before the option was set, and it follows the
  permanent flag saved with each job.
- The Documents order is the only visible reorder: `Metadata`, `Optimize` and `OCR` now sit before
  `Security`, matching the shared slot grammar.

---

### 9.7 UI polish & thumbnails (as built)

- **Images List & Thumbnail Grid views.** The `INPUTS` header exposes working List and Grid
  toggles (persisted per session via `_view_mode`). Grid view renders responsive rounded cards
  (`136 × 92` previews, click-to-toggle selection, accent border, remove button, elided filename,
  and size/dimensions). List view renders compact `26 × 26` rounded thumbnails in place of the
  extension badge (falling back to the badge while loading or for non-images).
- **Bounded 64 MiB LRU thumbnail cache.** Both views share one `OrderedDict` cache capped at
  `64 MiB` of decoded RGBA bytes, decoded off the GUI thread by `_ThumbnailWorker` (EXIF
  oriented via Pillow). `hideEvent` stops the worker immediately when a tab is hidden, and
  `showEvent` resumes decoding any uncached visible entries.
- **Rounded, pinned dropdown popups.** `Select.showPopup()` rounds the popup container without
  cascading transparency onto the list view, and pins the menu directly below the field (`+4 px`,
  flipping above if near the bottom of the screen) so it never shifts vertically per choice.
- **Archive `Mode` option order parity.** Both Archives and Live Archive list
  `One combined archive`, `One archive per input`, `Live archive (watch folder)` in the same
  order (`index=2` selected on Live Archive).
- **Cleaner inspector & confirmations.** `SwitchRow` keeps notes as hover tooltips rather than
  inline multi-line text, inapplicable Images/Video resize controls hide cleanly, Video's
  `Picture` group is titled `Resize`, `LIGHT` uses a warmer tinted off-white palette, detached
  tabs explicitly show their page/pane, and `Delete permanently` shows a compact confirmation
  sheet with a themed `"Don't ask again"` checkbox persisted via `QSettings`.

---

## 10. Testing

- Existing pytest suite must stay green at every milestone. Last full run: 1299 collected, 1290
  passed, 7 skipped, 2 transient remux-timing failures (full suite on Windows; both re-ran clean in
  isolation). The live-flush pass then added one test
  (`test_a_steady_stream_still_archives_while_it_arrives`), so the suite is 1300 tests: 1291 pass,
  7 skip, and the same two timing-sensitive remux tests are the only expected flakes. It also
  changed the flush rule — a staged batch is written when the settle queue empties or after one
  settle window, whichever comes first — and the settled feed row now reads
  "settled · queued for the archive". The delete-original pass split the single retention switch
  into `Delete original` +
  `Delete permanently` on Archives, Live Archive, Images and Video, added the permanent-delete
  cleanup path (unlink after verification, no Recycle Bin copy), kept it out of workflows, and
  added tests for the mode side of the pair. That pass came on top of the password-transport pass,
  which replaced the console worker with a stdin pipe (the encrypted-append stall), so the
  console-window tests gave way to `tests/test_archive_password_transport.py`: the two-prompt
  append, Unicode round-trip, pipe-only spawn with no new console, and a wrong password failing
  rather than waiting. The archive-layout review pass returned
  the batch drop-zone to the canvas, removed both panel `Source` groups, gave Live Archive its own
  canvas intake card (drop + watch folder + add files), and made every select row paint the same
  surface whatever the field holds. That pass added the uniform-popup, popup-click, compact
  footer-gap and watcher-intake tests on top of the 1268 from the archive-layout pass, which had
  moved the Source drop-zone into the panel, put Contents after Output, and added the table-card
  padding check. The archive-review pass added the hide/reflow checks, the group-summary geometry
  test and the automatic post-verify cleanup test on top of the 1266 from the settings-skeleton
  and live-security passes. That pass in turn added slot/FieldSlot/collapse/
  scroll unit tests, Archive/Live slot-order parity, and a summary-on-every-group check on top
  of the 1252 from M5. The Live Archive encryption controls added validation and append tests on
  top of that. M5 added 22 watcher tests plus the Archives Mode door test on top of the
  effective 1224 at M4. The M4 run added 20 tests; the store-path bridge case and the
  manager root case were added after collection and pass with the rest (effective 1224). M3
  closed at 1202 (including one timing assertion that passed on its own); M2 was 1128.
- New: registry contract tests (manifest, discovery, duplicates, broken entries, hash pin) —
  `tests/test_engine_registry.py`.
- New: style-lab tests — shell geometry at 1440/1024, compact mode, non-blank render, theme
  switch, structure gate — `tests/test_style_lab.py`.
- New: engine protocol tests using the wrapped built-ins — `tests/test_builtin_adapters.py`
  (manifest/settings invariants, loader, Images/Archives/Rename/Folders end to end, cancellation;
  Live Archive is asserted as a watcher and checked for its settings rather than the batch protocol).
- New: session tests — `tests/test_sessions.py` (29: restore round-trip, schema 23→24 tab
  grouping, multi-engine tabs, duplicate engines in separate tabs, lanes running side by side,
  cancellation, real job through the shared store, activity counts, tab badge/dot,
  detach/close policy, single-instance forwarding).
- New: screen tests — `tests/test_screens.py` (68: Images composition, draft persistence across
  a pane rebuild, selection/removal, filters, preview→start→outputs end to end, reset defaults,
  Home engine chooser, drop-on-Home routing, per-tab session list; Video composition, codec/
  container coupling, remux, resize/track drafts, target-size units, the Review box, and a real
  clip preview→start through the lane; Audio composition, task coupling (including the
  MP3/M4A-only copy rule), format/rate coupling, copy drafts, tag/cover drafts,
  selection/removal, a real track preview→start, and split durations staying unknown;
  Documents composition, task coupling (render/office/images-to-PDF), format lists per task,
  metadata/page drafts across a rebuild, password tokens and mismatch handling,
  selection/removal, a real merge preview→start, and split page counts staying unknown;
  Archives composition, format/mode coupling (including the Live archive door that opens the
  watcher in the tab without saving “live” as a batch mode), CBZ page rules, the
  hide-and-reflow rules, encryption tokens and mismatch handling, drafts across a rebuild,
  selection/removal, and a real folder plan preview→start as a verified ZIP; Rename composition,
  style coupling and example names, drafts
  across a rebuild, selection/removal, a real in-place preview→start that adopts the committed
  names, and pattern skipping; Folders composition, all/selected scope with exclusion, drafts
  across a rebuild, root replacement from a drop (and files never replacing it), reset keeping
  the root, a real one-level preview→start that removes emptied parents, and selected scope
  limiting the plan to the chosen parents; every built-in engine resolving to a real screen, the
  selected segment painting the accent, selects ignoring a closed-list wheel, every inspector
  body fitting its panel so fields and popups stay inside the window, slot order enforced at
  construction, inapplicable archive rows hidden with the group reflowing, dependent controls
  disabled with a reason, batch/live header lists matching their skipped slots, and a non-empty
  summary on every group).
- New: shell widget tests — `tests/test_shell_widgets.py` (10: tab-strip overflow scrolling,
  both chevrons and reveal-on-activate; slider click-jump with the wheel left to the inspector;
  a hidden field taking its gap with it; the popup row following the pointer and the list
  matching the field's width; slot order rejection; FieldSlot swapping without moving the rows
  below; a disabled field keeping its gap; group availability restoring the user's collapse;
  a group summary growing with its text and clearing the chevron; and scroll anchoring across a
  programmatic relayout).
- New: M4 schema and preference tests — `tests/test_engine_schema.py` (9: defaults per type,
  coercion and fallback, required/range/choice/path validation, secret/public split, and the
  `engines.json` round-trip for disabled ids, roots, drafts, fingerprints and a damaged file).
- New: M4 bridge tests — `tests/test_engine_bridge.py` (7: a real child plans and runs with the
  secret over stdin only, public settings never carry it, a changed fingerprint is refused,
  cancellation releases the child, missing manifests are reported, interpreter mapping, and a
  watcher starts/reports/stops).
- New: M4 manager and form tests — `tests/test_engine_manager.py` (5: toggles rebuild the rail
  and Home and persist, a disabled engine stays hidden after restart, extra manifest folders are
  added and removed from the manager, the schema screen draws the manifest fields, stores only a
  password handle, and freezes `engine:<id>` specs).
- New: M5 watcher tests — `tests/test_live_archive.py` (22: settle queue, write restarts the
  window, silent writes caught by the ready check, deleted files forgotten, folders skipped,
  re-offering keeps the window, clear, batches appending to one archive, the limit rolling to
  the next name, a batch crossing the limit without splitting, verified ZIP append, duplicate
  names kept apart, 7z append, pause keeps settling but stops archiving, stop drains,
  failed-batch retry, journal contents, engine validation (a subfolder destination is allowed,
  the watched folder itself is refused), screen/lane sync, the watcher breadcrumb returning to
  Archives, the destination redirect to `Archives`, and password-token persistence).
- New: archive source cleanup tests — `tests/test_archive_cleanup.py` (the batch job's automatic
  post-verify move, included-only and idempotent cleanup, partial Recycle Bin failure, changed
  source/output, a pending job, cancellation, interruption/replacement, and the explicit Results
  review action).
- New: screenshot diff harness (`scripts/capture_design_lab.py`), run manually; the gate test
  runs automatically when the local prototype shots exist.
- Manual: keyboard-only pass, 125/150/200 % DPI, light/dark, reduce motion.

---

## 11. Risks

| Risk | Mitigation |
|---|---|
| UI tests assert current widget structure | Keep `Workspace` facade; migrate tests per screen |
| Custom chrome breaks snap/DPI | Phase 2 only, native fallback, per-monitor DPI tests |
| Registry loads untrusted scripts | Hash pin, permission prompt, no auto-run, no network |
| Concurrent jobs thrash old machines | User-controlled; Activity shows load; no hidden cap |
| Idle regressions | Idle sampler in CI; no polling rule in review |
| Scope creep into a rewrite | Strangler order; engines wrapped, not rewritten |

---

## 12. Open decisions

1. Custom chrome in M3 or after M7 — depends on the style lab result.
2. Tray mode for watchers — deferred; M5 keeps watchers in the app window, and a watcher runs only
   while its tab is open.
3. Split view (two sessions side by side) — after M3, only if requested.
4. Whether `LiveArchive.ps1` is refactored into functions shared with the native watcher,
   or kept as an independent CLI.
