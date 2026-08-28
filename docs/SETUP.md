# Setup

Everything here is done once, on the Windows machine that will run the agent
each morning.

---

## 1. The machine

The agent drives the Outlook and SAP GUI that are *already installed and logged
in* on a Windows desktop or a persistent VDI/Citrix session. It cannot run on a
headless server, because SAP GUI scripting needs a real interactive session.

Requirements:

- Windows 10/11 or Windows Server with a desktop session
- Outlook desktop, signed in to the mailbox that receives the DPR
- SAP GUI for Windows, with the target system configured in SAP Logon
- Python 3.10 or newer

```powershell
python --version
pip install -e ".[windows]"
sap-dpr --version
```

If the session is a VDI that logs out overnight, the scheduled task must run
under a session that is still alive at 09:45. Verify this before relying on it.

---

## 2. Enable SAP GUI scripting

Scripting is off by default and needs **both** ends enabled.

### Server side (Basis do this)

Profile parameter, then restart the instance:

```
sapgui/user_scripting = TRUE
```

Optional hardening they may also set — check these, because they change what
the agent can do:

| Parameter | Effect |
|---|---|
| `sapgui/user_scripting_disable_recording = TRUE` | Recording off; scripting still works |
| `sapgui/user_scripting_force_notification = TRUE` | A notification appears on every scripted action |
| `sapgui/user_scripting_set_readonly = TRUE` | **Scripts cannot write.** The agent cannot work with this on |

Check the current values in `RZ11`.

### Client side

SAP Logon → **Options** → *Accessibility & Scripting* → **Scripting**:

- ☑ Enable scripting
- ☐ Notify when a script attaches to SAP GUI
- ☐ Notify when a script opens a connection

(The two notification boxes pop a modal dialog on every run. Leave them off for
unattended operation, or the agent will stall behind them.)

Verify:

```powershell
sap-dpr discover --config config\config.yaml --out var\discovery
```

If that prints an element tree, scripting works.

---

## 3. Credentials

**Never put a password in `config.yaml`.** The config only holds a *reference*;
a literal value is rejected.

### Option A — attach to a session you are already logged into (recommended)

```yaml
sap:
  connection:
    mode: attach
    password_ref: sso
```

The agent uses the SAP session already open on the desktop. Nothing is stored,
and the agent inherits exactly your authorisations. This is the best option when
a person is logged in at 09:45 anyway.

### Option B — Windows Credential Manager

```powershell
pip install keyring
python -c "import keyring; keyring.set_password('SAP_DPR', 'DPRBOT', 'the-password')"
```

```yaml
sap:
  connection:
    mode: launch
    sap_logon_id: "PRD [Production]"
    user: "DPRBOT"
    password_ref: "keyring:SAP_DPR/DPRBOT"
```

The secret is stored by Windows under the running user's profile and is
redacted from all log output.

### Option C — environment variable

```yaml
password_ref: "env:SAP_PASSWORD"
```

Set it in the scheduled task, not in a script that gets committed.

### The SAP user

Whatever user the agent runs as needs authorisation for the DPR transaction and
nothing more. A dedicated dialog user is cleaner than a personal one: the
document's audit trail then says which submissions were automated. Discuss with
Basis — a *service* user will not work, because SAP GUI needs a dialog user.

Outlook needs no credentials at all: the agent uses the MAPI profile already
signed in.

---

## 4. Configure

```powershell
copy config\config.example.yaml     config\config.yaml
copy config\field_map.example.yaml  config\field_map.yaml
copy config\well_master.example.csv config\well_master.csv
```

### `config.yaml`

Work through it top to bottom. The parts that always need attention:

- `mail.subject_patterns` / `mail.sender_patterns` — make these tight. The
  sender allowlist is the main defence against processing the wrong workbook.
- `excel.measures` — one entry per numeric column, with the header wordings your
  reports actually use in `aliases`. Set `max_value` to a realistic ceiling; that
  is what catches a typo'd extra digit.
- `wells.master_file` — see below.
- `run.production_date_offset_days` — `-1` if the 09:30 mail reports yesterday.

### `well_master.csv`

Two columns, plus an optional active flag:

```csv
excel_well,sap_well,active
W-101,WELL0000000101,1
NORTH-01,WELL0000000201,1
SOUTH-07,WELL0000000307,0
```

Lookups tolerate case and spacing (`W-101`, `w 101`, `W101` all match), but a
well that is not listed stops the run by default — a new well should be a human
decision, not a silent skip. Set `wells.on_unknown: skip` if you would rather
carry on without it.

### `field_map.yaml`

This is the real work. See [FIELD_MAPPING.md](FIELD_MAPPING.md).

---

## 5. Prove it before you trust it

```powershell
sap-dpr validate   --config config\config.yaml --file "yesterday DPR.xlsx"
sap-dpr check-mail --config config\config.yaml
sap-dpr submit     --config config\config.yaml --simulate --submit
sap-dpr submit     --config config\config.yaml --dry-run
```

`--dry-run` fills the real SAP screen and stops before saving, so you can check
every field with your own eyes. Do this in the **quality system first**, then in
production, before ever passing `--submit`.

---

## 6. Schedule it

```powershell
.\scripts\install_scheduled_task.ps1 -Time 09:45 -ConfigPath C:\dpr\config\config.yaml
```

That registers a daily task running as the current user, in the current
interactive session. Review it in Task Scheduler afterwards.

Points that matter:

- **09:45, not 09:30** — give the mail time to arrive. The look-back window
  (`mail.lookback_hours`) covers a late run.
- **Start in dry-run mode** (`run.dry_run: true`, no `--submit` flag) for the
  first week, and compare what it would have posted against what a person did.
- **Weekends and holidays** — the task fires anyway; with no mail in the window
  the run fails cleanly and mails you. Either accept that, or set the task to
  weekdays only.
- **The desktop must be unlocked or the session alive.** A locked workstation is
  usually fine; a logged-off one is not.

Exit codes: `0` success, dry run, or skipped-as-duplicate; `1` failure;
`2` configuration error.
