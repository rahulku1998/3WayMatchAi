# Building the SAP field map

`field_map.yaml` tells the agent which screen element is which. It is the only
part nobody can write for you, because the element ids of a DPR entry screen
depend on your SAP release and on whether the transaction is standard or
Z-enhanced.

The good news: `sap-dpr discover` reads them straight off the live screen.

---

## Step 1 — capture the screen

Log on to SAP **in the quality system**, run your DPR transaction, and get to
the screen where the well rows are typed. Then:

```powershell
sap-dpr discover --config config\config.yaml --out var\discovery
```

It prints every scriptable element and writes:

- `var/discovery/screen.txt` — the full element tree
- `var/discovery/field_map.generated.yaml` — a starting point

Run it **twice**: once on the selection screen, once on the entry screen. The
second run is where the grid appears.

Typical output:

```
screen: QAS/100 tx=JPRA_DPR program=SAPLZDPR screen=0100

GuiCTextField      wnd[0]/usr/ctxtP_BUDAT      tip='Production date'
GuiCTextField      wnd[0]/usr/ctxtP_WERKS      tip='Plant'
GuiTableControl    wnd[0]/usr/tblSAPLZDPRTC_ITEMS

=== tables ===
table_control wnd[0]/usr/tblSAPLZDPRTC_ITEMS
  visible rows : 12
  columns:
    [ 0] ctxtGT_ITEM-WELL_ID          Well
    [ 1] txtGT_ITEM-OIL_QTY           Oil
    [ 2] txtGT_ITEM-GAS_QTY           Gas
```

Those column indexes are exactly what `entry.columns[*].column_index` needs.

