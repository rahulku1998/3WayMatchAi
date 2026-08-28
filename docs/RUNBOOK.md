# Runbook

For whoever is on the hook when the 09:45 run does not go green.

---

## Normal morning

The scheduled task fires, and roughly a minute later the summary mail arrives
saying `DPR 27-Aug-2026 submitted` with the SAP document number. Nothing to do.

To check by hand:

```powershell
sap-dpr history --config config\config.yaml
```

```
started              status    prod date   wells  document / error
2026-08-28 09:45:02  success   2026-08-27      42  4500001234
2026-08-27 09:45:03  success   2026-08-26      42  4500001198
```

Logs are one file per run under `var/log/`; screenshots of anything that went
wrong are in `var/screenshots/`.

---

## When it fails

The summary mail and the log both name the failing stage. Work from that.

### "no DPR mail found in 'Inbox' within the last 18h"

The mail did not arrive, arrived somewhere else, or does not match the patterns.

```powershell
sap-dpr check-mail --config config\config.yaml
```

That lists every message it considered and why each was rejected. If the DPR is
there but rejected on `subject`, the sender changed the wording — widen
`mail.subject_patterns`. Rejected on `sender` means it came from a new address;
add it to `mail.sender_patterns` only after confirming it is legitimate.

If the mail genuinely has not arrived, chase the sender and re-run when it does.

### "no production table found in any sheet"

The workbook layout changed. Look at what the parser saw:

```powershell
sap-dpr validate --config config\config.yaml --file var\dpr\<the file>.xlsx
```

Usually a renamed column. Add the new wording to the relevant `aliases` list in
`excel.measures` or `excel.well_aliases`.

### "totals mismatch for oil: workbook says X, the N parsed rows sum to Y"

The parsed rows do not add up to the report's own TOTAL row. Either the table
end was mis-detected (rows missed) or something was double-counted. **Do not
submit until this is understood** — open the workbook and compare. If the
workbook's own total is simply wrong, tell the sender; if the parser stopped
early, add a `stop_row_patterns` entry for whatever it hit.

### "these wells are not in the well master: 'W-207'"

A new well started producing. Confirm the SAP well id with the production
engineer, add the row to `config/well_master.csv`, and re-run. Do not use
`--force` for this; it does not skip the mapping check.

### "row 12: hours=240 exceeds the configured maximum 24"

A typo in the source workbook. Ask the sender for a corrected file, then re-run
— the corrected mail will be the latest match and will be picked up
automatically.

### "SAP is showing the logon screen..." / "SAP Logon is not running"

The SAP session died or the desktop was logged off. Log back on and re-run. If
this happens regularly, switch `sap.connection.mode` to `launch` so the agent
starts its own session.

### "SAP GUI scripting is disabled on this client"

Someone turned it off, or a GUI patch reset it. Re-enable in SAP Logon →
Options → Accessibility & Scripting → Scripting. If the client setting is on and
it still fails, the server parameter was changed — ask Basis to check
`sapgui/user_scripting` in `RZ11`.

### "unhandled SAP dialog: title='Period Closed'"

SAP put up a window the field map has no rule for. The screenshot in
`var/screenshots/` shows it. Decide what it means, then add a `popups` rule —
`treat_as_error: true` if it means the posting cannot go ahead. Nothing was
saved.

### "the save produced a status message the agent does not recognise"

The agent typed everything, pressed save, and got a message it cannot classify.
**Check in SAP whether the document was created** before doing anything else —
look for the production date in the transaction. Then either add the message to
`success_patterns` (if it means success) or fix the underlying problem.

### "SAP did not save the DPR: E: <message>"

SAP rejected it for a business reason — closed period, locked well, missing
master data, a validation the report violates. The message is SAP's own; resolve
it the way you would for a manual entry, then re-run.

---

## Re-running

Re-running is safe. The ledger blocks a second posting for a production date
that already succeeded:

```
DprAgent skipped: 2026-08-27 was already submitted as document 4500001234 ...
```

The message also says whether the figures are identical or different, which
tells you whether you are looking at a duplicate run or a corrected report.

To post a corrected report for a day that was already submitted:

```powershell
sap-dpr submit --config config\config.yaml --submit --force
```

Only do this after **reversing or correcting the original document in SAP.**
`--force` bypasses the agent's duplicate check; it does nothing about the
document already in SAP.

## Running for a specific day or file

```powershell
# a workbook you already have
sap-dpr submit --config config\config.yaml --file "C:\reports\DPR 26-08.xlsx" --submit

# override the production date (warns if it disagrees with the workbook)
sap-dpr submit --config config\config.yaml --date 26.08.2026 --submit
```

---

## Catching up after an outage

Submit oldest first, one day at a time, checking each:

```powershell
sap-dpr submit --config config\config.yaml --file "DPR 25-08.xlsx" --dry-run
sap-dpr submit --config config\config.yaml --file "DPR 25-08.xlsx" --submit
sap-dpr submit --config config\config.yaml --file "DPR 26-08.xlsx" --dry-run
sap-dpr submit --config config\config.yaml --file "DPR 26-08.xlsx" --submit
```

Each file carries its own production date, so the ledger keeps them apart.

---

## Turning it off

Disable the scheduled task:

```powershell
Disable-ScheduledTask -TaskName "SAP DPR Submission"
```

Or set `run.dry_run: true` in the config to keep the checks running without
posting — useful while a problem is being investigated.

---

## After a change

Any change to `field_map.yaml`, `config.yaml`, or the SAP screens themselves:

```powershell
sap-dpr submit --config config\config.yaml --simulate --submit   # logic still sound
sap-dpr submit --config config\config.yaml --dry-run             # real screen, no save
```

Then one real submission watched by a person before leaving it unattended again.

## What to keep

- `var/log/` — one file per run; keep at least a quarter
- `var/dpr_ledger.sqlite3` — the record of what was posted. **Back this up.**
  Losing it means losing duplicate protection.
- `var/dpr/` — downloaded workbooks, the evidence of what was submitted
- `var/screenshots/` — only written on failure
