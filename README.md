# SAP DPR Submission Agent

Automates the daily production report round trip: read the DPR that lands in
Outlook every morning, check it, and enter each well's production into the SAP
DPR transaction (`JPRA_DPR` by default) — then post it and report back.

```
Outlook (09:30 mail)  →  DPR.xlsx  →  validate  →  SAP GUI  →  posted document
      │                     │            │           │              │
   find & download      read wells   totals check  JPRA_DPR      summary mail
                                     well master   per-well rows   + ledger
```

## What it actually does

1. **Finds the mail.** Searches the configured Outlook folder for a message
   matching your subject/sender patterns within a look-back window, and saves
   the workbook attachment to disk.
2. **Reads the workbook carefully.** Locates the sheet and header row by
   matching column aliases (no fixed cell references), reads every well row,
   coerces the quantities exactly (`Decimal`, never binary floats), and
   **cross-checks its own totals against the report's own TOTAL row.**
3. **Validates before SAP sees anything.** Range checks per measure, unknown
   wells, duplicate wells, blank well names, hours > 24 — all caught here.
4. **Maps well names.** The report says `W-101`; SAP wants `WELL0000000101`.
   The well master file is the single place that decides.
5. **Checks the ledger.** If that production date was already posted, the run
   stops instead of creating a duplicate document.
6. **Drives SAP.** Attaches to your SAP GUI session through the SAP GUI
   Scripting API, opens the transaction, fills the selection screen, types every
   well row into the entry grid (paging through the table control as needed),
   and saves.
7. **Verifies the save.** Reads the status bar and only reports success when the
   message matches a pattern you have confirmed means "saved". Anything else —
   an error, an unexpected dialog, an unrecognised message — stops the run with
   a screenshot rather than assuming it worked.
8. **Records and reports.** Writes to the ledger, logs the run, and optionally
   mails a summary.

## Quick start

```bash
pip install -e ".[windows]"          # on the Windows box that has Outlook + SAP GUI

cp config/config.example.yaml     config/config.yaml
cp config/field_map.example.yaml  config/field_map.yaml
cp config/well_master.example.csv config/well_master.csv
# edit all three
```

Then work through it in this order — each step is safe and none of them post
anything:

```bash
# 1. Does the config make sense, and can the parser read a real DPR?
sap-dpr validate --config config/config.yaml --file "a real DPR.xlsx"

# 2. Would it find the right mail?
sap-dpr check-mail --config config/config.yaml

# 3. Rehearse the whole thing against a simulated SAP (no SAP needed)
sap-dpr submit --config config/config.yaml --simulate --submit

# 4. With JPRA_DPR open on screen, capture the real element ids
sap-dpr discover --config config/config.yaml --out var/discovery
#    ...then copy them into config/field_map.yaml

# 5. Fill the real SAP screen but do not save — check every field by eye
sap-dpr submit --config config/config.yaml --dry-run

# 6. Only when step 5 looks right:
sap-dpr submit --config config/config.yaml --submit
```

`sap-dpr history` shows what has been run and posted.

## The one thing you must supply

**The SAP field map.** Screen element ids for a DPR transaction differ between
systems — standard vs. Z-enhanced, release, screen variant. Nothing in this repo
can guess them, and guessing would be the wrong thing to do with a document that
has financial weight.

`sap-dpr discover` reads them off your live screen and writes a starter
`field_map.yaml`, including table-control column indexes. You then confirm three
things by doing one submission by hand:

- which selection field takes the production date,
- which grid column takes the well and each measure,
- **the exact status-bar text SAP shows after a successful save** — this is what
  `success_patterns` must match. If it does not match, the agent treats the run
  as *not saved*, which is the safe direction.

See [docs/FIELD_MAPPING.md](docs/FIELD_MAPPING.md).

## Safety properties

| Concern | How it is handled |
|---|---|
| Posting twice | SQLite ledger keyed on production date; `--force` to override |
| Posting the wrong numbers | Totals cross-check against the report's own TOTAL row; per-measure min/max; exact `Decimal` arithmetic |
| Posting for the wrong day | Production date read from the workbook, not assumed; `--date` override warns on mismatch |
| An unexpected SAP dialog | Unmatched dialogs abort the run with a screenshot — never a blind click |
| A save that did not work | Status bar must match a confirmed success pattern, else the run fails |
| Credentials | Never in config: `env:`, `keyring:` (Windows Credential Manager), or SSO. Logged values are redacted |
| Authorisations | Runs through SAP GUI as your SAP user — it can never post what that user cannot post |
| Something went wrong at 09:45 | Per-run log file, screenshots, `sap-dpr history`, optional summary mail |

## Requirements

- Windows with **Outlook desktop** (MAPI) and **SAP GUI for Windows** installed
- **SAP GUI scripting enabled** — client side *and* the `sapgui/user_scripting`
  profile parameter on the application server (ask Basis; see
  [docs/SETUP.md](docs/SETUP.md))
- Python 3.10+

The parser, validation, ledger, and driver logic are platform-independent and
fully tested on any OS; only Outlook and SAP GUI need Windows. `--simulate`
runs the whole flow anywhere.

## Documentation

- [docs/SETUP.md](docs/SETUP.md) — installation, SAP scripting, credentials, scheduling at 09:45
- [docs/FIELD_MAPPING.md](docs/FIELD_MAPPING.md) — building the field map, with all step actions
- [docs/RUNBOOK.md](docs/RUNBOOK.md) — daily operation and what to do when it fails

## Development

```bash
pip install -e ".[dev]"
pytest              # 149 tests, no Outlook or SAP required
ruff check src tests
```

The test suite drives the real SAP driver against an in-process fake SAP GUI
(`sap_dpr_agent.sap.fake`), so entry, paging, popup handling, and save
verification are all covered without a system.