> If discovery hangs or the tree is empty, scripting is not fully enabled — see
> [SETUP.md](SETUP.md#2-enable-sap-gui-scripting).

---

## Step 2 — the selection screen

```yaml
transaction:
  code: JPRA_DPR
  date_format: "%d.%m.%Y"      # must match the SAP user's date format

  selection_steps:
    - action: set_text
      id: "wnd[0]/usr/ctxtP_BUDAT"
      value: "{production_date}"
    - action: set_text
      id: "wnd[0]/usr/ctxtP_WERKS"
      value: "{plant}"          # from sap.variables in config.yaml
      optional: true
    - action: send_vkey
      vkey: 8                   # F8 = Execute
```

`date_format` must match what the SAP user profile expects
(*System → User Profile → Own Data → Defaults → Date Format*). A `DD.MM.YYYY`
user given `2026-08-27` will get a format error, or worse, silently accept the
wrong day.

### Available actions

| Action | Needs | Does |
|---|---|---|
| `set_text` | `id`, `value` | Type into a field |
| `set_checkbox` | `id`, `value` (`true`/`false`) | Tick / untick |
| `select_radio` | `id` | Select a radio button |
| `select_combo` | `id`, `value` (the key) | Pick a dropdown entry |
| `select_tab` | `id` | Switch tab |
| `press` | `id` | Press a button |
| `send_vkey` | `vkey` | Send a function key |
| `assert_text` | `id`, `value` | Fail unless the element contains the text |
| `maximize` | — | Maximise the window |

Add `optional: true` to any step that may be absent on some screens.

`assert_text` is worth using once per flow — a cheap guarantee that the agent is
on the screen the map describes and not somewhere else entirely.

### Common vkeys

`0` Enter · `3` F3 Back · `8` F8 Execute · `11` Ctrl+S Save · `12` F12 Cancel ·
`15` Shift+F3 Exit · `82` Page Down

### Placeholders

Anywhere in a `value:`

```
{production_date}   formatted with date_format      {today}
{production_date_iso}  2026-08-27                   {today_iso}
{production_day} {production_month} {production_year}
{well_count}        {total_oil} {total_gas} {total_<measure>}
```

plus every key under `sap.variables` in `config.yaml`. In `per_row_steps` you
also get `{well}` (the SAP id), `{source_well}` (as written in the report),
`{remarks}`, `{row_number}`, `{source_row}`, and one placeholder per measure
(`{oil}`, `{gas}`, …).

---

## Step 3 — the well rows

Pick the shape that matches your screen.

### A. Table control (most common)

```yaml
  entry:
    type: table_control
    id: "wnd[0]/usr/tblSAPLZDPRTC_ITEMS"
    rows_per_page: 12          # the "visible rows" from discovery
    first_row_index: 0         # 1 if row 0 is a header row
    confirm_row_vkey: 0        # Enter after each row (null to skip)
    scroll_vkey: 82            # fallback if the scrollbar cannot be moved
    columns:
      well:  {element: "ctxtGT_ITEM-WELL_ID", column_index: 0}
      oil:   {element: "txtGT_ITEM-OIL_QTY",  column_index: 1}
      gas:   {element: "txtGT_ITEM-GAS_QTY",  column_index: 2}
      water: {element: "txtGT_ITEM-WATER_QTY", column_index: 3}
```

The agent pages the control automatically: fill 12 rows, scroll, fill the next
12. `rows_per_page` must be right or rows land on top of each other.

The `well` column is always typed first, because SAP validates the key and may
repaint the rest of the row.

### B. Editable ALV grid

```yaml
  entry:
    type: alv_grid
    id: "wnd[0]/usr/cntlGRID/shellcont/shell"
    columns:
      well:  "WELL_ID"          # technical column names, no indexes
      oil:   "OIL_QTY"
      gas:   "GAS_QTY"
    confirm_row_vkey: 0
```

### C. One well per screen

```yaml
  entry:
    type: field_loop
    per_row_steps:
      - {action: set_text, id: "wnd[0]/usr/ctxtWELL", value: "{well}"}
      - {action: set_text, id: "wnd[0]/usr/txtOIL",  value: "{oil}"}
      - {action: send_vkey, vkey: 0}
    per_row_save: true          # save each well as its own document
```

Every measure marked `required: true` in `excel.measures` must have a binding
here, or the config is rejected at load time — a required figure silently not
reaching SAP is exactly the failure this catches.

---

## Step 4 — saving, and knowing it worked

```yaml
  save_steps:
    - action: send_vkey
      vkey: 11                 # Ctrl+S

  exit_steps:
    - action: send_vkey
      vkey: 3
      optional: true

  status_bar_id: "wnd[0]/sbar"
  success_patterns:
    - "document \\d+ (created|saved)"
  document_regex: "(?P<document>\\d{6,})"
```

**Do one submission by hand and copy the exact status-bar message.** Then turn
it into a regex.

This is the single most important line in the file. The agent reports success
only when the status bar matches one of these patterns. If it does not match,
the run **fails** and tells you what the message was — it never assumes a save
worked. Getting this wrong in the "too strict" direction costs you a false
alarm; getting it wrong in the "too loose" direction means a missing document
nobody notices.

`document_regex` extracts the document number for the ledger and the summary
mail. Name the group `document`, or the whole match is used.

### Very large reports

```yaml
  max_rows_per_document: 200
```

Splits the report across several documents of at most 200 rows each. Leave at
`0` for one document.

---

## Step 5 — dialogs

Every modal window must have a rule. Anything unmatched aborts the run with a
screenshot, deliberately: a script that clicks past dialogs it does not
understand is how a wrong document gets posted.

```yaml
  popups:
    - description: "posting confirmation"
      match_title: "^(Information|Confirmation)$"
      press: "wnd[1]/tbar[0]/btn[0]"

    - description: "save? -> Yes"
      match_text: "do you want to save"
      press: "wnd[1]/usr/btnSPOP-OPTION1"

    - description: "any error dialog"
      match_title: "(Error|Fehler)"
      treat_as_error: true

    - description: "already posted for this date"
      match_text: "already (exists|been posted)"
      treat_as_error: true
```

`match_title` matches the window title; `match_text` matches the concatenated
label text inside it. Both are case-insensitive regexes; give one or both.
Rules are tried in order, so put specific ones first.

Use `treat_as_error: true` for anything that means "this did not work". Use
`press` / `vkey` only for dialogs you have read and understood.

Run the flow a few times in QA to collect the dialogs that actually appear —
each unmatched one stops the run and names itself in the error, so you can add
it and go again.

---

## Step 6 — verify

```powershell
sap-dpr submit --config config\config.yaml --dry-run
```

Fills the real screen, stops before saving, leaves the transaction without
posting. Check every field on screen against the workbook before you pass
`--submit`.

---

## Troubleshooting

| Message | Cause |
|---|---|
| `screen element ... not found on the current screen` | Wrong id, or the flow is on a different screen than expected. Re-run `discover` on the screen that is actually showing. |
| `unhandled SAP dialog: title=...` | Add a `popups` rule for it. |
| `the save produced a status message the agent does not recognise` | Add the real message to `success_patterns` — after confirming in SAP what it means. |
| `could not scroll table control ... to row N` | Set `scroll_vkey: 82`. |
| Rows overwrite each other | `rows_per_page` does not match the visible row count. |
| Values land in the wrong columns | `column_index` values are off; re-read them from `discover`. |
| Date rejected by SAP | `date_format` does not match the SAP user's date format. |
